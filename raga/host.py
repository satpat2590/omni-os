"""Owner-only host management and local audio shares. No provider credentials."""

import hashlib
import os
import secrets
import stat
import uuid
from pathlib import Path

SCOPES = ("library", "stream", "projects", "spotify")
FORMATS = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga"}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def invite(cur, scopes):
    code = secrets.token_urlsafe(18)
    cur.execute("delete from raga.invitations where expires <= now()")
    cur.execute(
        "insert into raga.invitations values (%s,%s,now()+interval '5 minutes')",
        (digest(code), scopes),
    )
    return code


def exchange(cur, code, name):
    cur.execute(
        "delete from raga.invitations where digest=%s and expires>now() returning scopes",
        (digest(code),),
    )
    row = cur.fetchone()
    if not row:
        return None
    token = secrets.token_urlsafe(32)
    key = str(uuid.uuid4())
    cur.execute(
        "insert into raga.clients(id,name,digest,scopes) values (%s,%s,%s,%s)",
        (key, name, digest(token), row[0]),
    )
    return {"id": key, "token": token, "scopes": row[0]}


def authorize(cur, token):
    cur.execute(
        "select scopes from raga.clients where digest=%s and revoked is null",
        (digest(token),),
    )
    row = cur.fetchone()
    return row[0] if row else None


def bump(cur, kind):
    cur.execute("update raga.host_changes set version=version+1 where kind=%s", (kind,))


def scan(cur):
    """Serialize refreshes. Keep offline memberships to preserve IDs after remount."""
    cur.execute("select id,path,online from raga.roots order by id for update")
    changed = False
    indexed = {}
    for root_id, raw, was_online in cur.fetchall():
        root = Path(raw)
        try:
            online = root.resolve(strict=True) == root and os.access(
                root, os.R_OK | os.X_OK
            )
        except (OSError, RuntimeError):
            online = False
        if online != was_online:
            cur.execute(
                "update raga.roots set online=%s where id=%s", (online, root_id)
            )
            changed = True
        if not online:
            continue
        cur.execute("select track from raga.memberships where root=%s", (root_id,))
        previous = {row[0] for row in cur.fetchall()}
        current = set()
        errors = []
        for folder, _, names in os.walk(root, followlinks=False, onerror=errors.append):
            for name in names:
                file = Path(folder) / name
                if file.suffix.lower() not in FORMATS:
                    continue
                try:
                    info = file.lstat()
                except OSError as exc:
                    errors.append(exc)
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                if file not in indexed:
                    cur.execute(
                        """insert into raga.audio as a values (%s,%s,%s,%s)
                        on conflict(path) do update set size=excluded.size,modified=excluded.modified
                        where (a.size,a.modified)<>(excluded.size,excluded.modified) returning id""",
                        (str(uuid.uuid4()), str(file), info.st_size, info.st_mtime_ns),
                    )
                    row = cur.fetchone()
                    if row:
                        changed = True
                    else:
                        cur.execute(
                            "select id from raga.audio where path=%s", (str(file),)
                        )
                        row = cur.fetchone()
                    indexed[file] = row[0]
                current.add(indexed[file])
        if errors:
            continue
        if previous != current:
            changed = True
            cur.executemany(
                "insert into raga.memberships values (%s,%s)",
                [(root_id, i) for i in current - previous],
            )
            cur.executemany(
                "delete from raga.memberships where root=%s and track=%s",
                [(root_id, i) for i in previous - current],
            )
    cur.execute(
        "delete from raga.audio a where not exists (select 1 from raga.memberships m where m.track=a.id)"
    )
    if changed:
        bump(cur, "library")


def library(cur):
    cur.execute("select id,path,online from raga.roots order by path")
    folders = [
        {"id": i, "name": Path(p).name, "online": ok} for i, p, ok in cur.fetchall()
    ]
    cur.execute("""select a.id,a.path,a.size,array_agg(m.root::text order by m.root)
        from raga.audio a join raga.memberships m on m.track=a.id
        join raga.roots r on r.id=m.root where r.online group by a.id order by a.path""")
    return {
        "folders": folders,
        "tracks": [
            {"id": i, "name": Path(p).name, "size": size, "roots": roots}
            for i, p, size, roots in cur.fetchall()
        ],
    }


def open_audio(cur, track):
    cur.execute(
        """select a.path,r.path,a.size,a.modified from raga.audio a
        join raga.memberships m on m.track=a.id join raga.roots r on r.id=m.root
        where a.id=%s and r.online""",
        (track,),
    )
    for path, root, size, modified in cur.fetchall():
        # The host is POSIX. Walk from / by descriptor, rejecting symlinks at every step.
        file = Path(path)
        if not file.is_relative_to(root) or file.suffix.lower() not in FORMATS:
            continue
        try:
            fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
            try:
                for part in file.parts[1:-1]:
                    child = os.open(
                        part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                    )
                    os.close(fd)
                    fd = child
                stream = os.fdopen(
                    os.open(
                        file.name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=fd,
                    ),
                    "rb",
                )
            finally:
                os.close(fd)
            info = os.fstat(stream.fileno())
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_size == size
                and info.st_mtime_ns == modified
            ):
                return stream, size, file.suffix.lower()
            stream.close()
        except OSError:
            continue
    return None


def save(cur, project, base, data):
    from psycopg2.extras import Json

    if base == 0:
        cur.execute(
            "insert into raga.projects values (%s,1) on conflict do nothing returning revision",
            (project,),
        )
    else:
        cur.execute(
            """update raga.projects set revision=revision+1 where id=%s and revision=%s
                       returning revision""",
            (project, base),
        )
    row = cur.fetchone()
    if not row:
        return None
    cur.execute(
        "insert into raga.revisions(project,revision,data) values (%s,%s,%s)",
        (project, row[0], Json(data)),
    )
    bump(cur, "projects")
    return {"id": project, "revision": row[0]}


def parsers(sub):
    pair = sub.add_parser("pair", help="issue a single-use Raga desktop invitation")
    pair.add_argument(
        "--allow", nargs="+", choices=SCOPES, default=["library", "stream"]
    )
    sub.add_parser("devices", help="list paired Raga clients")
    sub.add_parser("revoke", help="revoke a device").add_argument("id", type=uuid.UUID)
    folders = sub.add_parser(
        "folders", help="manage folders shared with paired desktops"
    )
    choices = folders.add_mutually_exclusive_group()
    choices.add_argument("--share", type=Path)
    choices.add_argument("--remove", type=uuid.UUID)
    choices.add_argument("--refresh", action="store_true")
    sub.add_parser(
        "serve", help="serve authenticated Raga API on loopback"
    ).add_argument("--port", type=int, default=8614)


def manage(conn, opts):
    import json

    from . import db

    db.require_current(conn)
    if opts.cmd == "serve":
        from .server import run

        conn.close()
        run(opts.port)
        return 0
    with conn, conn.cursor() as cur:
        if opts.cmd == "pair":
            result = {"code": invite(cur, opts.allow), "expires_in": 300}
        elif opts.cmd == "devices":
            cur.execute(
                "select id,name,scopes,revoked is not null from raga.clients order by created"
            )
            result = [
                dict(zip(("id", "name", "scopes", "revoked"), row))
                for row in cur.fetchall()
            ]
        elif opts.cmd == "revoke":
            cur.execute(
                "update raga.clients set revoked=now() where id=%s", (str(opts.id),)
            )
            result = {"revoked": bool(cur.rowcount)}
        else:
            if opts.share:
                root = opts.share.resolve()
                if not root.is_dir() or root == Path(root.anchor):
                    raise db.RagaDBError("Select an existing music subfolder")
                cur.execute(
                    "insert into raga.roots(id,path) values (%s,%s) on conflict do nothing",
                    (str(uuid.uuid4()), str(root)),
                )
            if opts.remove:
                cur.execute("delete from raga.roots where id=%s", (str(opts.remove),))
                bump(cur, "library")
            if opts.share or opts.remove or opts.refresh:
                scan(cur)
            result = library(cur)["folders"]
    print(json.dumps(result, indent=None if opts.json else 2))
    return 0


def shared(cur, track):
    cur.execute(
        """select exists(select 1 from raga.memberships m join raga.roots r on r.id=m.root
                where m.track=%s and r.online)""",
        (track,),
    )
    return cur.fetchone()[0]

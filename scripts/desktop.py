"""Local RPC for the two native applications. Uses the current install's private cluster."""
import contextlib
import fcntl
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

from collections import defaultdict
from datetime import datetime, timezone

import classifier
from local import ROOT, STATE, PG, REGISTRY, preflight, cluster, runtime_env, owner_id

SETTINGS = STATE / "desktop-settings.json"
PREVIEW_SOCKET = STATE / "preview.sock"
PREVIEW_DAEMON_IDLE_SECONDS = 300.0


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2))
    tmp.replace(path)


def tree(tasks, tags, links):
    roots = {
        c: dict(id=c, title=c.title(), points=0, verified_points=0, self_verified_points=0, unverified_points=0, children=[])
        for c in ("physical", "mental", "financial", "social")
    }
    nodes = {
        t["id"]: dict(
            id="tag-" + str(t["id"]),
            title=t["name"],
            points=0,
            verified_points=0,
            self_verified_points=0,
            unverified_points=0,
            children=[],
        )
        for t in tags
    }
    for t in tags:
        parent = nodes.get(t["parent_tag_id"]) or roots.get(t["category"])
        if parent:
            parent["children"].append(nodes[t["id"]])
    by_task = {}
    for link in links:
        by_task.setdefault(link["task_id"], []).append(link["tag_id"])
    for t in tasks:
        if t["category"] == "unclassified" and "unclassified" not in roots:
            roots["unclassified"] = dict(
                id="unclassified",
                title="Unclassified",
                points=0,
                verified_points=0,
                self_verified_points=0,
                unverified_points=0,
                children=[],
            )
        parents = [nodes[i] for i in by_task.get(t["id"], []) if i in nodes] or [roots.get(t["category"])]
        pts = int(t.get("points") or 0)
        v_pts = int(t.get("verified_points") or 0)
        sv_pts = int(t.get("self_verified_points") or 0)
        uv_pts = int(t.get("unverified_points") or 0)
        for parent in filter(None, parents):
            parent["children"].append(
                dict(
                    id=f"{parent['id']}-task-{t['id']}",
                    title=t["title"],
                    points=pts,
                    verified_points=v_pts,
                    self_verified_points=sv_pts,
                    unverified_points=uv_pts,
                )
            )

    def _rollup(node):
        if not node.get("children"):
            return (
                int(node.get("points") or 0),
                int(node.get("verified_points") or 0),
                int(node.get("self_verified_points") or 0),
                int(node.get("unverified_points") or 0),
            )
        total_p = total_v = total_sv = total_uv = 0
        for child in node["children"]:
            cp, cv, csv, cuv = _rollup(child)
            total_p += cp
            total_v += cv
            total_sv += csv
            total_uv += cuv
        node["points"] = total_p
        node["verified_points"] = total_v
        node["self_verified_points"] = total_sv
        node["unverified_points"] = total_uv
        return total_p, total_v, total_sv, total_uv

    result = list(roots.values())
    for root in result:
        _rollup(root)
    return result


def suggested_tag(choice, governance, router, db):
    """The tag for a suggestion the owner picked: an existing tag, or a Soul Tree path made one."""
    category, path = (choice or {}).get("category"), (choice or {}).get("path")
    if not router.tree_has_path(category, path):
        raise ValueError("That suggestion is no longer in the Soul Tree. Choose another tag.")
    with db.cursor() as cur:
        cur.execute(governance.LOCK)
        return router.resolve_tree_tag(cur, category, list(path))


def _query_preview_daemon(payload, *, socket_path=None, timeout=1.5):
    """Query the warm local Unix-socket preview daemon if running; None on miss."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if not sock_path.exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(sock_path))
            client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            chunks = []
            while True:
                part = client.recv(65536)
                if not part:
                    break
                chunks.append(part)
                if b"\n" in part:
                    break
        raw = b"".join(chunks).decode("utf-8").strip()
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) and "error" not in parsed else None
    except OSError:
        return None
    except ValueError:
        return None


def _reset_preview_daemon(socket_path=None):
    """Tell any running warm preview daemon to reload feedback memory / tree cache."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if not sock_path.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.3)
            client.connect(str(sock_path))
            client.sendall(b'{"__reset__": true}\n')
    except OSError:
        pass


def _maybe_spawn_preview_daemon():
    """Start the idle-expiring warm preview daemon in the background when ONNX assets exist."""
    if os.environ.get("ATMA_DESKTOP_NO_DAEMON") == "1":
        return
    if PREVIEW_SOCKET.exists() or not (STATE / "nlp" / "encoder.onnx").is_file():
        return
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "preview-daemon"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def _stop_preview_daemon(socket_path=None):
    """Ask any running local preview daemon to shut down cleanly."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if not sock_path.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.5)
            client.connect(str(sock_path))
            client.sendall(b'{"__shutdown__": true}\n')
    except OSError:
        pass
    try:
        sock_path.unlink(missing_ok=True)
    except OSError:
        pass


def serve_preview_daemon(*, socket_path=None, idle_seconds=PREVIEW_DAEMON_IDLE_SECONDS):
    """Serve lock-free read-only task previews over a private Unix socket with warm Odin models."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if len(os.fsencode(sock_path)) >= 104:
        return
    lock_path = sock_path.with_suffix(".lock")
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        os.environ.update(runtime_env())
        sys.path.insert(0, str(ROOT / "atma/api"))
        from utils import governance, router

        # Pre-warm classifier + persisted GraphSubtreeIndex once before accepting requests.
        if router.enabled():
            try:
                clf, tree_view = router._load()
                s1 = getattr(clf, "system1", clf)
                if hasattr(s1, "get_index"):
                    s1.get_index(tree_view)
            except Exception:
                pass

        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            os.umask(0o077)
            srv.bind(str(sock_path))
            srv.listen(16)
            srv.settimeout(float(idle_seconds))
            try:
                while True:
                    try:
                        conn, _ = srv.accept()
                    except socket.timeout:
                        break
                    with conn:
                        conn.settimeout(2.0)
                        data = b""
                        while b"\n" not in data and len(data) < 65536:
                            chunk = conn.recv(65536)
                            if not chunk:
                                break
                            data += chunk
                        try:
                            req = json.loads(data.decode("utf-8").strip() or "{}")
                        except ValueError:
                            conn.sendall(b'{"error":"invalid_json"}\n')
                            continue
                        try:
                            if req.get("__shutdown__"):
                                conn.sendall(b'{"ok":true}\n')
                                break
                            if req.get("__reset__"):
                                router.reset()
                                conn.sendall(b'{"ok":true}\n')
                                continue
                            title = str(req.get("title") or "").strip()
                            description = str(req.get("description") or "").strip() or None
                            try:
                                res = governance.preview(title[:500], description and description[:2000])
                            except Exception as exc:
                                res = {"error": str(exc)}
                            conn.sendall((json.dumps(res) + "\n").encode("utf-8"))
                        except OSError:
                            continue
            finally:
                try:
                    sock_path.unlink(missing_ok=True)
                except OSError:
                    pass


def preview(payload):
    """Read-only: what automatic tagging would do for a draft task. Takes no desktop lock."""
    warm = _query_preview_daemon(payload)
    if warm is not None:
        return warm
    os.environ.update(runtime_env())
    sys.path.insert(0, str(ROOT/"atma/api"))
    from utils import governance
    title = str(payload.get("title") or "").strip()
    description = str(payload.get("description") or "").strip() or None
    return governance.preview(title[:500], description and description[:2000])


def operation(action, data):
    os.environ.update(runtime_env())
    _, bindir = preflight()
    running = subprocess.run([bindir/"pg_ctl","-D",PG,"status"],stdout=subprocess.DEVNULL).returncode == 0
    cfg = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {"autoStart":True}
    registry = json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {
        "version":1,"harnesses":{"script":{"kind":"script"}},"domains":{"atma":{"workdir":str(ROOT)}},"jobs":{}}
    # Retire only the exact demo job generated by the previous local installer.
    demo = {"domain":"atma","harness":"script","command":[str(STATE/"base/bin/python"),str(ROOT/"mindmap.py")]}
    if registry["jobs"].get("mindmap") == demo:
        del registry["jobs"]["mindmap"]
        save(REGISTRY, registry)
    if action == "installNLP":
        from nlp_assets import install
        install(STATE/"nlp")
    if action=="classifierSave":
        classifier.configure(data)
    if action=="classify":
        if not running:
            raise ValueError("Start Omni first.")
        subprocess.Popen([sys.executable,str(ROOT/"scripts/classifier.py"),"manual"],
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    if action == "autoStart":
        cfg["autoStart"] = bool(data["enabled"])
        save(SETTINGS, cfg)
    if action in ("start","startAtma") or (action == "openAtma" and cfg["autoStart"]):
        if not running:
            cluster(bindir, os.environ.copy())
            running = True
    if action == "stop" and running:
        with (STATE/"jobs.lock").open("a") as guard:
            try:
                fcntl.flock(guard,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("An automation is running. Stop Omni after it finishes.")
            _stop_preview_daemon()
            subprocess.run([bindir/"pg_ctl","-w","-D",PG,"stop"],check=True)
        running = False
    if action in ("domain","job","enable","run","removeJob","removeDomain"):
        name = data["name"].strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,59}",name):
            raise ValueError("Use a name of 1–60 letters, numbers, spaces, dots, underscores or dashes.")
        if action == "domain":
            if name in registry["domains"]:
                raise ValueError("That domain already exists.")
            registry["domains"][name] = {"workdir":str(ROOT)}
        if action == "job":
            path = Path(data["path"])
            if name in registry["jobs"] or data["domain"] not in registry["domains"]:
                raise ValueError("Choose a unique automation name and an existing domain.")
            if not path.is_absolute() or not path.is_file() or not os.access(path,os.X_OK):
                raise ValueError("Choose an executable file.")
            registry["jobs"][name] = {"domain":data["domain"],"harness":"script","command":[str(path)],"workdir":str(path.parent),"enabled":True}
        if action == "removeJob":
            del registry["jobs"][name]
        if action == "removeDomain":
            if name == "atma" or any(job["domain"] == name for job in registry["jobs"].values()):
                raise ValueError("Only empty custom domains can be removed.")
            del registry["domains"][name]
        if action == "enable":
            registry["jobs"][name]["enabled"] = bool(data["enabled"])
        save(REGISTRY,registry)
        if action == "run":
            if not running:
                raise ValueError("Start Omni first.")
            if not registry["jobs"][name].get("enabled",True):
                raise ValueError("Enable this automation first.")
            with (STATE/"jobs.lock").open("a") as guard, (STATE/"automations.log").open("ab") as log:
                fcntl.flock(guard,fcntl.LOCK_SH)
                subprocess.Popen([STATE/"base/bin/omni","--registry",REGISTRY,"run",name], stdout=log,
                                 stderr=log,stdin=subprocess.DEVNULL,start_new_session=True,pass_fds=(guard.fileno(),))
    platform = {"classifier":classifier.public(),"running":running,"autoStart":cfg["autoStart"],"domains":sorted(registry["domains"]),
                "jobs":[dict(name=k,domain=v["domain"],enabled=v.get("enabled",True)) for k,v in registry["jobs"].items()]}
    if action == "classify":
        platform["classifier"]["report"]["state"] = "running"
    if not running or action not in ("openAtma","startAtma","tasks","add","edit","complete","archive","accept"):
        if running and platform["jobs"]:
            import psycopg2
            conn = psycopg2.connect("dbname=omni")
            try:
                with conn.cursor() as cur:
                    cur.execute("select distinct on (job) job,status from core.runs order by job,id desc")
                    states = dict(cur.fetchall())
                for job in platform["jobs"]:
                    job["status"] = states.get(job["name"],"Never run")
            finally:
                conn.close()
        return platform
    sys.path.insert(0,str(ROOT/"atma/api"))
    from utils import governance, router
    from utils.data import TaskCreate, CompletionData
    from utils.routines import Routine, progress
    from utils.daily import tag_paths
    from utils.db import db
    from main import complete_task_record
    if action in ("add","edit") and not data["title"].strip():
        raise ValueError("Enter a task title.")
    uid = owner_id()
    if action in ("add","edit") and data.get("tag_path"):
        data = dict(data, tag_id=suggested_tag(data["tag_path"], governance, router, db))
    if action == "add":
        governance.create(TaskCreate(title=data["title"].strip(), description=data.get("description") or None,
                                   tag_id=data.get("tag_id"), routine=data.get("routine")), uid, uid)
        _reset_preview_daemon()
    elif action in ("edit","complete","archive","accept"):
        tid = int(data["id"])
        if not db.query("select id from tasks where id=%s and is_active and (assigned_to=%s or assigned_to is null)",(tid,uid)):
            raise ValueError("This task is no longer active.")
        if action == "complete":
            complete_task_record(tid,CompletionData(notes=data.get("notes", "")))
        elif action == "accept":
            if not governance.accept_suggestion(tid, uid, int(data.get("index", 0)), actor="desktop"):
                raise ValueError("This task is no longer active.")
            _reset_preview_daemon()
        elif action == "edit":
            changes = {key:data[key] for key in ("title","description","tag_id","routine") if key in data}
            if changes.get("routine"):
                changes["routine"] = Routine.model_validate(changes["routine"])
            if not governance.edit(tid, changes, owner=uid, reporter="desktop"):
                raise ValueError("This task is no longer active.")
            if "tag_id" in data or "category" in data:
                _reset_preview_daemon()
        else:
            governance.edit(tid, {"is_active":False}, owner=uid, reporter="desktop")
    if action in ("openAtma", "startAtma"):
        _maybe_spawn_preview_daemon()
    from utils.change_feed import revision
    with db.cursor() as cur:
        snapshot_revision = revision(cur)
    tasks = db.query("""select t.id,t.title,t.description,t.category,t.is_active,t.created_at,t.routine,
        t.is_recurring,t.recurrence_pattern,
        t.classification->>'method' as classification_method,t.classification as classification,
        coalesce(sum(c.points),0)::int points,
        coalesce(sum(c.points) filter (where c.credit_state = 'verified'),0)::int verified_points,
        coalesce(sum(c.points) filter (where c.credit_state = 'self_verified'),0)::int self_verified_points,
        coalesce(sum(c.points) filter (where c.credit_state is null or c.credit_state = 'unverified'),0)::int unverified_points,
        count(c.id) filter (where c.credit_state = 'verified')::int verified_completions
        from tasks t left join task_completions c on c.task_id=t.id
        where t.assigned_to=%s or t.assigned_to is null group by t.id order by t.id desc""",(uid,))
    tags = db.query("select id,parent_tag_id,name,category from tags order by name,id")
    links = db.query("select task_id,tag_id from task_tags")
    paths = {r["id"]:" → ".join([r["category"].title(), *r["path"]]) for r in tag_paths()}
    labels = defaultdict(list)
    for link in links:
        if link["tag_id"] in paths:
            labels[link["task_id"]].append(paths[link["tag_id"]])
    history = db.query("""select c.id,c.task_id,c.completed_at,c.points,c.credit_state,c.notes,c.check_in,t.title
        from task_completions c join tasks t on t.id=c.task_id where t.assigned_to=%s or t.assigned_to is null
        order by c.completed_at desc,c.id desc""",(uid,))
    stamps = defaultdict(list)
    for event in history:
        stamp = datetime.fromisoformat(event["completed_at"])
        stamps[event["task_id"]].append(stamp)
        snap = event.get("check_in") or {}
        event.update(title=snap.get("title", event["title"]), day=snap.get("local_day") or stamp.astimezone().date().isoformat())
    now = datetime.now(timezone.utc)
    for task in tasks:
        task["labels"] = sorted(labels[task["id"]])
        decision = task.pop("classification", None)
        task["suggestions"] = [] if task["labels"] else [
            dict(label=governance.path_label(item["category"], item["path"]), confidence=item.get("confidence"))
            for item in governance.suggested_paths(decision)]
        if task["routine"]:
            task["progress"] = progress(task["routine"],datetime.fromisoformat(task["created_at"]),now,stamps[task["id"]])
    return dict(platform,revision=snapshot_revision,tasks=tasks,tree=tree(tasks,tags,links),history=history,
                tag_options=[dict(id=i,label=label) for i,label in sorted(paths.items(),key=lambda pair:pair[1])])


if __name__ == "__main__":
    output = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(),sys.stdout.fileno())
    try:
        os.umask(0o077)
        action, payload = sys.argv[1], json.load(sys.stdin)
        if action == "watch":
            os.environ.update(runtime_env())
            sys.path.insert(0, str(ROOT/"atma/api"))
            from utils.change_feed import wait
            result = {"revision": wait(int(payload["revision"]), 25)}
        elif action == "preview":
            with contextlib.redirect_stdout(sys.stderr):
                result = preview(payload)
        elif action == "preview-daemon":
            with contextlib.redirect_stdout(sys.stderr):
                serve_preview_daemon()
                result = {"ok": True}
        else:
            with (STATE/"desktop.lock").open("a") as lock, contextlib.redirect_stdout(sys.stderr):
                fcntl.flock(lock,fcntl.LOCK_EX)
                result = operation(action, payload)
        print(json.dumps(result),file=output,flush=True)
    except Exception as exc:
        print(json.dumps({"error":str(exc)}),file=output,flush=True)
        sys.exit(1)

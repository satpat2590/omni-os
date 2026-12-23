"""The Omni development board: one shared list of what is being built, by whom, on which branch.

Every agent (Claude Code, Codex, OpenCode, Pi, or a person) and every account on the machine uses the
same board, so two of them never build the same thing in silos.

- A card is claimed by exactly one agent at a time; the claim is a single atomic UPDATE.
- Only the agent holding a card moves it, unless it passes --force (which is recorded).
- Every change appends an event. The event records the agent identity (OMNI_AGENT), the OS user,
  and the database role that wrote it, which the server sets and an agent cannot choose.

The board lives in its own Postgres schema, `board`, at OMNI_BOARD_URL. There is one board for
this repository: `config/board.yaml` names it, and the database must declare the same identity.
Writes require OMNI_AGENT, e.g. "claude-code", "codex", "opencode/omni-dev", "pi", or "human".

Access. One owner role owns the schema; it alone changes it. Every account connects as its own
member role, which may read cards and write through the commands below, but never edit or delete
history (ACCESS). The owner runs `omni board migrate` with OMNI_BOARD_OWNER_URL, which applies the
pending migrations and re-grants every member exactly ACCESS, and `omni board grant|revoke ROLE`
to add or remove an account. `omni board doctor` tells any caller what it can and cannot do.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

import psycopg2
import psycopg2.extras
import yaml
from psycopg2 import sql

from .omnikit_import import ensure_omnikit

ensure_omnikit()
from omnikit.connect import safe_connect_reason  # noqa: E402

from . import board_graph

MIGRATIONS = Path(__file__).resolve().parents[1] / "board"
POINTER_PATH = Path(__file__).resolve().parents[2] / "config" / "board.yaml"
_NOT_CONFIGURED = "board not configured"
STATUSES = ("backlog", "ready", "in_progress", "review", "blocked", "done", "dropped")
LIST_ORDER = ("in_progress", "review", "blocked", "ready", "backlog", "done", "dropped")
OPEN = ("backlog", "ready", "in_progress", "review", "blocked")
SCOPES = ("base", "instance")
DEFAULT_DOMAIN = "platform"
_AGENT = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,59}$")
_DOMAIN = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_LABEL = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,59}$")
_MIGRATION_004_HINT = (
    "board schema is missing domain/labels/metadata columns (migration 004): "
    "ask the board owner to run `omni board migrate`"
)

# What a member role may do to each board table: exactly what the commands need. History is
# append-only, so no member updates or deletes an event. A table missing here is read-only to
# members; a migration that adds a table adds its rule here (a test checks).
ACCESS = {
    "cards": ("SELECT", "INSERT", "UPDATE"),
    "events": ("SELECT", "INSERT"),
    "card_dependencies": ("SELECT", "INSERT", "DELETE"),
    "schema_migrations": ("SELECT",),
    "identity": ("SELECT",),
}
SEQUENCE_ACCESS = ("USAGE", "SELECT")
_FIX = "see `omni board doctor`"


class BoardError(RuntimeError):
    """A board operation was refused, or the board cannot be reached."""


def dsn(env: Optional[dict] = None) -> str:
    """The shared board's connection string. OMNI_BOARD_URL only; never the instance database."""
    env = os.environ if env is None else env
    url = (env.get("OMNI_BOARD_URL") or "").strip()
    if not url:
        raise BoardError(_NOT_CONFIGURED)
    return url


def owner_dsn(env: Optional[dict] = None) -> str:
    """The owner's connection to the same board (OMNI_BOARD_OWNER_URL), else OMNI_BOARD_URL.

    Only the owner's account sets it; agents never receive it (scripts/omni-dispatch passes only
    OMNI_BOARD_URL). It is not a second board and it does not fall back to OMNI_DATABASE_URL.
    """
    env = os.environ if env is None else env
    url = (env.get("OMNI_BOARD_OWNER_URL") or "").strip()
    return url or dsn(env)


def load_pointer(path: Optional[Path] = None) -> dict:
    """The repository's committed board identity: repo slug and board id. No connection string."""
    path = path or POINTER_PATH
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        raise BoardError(_NOT_CONFIGURED) from None
    if not isinstance(raw, dict):
        raise BoardError(_NOT_CONFIGURED)
    repo = str(raw.get("repo") or "").strip()
    board_id = str(raw.get("board_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise BoardError(_NOT_CONFIGURED)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", board_id):
        raise BoardError(_NOT_CONFIGURED)
    return {"repo": repo, "board_id": board_id}


def _identity_row(row) -> tuple:
    if row is None:
        return None, None
    if isinstance(row, dict):
        return row["repo"], row["board_id"]
    return row[0], row[1]


def verify_identity(cur, pointer: Optional[dict] = None) -> dict:
    """Refuse a database that does not declare this repository's board.

    A missing row is ``board not configured`` (the owner has not stamped this database).
    A different repo or board id is a mismatch: this checkout must not use that database.
    """
    pointer = pointer or load_pointer()
    cur.execute("select repo, board_id from board.identity where singleton")
    repo, board_id = _identity_row(cur.fetchone())
    if repo is None:
        raise BoardError(_NOT_CONFIGURED)
    if repo != pointer["repo"] or board_id != pointer["board_id"]:
        raise BoardError(
            f"board identity mismatch: this checkout is {pointer['repo']} board {pointer['board_id']}, "
            f"the database declares {repo} board {board_id}"
        )
    return pointer


def available_migrations() -> list:
    return sorted(p.stem for p in MIGRATIONS.glob("*.sql"))


def agent_name(value: str) -> str:
    """Normalize and validate a board agent identity."""
    name = (value or "").strip().lower()
    if not name:
        raise BoardError("set OMNI_AGENT to who you are (claude-code, codex, opencode/omni-dev, pi, human)")
    if not _AGENT.match(name):
        raise BoardError(f"OMNI_AGENT {name!r}: use lowercase letters, digits and . _ / - (60 max)")
    return name


def agent(env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    return agent_name(env.get("OMNI_AGENT") or "")


def card_id(ref) -> int:
    m = re.fullmatch(r"(?i)(?:omni-)?(\d+)", str(ref).strip())
    if not m:
        raise BoardError(f"not a card: {ref!r} (use 12 or OMNI-12)")
    return int(m.group(1))


def key(card: dict) -> str:
    return f"OMNI-{card['id']}"


def validate_domain(value: str) -> str:
    dom = str(value).strip()
    if not _DOMAIN.fullmatch(dom):
        raise BoardError(
            f"invalid domain {value!r}: use lowercase letters, digits and - (1..40 chars, starting with letter/digit)"
        )
    return dom


def validate_labels(labels: Sequence[str]) -> list[str]:
    if isinstance(labels, str):
        labels = [labels]
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in labels:
        lbl = str(raw).strip().lower()
        if not _LABEL.fullmatch(lbl):
            raise BoardError(
                f"invalid label {raw!r}: use lowercase letters, digits and . _ : / - (1..60 chars)"
            )
        if lbl not in seen:
            seen.add(lbl)
            cleaned.append(lbl)
    return cleaned


def validate_metadata(meta) -> dict:
    if not isinstance(meta, dict):
        raise BoardError("metadata must be a JSON object")
    return meta


def parse_meta_json(raw: str) -> dict:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BoardError(f"invalid --meta-json: {exc.msg}") from None
    if not isinstance(parsed, dict):
        raise BoardError("invalid --meta-json: must be a JSON object")
    return parsed


def parse_priority(value) -> int:
    if isinstance(value, bool):
        raise BoardError("priority must be 1..5 or p1..p5")
    if isinstance(value, int):
        num = value
    else:
        raw = str(value).strip().lower()
        if raw.startswith("p"):
            raw = raw[1:]
        if not raw.isdigit():
            raise BoardError(f"invalid priority {value!r}: use 1..5 or p1..p5")
        num = int(raw)
    if not 1 <= num <= 5:
        raise BoardError(f"invalid priority {value!r}: use 1..5 or p1..p5")
    return num


def _cli_priority(value: str) -> int:
    try:
        return parse_priority(value)
    except BoardError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _merge_label_filters(label: Optional[str], labels: Optional[Sequence[str]]) -> list[str]:
    items: list[str] = []
    if label is not None:
        items.append(label)
    if labels is not None:
        items.extend([labels] if isinstance(labels, str) else list(labels))
    return validate_labels(items) if items else []


def _format_blocker(card: dict) -> str:
    who = f"@{card['assignee']}" if card.get("assignee") else "unassigned"
    parts: list[str] = []
    if card.get("domain"):
        parts.append(str(card["domain"]))
    parts.append(str(card.get("status", "unknown")))
    parts.append(who)
    return f"OMNI-{card['id']} ({', '.join(parts)})"


def _render_status_text(report: dict) -> str:
    lines: list[str] = []
    scope = report.get("scope")
    header = f"Coordination status (scope={scope})" if scope else "Coordination status"
    lines.append(header)

    active_by_tier = report.get("active_by_tier") or {}
    lines.append("")
    lines.append("Active by tier (in_progress / review):")
    if not active_by_tier:
        lines.append("  (none)")
    else:
        for tier in sorted(active_by_tier):
            lines.append(f"  [{tier}]")
            for c in active_by_tier[tier]:
                who = f"@{c['assignee']}" if c.get("assignee") else "unassigned"
                extras: list[str] = []
                if c.get("branch"):
                    extras.append(f"[{c['branch']}]")
                if c.get("pr_url"):
                    extras.append(c["pr_url"])
                if c.get("unblocks"):
                    extras.append(f"(unblocks {c['unblocks']})")
                tail = ("  " + "  ".join(extras)) if extras else ""
                lines.append(f"    OMNI-{c['id']:<4} {c['status']:<12} p{c['priority']} {who:<14} {c['title']}{tail}")

    waiters = report.get("waiters") or []
    lines.append("")
    lines.append("Waiters (blocked open cards):")
    if not waiters:
        lines.append("  (none)")
    else:
        for w in waiters:
            flag = " [CROSS-TIER]" if w.get("cross_tier") else ""
            b_strs = []
            for b in w.get("blockers") or []:
                who = f"@{b['assignee']}" if b.get("assignee") else "unassigned"
                dom = f"{b['domain']}, " if b.get("domain") else ""
                b_strs.append(f"OMNI-{b['id']} ({dom}{b['status']}, {who})")
            lines.append(
                f"  OMNI-{w['id']:<4} [{w['domain']}] {w['status']:<12} p{w['priority']}{flag} {w['title']}"
            )
            if b_strs:
                lines.append("    waiting on: " + ", ".join(b_strs))

    next_by_tier = report.get("next_by_tier") or {}
    lines.append("")
    lines.append("Next runnable by tier (top 3 ready):")
    if not next_by_tier:
        lines.append("  (none)")
    else:
        for tier in sorted(next_by_tier):
            lines.append(f"  [{tier}]")
            for c in next_by_tier[tier]:
                unblocks = f"  (unblocks {c['unblocks']})" if c.get("unblocks") else ""
                lines.append(f"    OMNI-{c['id']:<4} p{c['priority']} {c['scope']:<8} {c['title']}{unblocks}")

    return "\n".join(lines)


class Board:
    def __init__(self, url: Optional[str] = None, *, actor: Optional[str] = None):
        self._url = url
        self._actor = actor

    def _connect(self, url: Optional[str] = None, *, verify: bool = True):
        target = url or self._url or dsn()
        try:
            con = psycopg2.connect(target, connect_timeout=5)
        except psycopg2.Error as exc:
            raise BoardError(
                f"board unreachable: {safe_connect_reason(exc, target, env_var='OMNI_BOARD_URL')}"
            ) from None
        if not verify:
            return con
        try:
            with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("select to_regclass('board.identity') is not null as ok")
                if not cur.fetchone()["ok"]:
                    con.close()
                    raise BoardError(self._behind())
                verify_identity(cur)
        except psycopg2.errors.UndefinedTable:
            con.close()
            raise BoardError(self._behind()) from None
        except psycopg2.errors.InsufficientPrivilege as exc:
            con.close()
            first = str(exc).strip().splitlines()[0]
            raise BoardError(f"insufficient database privilege ({first}); the board's owner runs "
                             f"`omni board grant <your role>` ({_FIX})") from None
        except BoardError:
            con.close()
            raise
        return con

    def _actor_name(self) -> str:
        return agent_name(self._actor) if self._actor is not None else agent()

    def _run(self, fn, url: Optional[str] = None, *, verify: bool = True):
        con = self._connect(url, verify=verify)
        try:
            with con:
                with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    return fn(cur)
        except (psycopg2.errors.UndefinedTable, psycopg2.errors.UndefinedColumn):
            raise BoardError(self._behind()) from None
        except psycopg2.errors.InsufficientPrivilege as exc:
            first = str(exc).strip().splitlines()[0]
            raise BoardError(f"insufficient database privilege ({first}); the board's owner runs "
                             f"`omni board grant <your role>` ({_FIX})") from None
        finally:
            con.close()

    def _behind(self) -> str:
        """Why a table or column is missing: which migrations this checkout has that the board lacks."""
        try:
            con = self._connect(verify=False)
            try:
                with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    pending = self._pending(cur)
            finally:
                con.close()
        except (BoardError, psycopg2.Error):
            pending = None
        if pending is None:
            return f"a board table or column is missing, and the board's migrations can't be read ({_FIX})"
        if pending == available_migrations():
            return f"the board has no tables yet: its owner runs `omni board migrate` ({_FIX})"
        if not pending:
            return f"the board's schema doesn't match this checkout; update the checkout ({_FIX})"
        return (f"the board's schema is behind this checkout (pending: {', '.join(pending)}); its owner runs "
                f"`omni board migrate` with OMNI_BOARD_OWNER_URL ({_FIX})")

    @staticmethod
    def _pending(cur) -> list:
        cur.execute("select to_regclass('board.schema_migrations') is not null as ok")
        if not cur.fetchone()["ok"]:
            return available_migrations()
        cur.execute("select version from board.schema_migrations")
        done = {r["version"] for r in cur.fetchall()}
        return [v for v in available_migrations() if v not in done]

    @staticmethod
    def _ownership(cur) -> tuple:
        """(the board schema's owner role or None, whether the current role may act as it)."""
        cur.execute("select r.rolname as owner, pg_has_role(current_user, n.nspowner, 'USAGE') as mine "
                    "from pg_namespace n join pg_roles r on r.oid = n.nspowner where n.nspname = 'board'")
        row = cur.fetchone()
        if not row:
            cur.execute("select has_database_privilege(current_database(), 'CREATE') as mine")
            return None, bool(cur.fetchone()["mine"])
        return row["owner"], bool(row["mine"])

    @staticmethod
    def _members(cur) -> list:
        """Roles granted USAGE on the board schema, other than its owner."""
        cur.execute("select distinct r.rolname from pg_namespace n cross join lateral aclexplode(n.nspacl) a "
                    "join pg_roles r on r.oid = a.grantee where n.nspname = 'board' "
                    "and a.privilege_type = 'USAGE' and a.grantee <> n.nspowner order by 1")
        return [r["rolname"] for r in cur.fetchall()]

    @staticmethod
    def _relations(cur) -> list:
        cur.execute("select c.relname, c.relkind from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                    "where n.nspname = 'board' and c.relkind in ('r', 'p', 'v', 'S') order by c.relname")
        return [dict(r) for r in cur.fetchall()]

    @classmethod
    def _apply_access(cls, cur, roles) -> dict:
        """Give each member role exactly ACCESS on every board table (and use of its sequences)."""
        granted = {}
        for rel in cls._relations(cur):
            sequence = rel["relkind"] == "S"
            privs = SEQUENCE_ACCESS if sequence else ACCESS.get(rel["relname"], ("SELECT",))
            kind = sql.SQL("sequence" if sequence else "table")
            target = sql.Identifier("board", rel["relname"])
            for role in roles:
                who = sql.Identifier(role)
                cur.execute(sql.SQL("revoke all on {} {} from {}").format(kind, target, who))
                cur.execute(sql.SQL("grant {} on {} {} to {}").format(
                    sql.SQL(", ").join(sql.SQL(p) for p in privs), kind, target, who))
            granted[rel["relname"]] = list(privs)
        return granted

    def _require_owner(self, cur, action: str) -> str:
        owner, mine = self._ownership(cur)
        if owner is None:
            raise BoardError(f"the board has no tables yet: its owner runs `omni board migrate` first ({_FIX})")
        if not mine:
            raise BoardError(f"only the board's owner ({owner}) can {action}: set OMNI_BOARD_OWNER_URL "
                             f"to its connection ({_FIX})")
        return owner

    def _event(self, cur, cid: int, kind: str, data: Optional[dict] = None) -> None:
        cur.execute("insert into board.events (card_id, os_user, actor, kind, data) values (%s, %s, %s, %s, %s)",
                    (cid, getpass.getuser(), self._actor_name(), kind, json.dumps(data or {})))

    @staticmethod
    def _has_dependencies_table(cur) -> bool:
        cur.execute("select to_regclass('board.card_dependencies') is not null as ok")
        return bool(cur.fetchone()["ok"])

    @staticmethod
    def _has_domain_columns(cur) -> bool:
        cur.execute(
            "select count(*) as n "
            "from pg_catalog.pg_attribute a "
            "where a.attrelid = 'board.cards'::pg_catalog.regclass "
            "and a.attname in ('domain', 'labels', 'metadata') "
            "and not a.attisdropped"
        )
        return int(cur.fetchone()["n"]) == 3

    @classmethod
    def _require_domain_columns(cls, cur) -> None:
        if not cls._has_domain_columns(cur):
            raise BoardError(_MIGRATION_004_HINT)

    @classmethod
    def _all_edges(cls, cur) -> list[tuple[int, int]]:
        if not cls._has_dependencies_table(cur):
            return []
        cur.execute("select card_id, depends_on_id from board.card_dependencies order by card_id, depends_on_id")
        return [(r["card_id"], r["depends_on_id"]) for r in cur.fetchall()]

    # ---- schema and access (the owner's commands, except doctor)
    def _owner_url(self) -> Optional[str]:
        return self._url or owner_dsn()

    def migrate(self) -> list:
        """Apply pending migrations as the owner, then re-grant every member exactly ACCESS.

        A member may run it: with nothing pending it changes nothing; with migrations pending it is
        refused with what is pending and who can apply it.
        """
        def go(cur):
            owner, mine = self._ownership(cur)
            pending = self._pending(cur) if owner else available_migrations()
            if not mine:
                if not pending:
                    return []
                raise BoardError(f"the board's schema is behind this checkout (pending: {', '.join(pending)}); only "
                                 f"its owner ({owner or 'a role that may create schemas'}) can apply them: set "
                                 f"OMNI_BOARD_OWNER_URL to the owner's connection and rerun ({_FIX})")
            if owner is None:
                cur.execute("create schema board")
            cur.execute("create table if not exists board.schema_migrations ("
                        "version text primary key, applied_at timestamptz not null default now())")
            applied = []
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.stem not in pending:
                    continue
                cur.execute(path.read_text())
                cur.execute("insert into board.schema_migrations (version) values (%s)", (path.stem,))
                applied.append(path.name)
            self._stamp_identity(cur)
            self._apply_access(cur, self._members(cur))
            return applied
        return self._run(go, self._owner_url(), verify=False)

    def _stamp_identity(self, cur) -> Optional[dict]:
        """Insert this repository's identity, or refuse a database already stamped as another board.

        A checkout that has not applied 005 yet has no identity table. Stamping waits for that migration.
        """
        cur.execute("select to_regclass('board.identity') is not null as ok")
        if not cur.fetchone()["ok"]:
            return None
        pointer = load_pointer()
        cur.execute("select repo, board_id from board.identity where singleton")
        repo, board_id = _identity_row(cur.fetchone())
        if repo is None:
            cur.execute(
                "insert into board.identity (singleton, repo, board_id) values (true, %s, %s)",
                (pointer["repo"], pointer["board_id"]),
            )
            return pointer
        if repo != pointer["repo"] or board_id != pointer["board_id"]:
            raise BoardError(
                f"board identity mismatch: this checkout is {pointer['repo']} board {pointer['board_id']}, "
                f"the database declares {repo} board {board_id}"
            )
        return pointer

    def grant(self, role: str) -> dict:
        """Make an existing login role a board member (owner only)."""
        def go(cur):
            self._require_owner(cur, "grant access")
            cur.execute("select to_regclass('board.identity') is not null as ok")
            if cur.fetchone()["ok"]:
                verify_identity(cur)
            cur.execute("select rolname from pg_roles where rolname = %s", (role,))
            if not cur.fetchone():
                raise BoardError(f"no database role {role!r}: create it first (create role ... login)")
            who = sql.Identifier(role)
            cur.execute("select current_database() as db")
            cur.execute(sql.SQL("grant connect on database {} to {}").format(
                sql.Identifier(cur.fetchone()["db"]), who))
            cur.execute(sql.SQL("grant usage on schema board to {}").format(who))
            return {"role": role, "granted": self._apply_access(cur, [role])}
        return self._run(go, self._owner_url(), verify=False)

    def revoke(self, role: str) -> dict:
        """Remove a member role's access to the board (owner only). Its history stays."""
        def go(cur):
            owner = self._require_owner(cur, "revoke access")
            cur.execute("select to_regclass('board.identity') is not null as ok")
            if cur.fetchone()["ok"]:
                verify_identity(cur)
            if role == owner:
                raise BoardError("the owner can't revoke itself")
            if role not in self._members(cur):
                return {"role": role, "revoked": False}
            who = sql.Identifier(role)
            for rel in self._relations(cur):
                kind = sql.SQL("sequence" if rel["relkind"] == "S" else "table")
                cur.execute(sql.SQL("revoke all on {} {} from {}").format(
                    kind, sql.Identifier("board", rel["relname"]), who))
            cur.execute(sql.SQL("revoke usage on schema board from {}").format(who))
            return {"role": role, "revoked": True}
        return self._run(go, self._owner_url(), verify=False)

    def doctor(self) -> dict:
        """What this caller can do on the board: its identity, the schema's state, missing privileges."""
        try:
            actor, actor_error = self._actor_name(), None
        except BoardError as exc:
            actor, actor_error = None, str(exc)
        def go(cur):
            cur.execute("select current_user as role, current_database() as db")
            me = cur.fetchone()
            owner, mine = self._ownership(cur)
            cur.execute("select has_schema_privilege(current_user, n.oid, 'USAGE') as ok "
                        "from pg_namespace n where n.nspname = 'board'")
            row = cur.fetchone()
            if row and not row["ok"]:
                problems = [f"no access to the board: its owner ({owner}) runs `omni board grant {me['role']}`"]
                problems += [actor_error] if actor_error else []
                return {"role": me["role"], "database": me["db"], "os_user": getpass.getuser(), "agent": actor,
                        "owner": owner, "is_owner": False, "applied": [], "pending": [], "members": [],
                        "missing": {}, "problems": problems, "ok": False}
            pending = self._pending(cur) if owner else available_migrations()
            missing = {}
            if owner:
                for rel in self._relations(cur):
                    sequence = rel["relkind"] == "S"
                    needed = SEQUENCE_ACCESS if sequence else ACCESS.get(rel["relname"], ("SELECT",))
                    check = "has_sequence_privilege" if sequence else "has_table_privilege"
                    lacks = []
                    for priv in needed:
                        cur.execute(f"select {check}(current_user, %s, %s) as ok", (f"board.{rel['relname']}", priv))
                        if not cur.fetchone()["ok"]:
                            lacks.append(priv)
                    if lacks:
                        missing[rel["relname"]] = lacks
            problems = []
            if pending:
                problems.append(f"schema behind: {', '.join(pending)} pending; the owner"
                                + (" (you)" if mine else f" ({owner})" if owner else "")
                                + " runs `omni board migrate`")
            if missing:
                problems.append("missing privileges: " + "; ".join(f"{t} {', '.join(p)}" for t, p in missing.items())
                                + f"; the owner runs `omni board grant {me['role']}`")
            if actor_error:
                problems.append(actor_error)
            identity = None
            cur.execute("select to_regclass('board.identity') is not null as ok")
            if cur.fetchone()["ok"]:
                cur.execute("select has_table_privilege(current_user, 'board.identity', 'SELECT') as ok")
                if cur.fetchone()["ok"]:
                    cur.execute("select repo, board_id from board.identity where singleton")
                    repo, board_id = _identity_row(cur.fetchone())
                    if repo is None:
                        problems.append(_NOT_CONFIGURED)
                    else:
                        identity = {"repo": repo, "board_id": board_id}
                        pointer = load_pointer()
                        if repo != pointer["repo"] or board_id != pointer["board_id"]:
                            problems.append(
                                f"board identity mismatch: this checkout is {pointer['repo']} board "
                                f"{pointer['board_id']}, the database declares {repo} board {board_id}"
                            )
            return {"role": me["role"], "database": me["db"], "os_user": getpass.getuser(), "agent": actor,
                    "owner": owner, "is_owner": mine, "applied": [v for v in available_migrations() if v not in pending],
                    "pending": pending, "members": self._members(cur) if owner else [], "missing": missing,
                    "identity": identity, "problems": problems, "ok": not problems}
        return self._run(go, verify=False)

    # ---- reads
    def list(
        self,
        statuses=OPEN,
        scope: Optional[str] = None,
        mine: bool = False,
        domain: Optional[str] = None,
        label: Optional[str] = None,
        labels: Optional[Sequence[str]] = None,
    ) -> list:
        domain_val = validate_domain(domain) if domain is not None else None
        label_vals = _merge_label_filters(label, labels)
        def go(cur):
            if domain_val is not None or label_vals:
                self._require_domain_columns(cur)
            q = "select * from board.cards where status = any(%s)"
            args = [list(statuses)]
            if scope:
                q += " and scope = %s"
                args.append(scope)
            if domain_val is not None:
                q += " and domain = %s"
                args.append(domain_val)
            if label_vals:
                q += " and labels @> %s::text[]"
                args.append(label_vals)
            if mine:
                q += " and assignee = %s"
                args.append(self._actor_name())
            cur.execute(q + " order by array_position(%s, status), priority, id", args + [list(LIST_ORDER)])
            return [dict(r) for r in cur.fetchall()]
        return self._run(go)

    def vocabulary(self) -> dict:
        """The domains and labels already in use on the board.

        A remote caller may add a card only with these values, so a new client cannot fragment
        the board's filters with invented tags. ``platform`` is always available as the default
        domain, even before its first card exists.
        """
        def go(cur):
            self._require_domain_columns(cur)
            cur.execute("select distinct domain from board.cards order by 1")
            domains = {row["domain"] for row in cur.fetchall()}
            domains.add(DEFAULT_DOMAIN)
            cur.execute("select distinct l.label from board.cards c, unnest(c.labels) as l(label) order by 1")
            labels = [row["label"] for row in cur.fetchall()]
            return {"domains": sorted(domains), "labels": labels}
        return self._run(go)

    def show(self, ref) -> dict:
        cid = card_id(ref)
        def go(cur):
            cur.execute("select * from board.cards where id = %s", (cid,))
            card = cur.fetchone()
            if not card:
                raise BoardError(f"no card OMNI-{cid}")
            if self._has_dependencies_table(cur):
                cur.execute("select depends_on_id from board.card_dependencies where card_id = %s order by depends_on_id", (cid,))
                depends_on = [r["depends_on_id"] for r in cur.fetchall()]
                cur.execute("select card_id from board.card_dependencies where depends_on_id = %s order by card_id", (cid,))
                blocks = [r["card_id"] for r in cur.fetchall()]
            else:
                depends_on, blocks = [], []
            cur.execute("select at, account, os_user, actor, kind, data from board.events "
                        "where card_id = %s order by id", (cid,))
            events = [dict(e) for e in cur.fetchall()]
            return dict(card, depends_on=depends_on, blocks=blocks, events=events)
        return self._run(go)

    def dependencies(self, card) -> dict:
        cid = card_id(card)
        def go(cur):
            cur.execute("select id from board.cards where id = %s", (cid,))
            if not cur.fetchone():
                raise BoardError(f"no card OMNI-{cid}")
            cur.execute(
                "select c.id, c.status from board.card_dependencies d "
                "join board.cards c on c.id = d.depends_on_id "
                "where d.card_id = %s order by c.id",
                (cid,),
            )
            dep_rows = [dict(r) for r in cur.fetchall()]
            depends_on = [r["id"] for r in dep_rows]
            dep_cards = {r["id"]: r for r in dep_rows}
            dep_edges = [(cid, r["id"]) for r in dep_rows]
            blocked_by = board_graph.blocking_deps(cid, dep_cards, dep_edges)
            cur.execute(
                "select card_id from board.card_dependencies where depends_on_id = %s order by card_id",
                (cid,),
            )
            blocks = [r["card_id"] for r in cur.fetchall()]
            return {"card_id": cid, "depends_on": depends_on, "blocks": blocks, "blocked_by": blocked_by}
        return self._run(go)

    def graph(
        self,
        statuses=OPEN,
        scope: Optional[str] = None,
        domain: Optional[str] = None,
        label: Optional[str] = None,
        labels: Optional[Sequence[str]] = None,
    ) -> dict:
        if scope and scope not in SCOPES:
            raise BoardError(f"scope must be one of {', '.join(SCOPES)}")
        domain_val = validate_domain(domain) if domain is not None else None
        label_vals = _merge_label_filters(label, labels)
        def go(cur):
            if domain_val is not None or label_vals:
                self._require_domain_columns(cur)
            q = "select * from board.cards where status = any(%s)"
            args = [list(statuses)]
            if scope:
                q += " and scope = %s"
                args.append(scope)
            if domain_val is not None:
                q += " and domain = %s"
                args.append(domain_val)
            if label_vals:
                q += " and labels @> %s::text[]"
                args.append(label_vals)
            cur.execute(q + " order by priority, id", args)
            cards = [dict(r) for r in cur.fetchall()]
            card_ids = {c["id"] for c in cards}
            all_edges = self._all_edges(cur)
            edges = [(c, d) for c, d in all_edges if c in card_ids and d in card_ids]
            try:
                order = board_graph.topological_order(cards, edges)
            except ValueError:
                order = [c["id"] for c in cards]
            unblocks = board_graph.downstream_counts(cards, edges)
            cur.execute("select * from board.cards order by priority, id")
            all_cards = [dict(r) for r in cur.fetchall()]
            runnable = [c["id"] for c in board_graph.runnable_cards(all_cards, all_edges) if c["id"] in card_ids]
            return {
                "cards": cards,
                "edges": [{"card_id": c, "depends_on_id": d} for c, d in edges],
                "order": order,
                "unblocks": unblocks,
                "runnable": runnable,
            }
        return self._run(go)

    def next_cards(
        self,
        scope: Optional[str] = None,
        domain: Optional[str] = None,
        label: Optional[str] = None,
        labels: Optional[Sequence[str]] = None,
    ) -> list:
        if scope and scope not in SCOPES:
            raise BoardError(f"scope must be one of {', '.join(SCOPES)}")
        domain_val = validate_domain(domain) if domain is not None else None
        label_vals = _merge_label_filters(label, labels)
        def go(cur):
            if domain_val is not None or label_vals:
                self._require_domain_columns(cur)
            cur.execute("select * from board.cards order by priority, id")
            all_cards = [dict(r) for r in cur.fetchall()]
            all_edges = self._all_edges(cur)
            runnable = board_graph.runnable_cards(all_cards, all_edges)
            if scope:
                runnable = [c for c in runnable if c["scope"] == scope]
            if domain_val is not None:
                runnable = [c for c in runnable if c.get("domain") == domain_val]
            if label_vals:
                want = set(label_vals)
                runnable = [c for c in runnable if want.issubset(c.get("labels") or ())]
            return runnable
        return self._run(go)

    def status(self, scope: Optional[str] = None) -> dict:
        """Read-only multi-tier coordination snapshot: active work, waiters, and next runnable cards."""
        if scope and scope not in SCOPES:
            raise BoardError(f"scope must be one of {', '.join(SCOPES)}")

        def go(cur):
            cur.execute("select * from board.cards order by priority, id")
            all_cards = [dict(r) for r in cur.fetchall()]
            all_by_id = {int(c["id"]): c for c in all_cards}
            all_edges = self._all_edges(cur)
            counts = board_graph.downstream_counts(all_cards, all_edges)

            visible = [c for c in all_cards if not scope or c["scope"] == scope]

            active_by_tier: dict[str, list[dict]] = {}
            active_cards = [c for c in visible if c["status"] in ("in_progress", "review")]
            active_cards.sort(key=lambda c: (c["status"] != "in_progress", int(c["priority"]), int(c["id"])))
            for c in active_cards:
                tier = c.get("domain") or DEFAULT_DOMAIN
                active_by_tier.setdefault(tier, []).append({
                    "id": c["id"],
                    "title": c["title"],
                    "status": c["status"],
                    "priority": c["priority"],
                    "scope": c["scope"],
                    "domain": tier,
                    "assignee": c.get("assignee"),
                    "branch": c.get("branch"),
                    "pr_url": c.get("pr_url"),
                    "unblocks": counts.get(int(c["id"]), 0),
                })

            waiters: list[dict] = []
            for c in visible:
                if c["status"] not in OPEN:
                    continue
                blocker_ids = board_graph.blocking_deps(int(c["id"]), all_by_id, all_edges)
                if not blocker_ids:
                    continue
                tier = c.get("domain") or DEFAULT_DOMAIN
                blocker_entries: list[dict] = []
                for bid in blocker_ids:
                    bc = all_by_id.get(bid)
                    b_domain = (bc.get("domain") if bc else None) or DEFAULT_DOMAIN
                    blocker_entries.append({
                        "id": bid,
                        "domain": b_domain,
                        "status": bc.get("status", "unknown") if bc else "unknown",
                        "assignee": bc.get("assignee") if bc else None,
                    })
                waiters.append({
                    "id": c["id"],
                    "title": c["title"],
                    "status": c["status"],
                    "priority": c["priority"],
                    "scope": c["scope"],
                    "domain": tier,
                    "assignee": c.get("assignee"),
                    "cross_tier": any(b["domain"] != tier for b in blocker_entries),
                    "blockers": blocker_entries,
                })
            waiters.sort(key=lambda w: (not w["cross_tier"], int(w["priority"]), int(w["id"])))

            runnable = board_graph.runnable_cards(all_cards, all_edges)
            if scope:
                runnable = [c for c in runnable if c["scope"] == scope]
            next_by_tier: dict[str, list[dict]] = {}
            for c in runnable:
                tier = c.get("domain") or DEFAULT_DOMAIN
                bucket = next_by_tier.setdefault(tier, [])
                if len(bucket) < 3:
                    bucket.append({
                        "id": c["id"],
                        "title": c["title"],
                        "status": c["status"],
                        "priority": c["priority"],
                        "scope": c["scope"],
                        "domain": tier,
                        "unblocks": c.get("unblocks", 0),
                    })

            return {
                "scope": scope,
                "active_by_tier": dict(sorted(active_by_tier.items())),
                "waiters": waiters,
                "next_by_tier": dict(sorted(next_by_tier.items())),
            }

        return self._run(go)

    def _write_card(self, cur, cid: int, version: int, assignment_sql: str, params: tuple,
                    extra_sql: str = "", extra_params: tuple = ()) -> Optional[dict]:
        """Compare-and-set one card. None means the row changed or the predicate no longer holds."""
        cur.execute(
            f"update board.cards set {assignment_sql}, version = version + 1, updated_at = now() "
            f"where id = %s and version = %s {extra_sql} returning *",
            (*params, cid, version, *extra_params),
        )
        row = cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    def _conflict(cid: int) -> BoardError:
        return BoardError(f"board conflict: OMNI-{cid} changed; retry")

    # ---- writes
    def add(
        self,
        title: str,
        body: str = "",
        scope: str = "base",
        priority: int = 3,
        status: str = "backlog",
        domain: Optional[str] = None,
        labels: Optional[Sequence[str]] = None,
        metadata: Optional[dict] = None,
    ) -> dict:
        if scope not in SCOPES:
            raise BoardError(f"scope must be one of {', '.join(SCOPES)}")
        if status not in ("backlog", "ready"):
            raise BoardError("a new card starts in backlog or ready")
        prio = parse_priority(priority)
        domain_val = validate_domain(domain) if domain is not None else None
        label_vals = validate_labels(labels) if labels is not None else None
        meta_val = validate_metadata(metadata) if metadata is not None else None
        uses_004 = any(x is not None for x in (domain_val, label_vals, meta_val))
        me = self._actor_name()
        def go(cur):
            if uses_004:
                self._require_domain_columns(cur)
                cur.execute(
                    "insert into board.cards "
                    "(title, body, scope, priority, status, created_by, domain, labels, metadata) "
                    "values (%s, %s, %s, %s, %s, %s, %s, %s::text[], %s::jsonb) returning *",
                    (
                        title.strip(),
                        body,
                        scope,
                        prio,
                        status,
                        me,
                        domain_val or DEFAULT_DOMAIN,
                        label_vals if label_vals is not None else [],
                        json.dumps(meta_val if meta_val is not None else {}),
                    ),
                )
            else:
                cur.execute(
                    "insert into board.cards (title, body, scope, priority, status, created_by) "
                    "values (%s, %s, %s, %s, %s, %s) returning *",
                    (title.strip(), body, scope, prio, status, me),
                )
            card = dict(cur.fetchone())
            event_data: dict = {"title": card["title"], "scope": scope}
            if "domain" in card:
                event_data["domain"] = card["domain"]
            if card.get("labels"):
                event_data["labels"] = card["labels"]
            self._event(cur, card["id"], "created", event_data)
            return card
        return self._run(go)

    def claim(self, ref, branch: Optional[str] = None, force: bool = False) -> dict:
        cid, me = card_id(ref), self._actor_name()
        def go(cur):
            cur.execute("select * from board.cards where id = %s", (cid,))
            now = cur.fetchone()
            if not now:
                raise BoardError(f"no card OMNI-{cid}")
            if now["status"] in ("done", "dropped"):
                raise BoardError(f"OMNI-{cid} is {now['status']}")
            if now["assignee"] and now["assignee"] != me:
                raise BoardError(f"OMNI-{cid} is claimed by {now['assignee']}; coordinate there, don't fork the work")
            if self._has_dependencies_table(cur):
                if self._has_domain_columns(cur):
                    cur.execute(
                        "select c.id, c.domain, c.status, c.assignee from board.card_dependencies d "
                        "join board.cards c on c.id = d.depends_on_id "
                        "where d.card_id = %s order by c.id",
                        (cid,),
                    )
                else:
                    cur.execute(
                        "select c.id, c.status, c.assignee from board.card_dependencies d "
                        "join board.cards c on c.id = d.depends_on_id "
                        "where d.card_id = %s order by c.id",
                        (cid,),
                    )
                dep_rows = [dict(r) for r in cur.fetchall()]
                dep_cards = {r["id"]: r for r in dep_rows}
                dep_edges = [(cid, r["id"]) for r in dep_rows]
                blockers = board_graph.blocking_deps(cid, dep_cards, dep_edges)
            else:
                dep_cards = {}
                blockers = []
            if blockers and not force:
                names = ", ".join(_format_blocker(dep_cards.get(b, {"id": b, "status": "unknown"})) for b in blockers)
                raise BoardError(
                    f"OMNI-{cid} is blocked by unfinished dependencies: {names} (finish them first, or use --force)"
                )
            card = self._write_card(
                cur, cid, now["version"],
                "assignee = %s, claimed_at = coalesce(claimed_at, now()), status = 'in_progress', "
                "branch = coalesce(%s, branch)",
                (me, branch),
                "and (assignee is null or assignee = %s) and status not in ('done', 'dropped')",
                (me,),
            )
            if card is None:
                raise self._conflict(cid)
            event_data: dict = {"branch": card["branch"]}
            if blockers and force:
                event_data["forced_deps"] = blockers
            self._event(cur, cid, "claimed", event_data)
            return card
        return self._run(go)

    def depend(self, card, depends_on) -> dict:
        cid, dep_id = card_id(card), card_id(depends_on)
        self._actor_name()
        if cid == dep_id:
            raise BoardError(f"OMNI-{cid} cannot depend on itself")
        def go(cur):
            cur.execute("lock table board.card_dependencies in share row exclusive mode")
            cur.execute("select id from board.cards where id in (%s, %s)", (cid, dep_id))
            found = {r["id"] for r in cur.fetchall()}
            if cid not in found:
                raise BoardError(f"no card OMNI-{cid}")
            if dep_id not in found:
                raise BoardError(f"no card OMNI-{dep_id}")
            edges = self._all_edges(cur)
            if board_graph.would_create_cycle(edges, cid, dep_id):
                raise BoardError(f"cannot add dependency: OMNI-{cid} -> OMNI-{dep_id} would create a cycle")
            cur.execute(
                "insert into board.card_dependencies (card_id, depends_on_id) values (%s, %s) "
                "on conflict do nothing returning card_id",
                (cid, dep_id),
            )
            added = cur.fetchone() is not None
            if added:
                cur.execute("update board.cards set updated_at = now() where id = %s", (cid,))
                self._event(cur, cid, "dep_added", {"depends_on": dep_id})
            return {"card_id": cid, "depends_on_id": dep_id, "added": added}
        return self._run(go)

    def undepend(self, card, depends_on) -> dict:
        cid, dep_id = card_id(card), card_id(depends_on)
        self._actor_name()
        def go(cur):
            cur.execute("select id from board.cards where id = %s", (cid,))
            if not cur.fetchone():
                raise BoardError(f"no card OMNI-{cid}")
            cur.execute(
                "delete from board.card_dependencies where card_id = %s and depends_on_id = %s returning card_id",
                (cid, dep_id),
            )
            removed = cur.fetchone() is not None
            if removed:
                cur.execute("update board.cards set updated_at = now() where id = %s", (cid,))
                self._event(cur, cid, "dep_removed", {"depends_on": dep_id})
            return {"card_id": cid, "depends_on_id": dep_id, "removed": removed}
        return self._run(go)

    def _read_card(self, cur, cid: int) -> dict:
        cur.execute("select * from board.cards where id = %s", (cid,))
        card = cur.fetchone()
        if not card:
            raise BoardError(f"no card OMNI-{cid}")
        return card

    def _holder_check(self, card: dict, cid: int, force: bool) -> None:
        if card["assignee"] and card["assignee"] != self._actor_name() and not force:
            raise BoardError(f"OMNI-{cid} is held by {card['assignee']}; only they move it (or use --force, which is recorded)")

    def move(self, ref, status: str, note: str = "", force: bool = False) -> dict:
        if status not in STATUSES:
            raise BoardError(f"status must be one of {', '.join(STATUSES)}")
        cid = card_id(ref)
        def go(cur):
            card = self._read_card(cur, cid)
            self._holder_check(card, cid, force)
            if status == "in_progress" and not card["assignee"]:
                raise BoardError(f"claim OMNI-{cid} to start it (`omni board claim {cid}`)")
            release = status in ("backlog", "ready", "done", "dropped")
            assignment = "status = %s"
            if release:
                assignment += ", assignee = null, claimed_at = null"
            moved = self._write_card(
                cur, cid, card["version"], assignment, (status,),
                "and status = %s and (assignee is not distinct from %s or %s)",
                (card["status"], card["assignee"], force),
            )
            if moved is None:
                raise self._conflict(cid)
            self._event(cur, cid, "moved", {"from": card["status"], "to": status, "note": note,
                                           "forced": bool(force and card["assignee"] and card["assignee"] != self._actor_name())})
            return moved
        return self._run(go)

    def release(self, ref, note: str = "", force: bool = False) -> dict:
        cid = card_id(ref)
        def go(cur):
            card = self._read_card(cur, cid)
            self._holder_check(card, cid, force)
            status = "ready" if card["status"] == "in_progress" else card["status"]
            released = self._write_card(
                cur, cid, card["version"],
                "assignee = null, claimed_at = null, status = %s",
                (status,),
                "and (assignee is not distinct from %s or %s)",
                (card["assignee"], force),
            )
            if released is None:
                raise self._conflict(cid)
            self._event(cur, cid, "released", {"was": card["assignee"], "note": note})
            return released
        return self._run(go)

    def comment(self, ref, text: str) -> dict:
        cid = card_id(ref)
        if not text.strip():
            raise BoardError("write something")
        def go(cur):
            cur.execute("select id from board.cards where id = %s", (cid,))
            if not cur.fetchone():
                raise BoardError(f"no card OMNI-{cid}")
            cur.execute("update board.cards set updated_at = now() where id = %s", (cid,))
            self._event(cur, cid, "commented", {"text": text.strip()})
            return {"id": cid, "comment": text.strip()}
        return self._run(go)

    def link(self, ref, branch: Optional[str] = None, pr: Optional[str] = None) -> dict:
        cid = card_id(ref)
        if not branch and not pr:
            raise BoardError("give --branch and/or --pr")
        def go(cur):
            current = self._read_card(cur, cid)
            card = self._write_card(
                cur, cid, current["version"],
                "branch = coalesce(%s, branch), pr_url = coalesce(%s, pr_url)",
                (branch, pr),
            )
            if card is None:
                raise self._conflict(cid)
            self._event(cur, cid, "linked", {"branch": branch, "pr": pr})
            return card
        return self._run(go)

    def edit(
        self,
        ref,
        title=None,
        body=None,
        priority=None,
        scope=None,
        domain=None,
        labels=None,
        metadata=None,
    ) -> dict:
        cid = card_id(ref)
        changes: dict = {}
        if title is not None:
            changes["title"] = title
        if body is not None:
            changes["body"] = body
        if priority is not None:
            changes["priority"] = parse_priority(priority)
        if scope is not None:
            if scope not in SCOPES:
                raise BoardError(f"scope must be one of {', '.join(SCOPES)}")
            changes["scope"] = scope
        if domain is not None:
            changes["domain"] = validate_domain(domain)
        if labels is not None:
            changes["labels"] = validate_labels(labels)
        if metadata is not None:
            changes["metadata"] = validate_metadata(metadata)
        if not changes:
            raise BoardError("nothing to change")
        uses_004 = any(k in changes for k in ("domain", "labels", "metadata"))
        def go(cur):
            if uses_004:
                self._require_domain_columns(cur)
            set_parts = []
            params = []
            for k, v in changes.items():
                if k == "labels":
                    set_parts.append("labels = %s::text[]")
                    params.append(v)
                elif k == "metadata":
                    set_parts.append("metadata = %s::jsonb")
                    params.append(json.dumps(v))
                else:
                    set_parts.append(f"{k} = %s")
                    params.append(v)
            current = self._read_card(cur, cid)
            sets = ", ".join(set_parts)
            card = self._write_card(cur, cid, current["version"], sets, tuple(params))
            if card is None:
                raise self._conflict(cid)
            self._event(cur, cid, "edited", {k: (v if k != "body" else "(changed)") for k, v in changes.items()})
            return card
        return self._run(go)

    def reconcile_merged(self, merged_prs, *, dry_run: bool = False, force: bool = False) -> dict:
        """Move open cards whose linked pull request is merged to done.

        ``merged_prs`` may contain PR URLs, #numbers, or numbers for this repository.
        Compare-and-set protects each write; a held card is refused unless ``force`` is
        given, and the forced move is recorded in the card's history. Re-running is a
        no-op once the cards are done.
        """
        try:
            repo = load_pointer()["repo"]
        except BoardError:
            repo = None
        wanted = {pr_ref(item, repo) for item in merged_prs}
        me = None if dry_run else self._actor_name()

        def go(cur):
            cur.execute(
                "select * from board.cards where status = any(%s) and pr_url is not null order by id",
                (list(OPEN),),
            )
            planned, moved = [], []
            for row in cur.fetchall():
                card = dict(row)
                key = parse_pr_url(card.get("pr_url"))
                if key is None or key not in wanted:
                    continue
                entry = {
                    "id": card["id"],
                    "title": card["title"],
                    "from": card["status"],
                    "to": "done",
                    "assignee": card["assignee"],
                    "pr_url": card["pr_url"],
                    "pr": key[1],
                }
                planned.append(entry)
                if dry_run:
                    continue
                if card["assignee"] and card["assignee"] != me and not force:
                    raise BoardError(
                        f"OMNI-{card['id']} is held by {card['assignee']}; pass --force to move "
                        "merged cards held by another agent"
                    )
                forced = bool(card["assignee"] and card["assignee"] != me)
                note = f"Merged PR #{key[1]}: {card['pr_url']}"
                updated = self._write_card(
                    cur, card["id"], card["version"],
                    "status = 'done', assignee = null, claimed_at = null",
                    (),
                    "and status = %s",
                    (card["status"],),
                )
                if updated is None:
                    raise self._conflict(card["id"])
                self._event(cur, card["id"], "moved", {
                    "from": card["status"],
                    "to": "done",
                    "note": note,
                    "forced": forced,
                    "pr_url": card["pr_url"],
                })
                entry["forced"] = forced
                entry["note"] = note
                moved.append(entry)
            return {
                "dry_run": dry_run,
                "matched": len(planned),
                "moved": planned if dry_run else moved,
            }

        return self._run(go)


# ---------------------------------------------------------------- command line (`omni board ...`)

_GITHUB_PR = re.compile(r"github\.com/([^/\s]+)/([^/\s?#]+)/pull/(\d+)", re.I)


def parse_pr_url(value: Optional[str]) -> Optional[tuple[str, int]]:
    """Return (owner/repo lowercased, number) for a GitHub pull request URL, else None."""
    match = _GITHUB_PR.search(value or "")
    if not match:
        return None
    return f"{match.group(1)}/{match.group(2)}".lower(), int(match.group(3))


def pr_ref(value, default_repo: Optional[str] = None) -> tuple[str, int]:
    """Normalize a PR URL, #number, or number into (owner/repo, number).

    Bare numbers refer to the configured board repository, so a link to another
    project's pull request can never mark a card done by accident.
    """
    if isinstance(value, tuple) and len(value) == 2:
        return str(value[0]).lower(), int(value[1])
    text = str(value).strip()
    parsed = parse_pr_url(text)
    if parsed:
        return parsed
    number = text[1:] if text.startswith("#") else text
    if number.isdigit() and default_repo:
        return default_repo.lower(), int(number)
    raise BoardError(f"not a pull request: {value}")


def merged_pr_keys_from_github(urls, *, runner=None) -> set[tuple[str, int]]:
    """Ask GitHub (through `gh pr view`) which linked pull requests are merged."""
    runner = runner or subprocess.run
    merged: set[tuple[str, int]] = set()
    for url in sorted(set(urls)):
        key = parse_pr_url(url)
        if key is None:
            continue
        try:
            result = runner(
                ["gh", "pr", "view", url, "--json", "number,url,state,mergedAt"],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except FileNotFoundError:
            raise BoardError(
                "GitHub CLI (gh) is not installed; pass --merged-pr URL for each merged PR"
            ) from None
        except subprocess.TimeoutExpired:
            raise BoardError(f"timed out checking GitHub pull request {url}") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            reason = detail[0] if detail else f"exit {result.returncode}"
            raise BoardError(f"could not check pull request {url}: {reason}")
        try:
            state = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise BoardError(f"could not parse gh output for {url}") from None
        if state.get("state") == "MERGED" or state.get("mergedAt") or state.get("merged_at"):
            merged.add(key)
    return merged


def add_arguments(p: argparse.ArgumentParser) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output (for agents)")
    sub = p.add_subparsers(dest="board_cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *a, **k: _add(*a, parents=[common], **k)
    sub.add_parser("migrate", help="create or update the board's tables and members' access (owner)")
    sub.add_parser("doctor", help="who you are on the board, its schema state, and what you can't do")
    gt = sub.add_parser("grant", help="let a database role use the board (owner)")
    gt.add_argument("role")
    rv = sub.add_parser("revoke", help="take a role's board access away; its history stays (owner)")
    rv.add_argument("role")
    ls = sub.add_parser("list", help="open cards (default), or --status ...")
    ls.add_argument("--status", nargs="+", choices=STATUSES)
    ls.add_argument("--scope", choices=SCOPES)
    ls.add_argument("--domain", default=None, help="filter by domain slug (e.g. platform, soul-tree)")
    ls.add_argument("--label", action="append", dest="labels", default=None,
                    help="filter by label (repeatable; card must have all given labels)")
    ls.add_argument("--mine", action="store_true", help="cards held by OMNI_AGENT")
    ls.add_argument("--all", action="store_true", help="include done and dropped")
    sh = sub.add_parser("show")
    sh.add_argument("card")
    ad = sub.add_parser("add")
    ad.add_argument("title")
    ad.add_argument("--body", "--description", dest="body", default="")
    ad.add_argument("--body-file", type=Path)
    ad.add_argument("--scope", choices=SCOPES, default="base")
    ad.add_argument("--domain", default=None, help="domain slug (default: platform)")
    ad.add_argument("--label", action="append", dest="labels", default=None,
                    help="label tag (repeatable)")
    ad.add_argument("--meta-json", dest="meta_json", default=None,
                    help="structured JSON object metadata")
    ad.add_argument("--priority", type=_cli_priority, default=3,
                    help="priority 1..5 or p1..p5 (1 = most urgent, default: 3)")
    ad.add_argument("--status", choices=("backlog", "ready"), default=None,
                    help="initial status (backlog or ready)")
    ad.add_argument("--ready", action="store_true", help="start in ready instead of backlog")
    cl = sub.add_parser("claim", help="take a card; you alone move it until you release it")
    cl.add_argument("card")
    cl.add_argument("--branch")
    cl.add_argument("--force", action="store_true", help="claim even if dependencies are unfinished (recorded)")
    rl = sub.add_parser("release")
    rl.add_argument("card")
    rl.add_argument("--note", default="")
    rl.add_argument("--force", action="store_true")
    mv = sub.add_parser("move")
    mv.add_argument("card")
    mv.add_argument("status", choices=STATUSES)
    mv.add_argument("--note", default="")
    mv.add_argument("--force", action="store_true")
    cm = sub.add_parser("comment")
    cm.add_argument("card")
    cm.add_argument("text")
    ln = sub.add_parser("link")
    ln.add_argument("card")
    ln.add_argument("--branch")
    ln.add_argument("--pr")
    ed = sub.add_parser("edit")
    ed.add_argument("card")
    ed.add_argument("--title")
    ed.add_argument("--body", "--description", dest="body")
    ed.add_argument("--priority", type=_cli_priority)
    ed.add_argument("--scope", choices=SCOPES)
    ed.add_argument("--domain", default=None, help="domain slug")
    ed.add_argument("--label", action="append", dest="labels", default=None,
                    help="replace labels with the given repeatable tags")
    ed.add_argument("--clear-labels", action="store_true", help="remove all labels from the card")
    ed.add_argument("--meta-json", dest="meta_json", default=None,
                    help="replace structured JSON object metadata")
    dp = sub.add_parser("depend", help="declare that a card depends on another card")
    dp.add_argument("card")
    dp.add_argument("--on", required=True, dest="depends_on", help="dependency card that must finish first")
    ud = sub.add_parser("undepend", help="remove a card dependency")
    ud.add_argument("card")
    ud.add_argument("--on", required=True, dest="depends_on", help="dependency card to remove")
    gr = sub.add_parser("graph", help="inspect the card dependency DAG")
    gr.add_argument("--status", nargs="+", choices=STATUSES)
    gr.add_argument("--scope", choices=SCOPES)
    gr.add_argument("--domain", default=None, help="filter graph cards by domain slug")
    gr.add_argument("--label", action="append", dest="labels", default=None,
                    help="filter graph cards by label (repeatable)")
    gr.add_argument("--all", action="store_true", help="include done and dropped")
    gr.add_argument("--format", choices=("text", "dot", "json"), default="text")
    nx = sub.add_parser("next", help="runnable ready cards ranked by graph unblock priority")
    nx.add_argument("--scope", choices=SCOPES)
    nx.add_argument("--domain", default=None, help="filter runnable cards by domain slug")
    nx.add_argument("--label", action="append", dest="labels", default=None,
                    help="filter runnable cards by label (repeatable)")
    st = sub.add_parser("status", aliases=["coord"], help="multi-tier coordination status (active, waiters, next)")
    st.add_argument("--scope", choices=SCOPES)
    sy = sub.add_parser("sync", aliases=["sync-merged", "reconcile"],
                        help="move cards whose linked PRs are merged to done")
    sy.add_argument("--dry-run", action="store_true", help="show what would move without writing")
    sy.add_argument("--force", action="store_true",
                    help="move cards claimed by another agent (recorded in history)")
    sy.add_argument("--merged-pr", action="append", dest="merged_prs", default=None, metavar="URL|NUMBER",
                    help="treat this PR as merged instead of checking GitHub (repeatable)")


def _line(c: dict) -> str:
    who = f"  @{c['assignee']}" if c.get("assignee") else ""
    where = f"  [{c['branch']}]" if c.get("branch") else ""
    labels = c.get("labels") or []
    tags = ("  " + " ".join(f"#{lbl}" for lbl in labels)) if labels else ""
    unblocks = f"  (unblocks {c['unblocks']})" if c.get("unblocks") else ""
    dom = f" {c['domain']:<10}" if c.get("domain") else ""
    return f"{key(c):<9} {c['status']:<12} p{c['priority']} {c['scope']:<8}{dom} {c['title']}{tags}{who}{where}{unblocks}"


def _print(result, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, default=str, indent=2))
    elif isinstance(result, list):
        print("\n".join(_line(c) for c in result) if result else "(no cards)")
    elif "events" in result:
        print(_line(result))
        if result.get("domain"):
            print(f"  domain:     {result['domain']}")
        if result.get("labels"):
            print("  labels:     " + ", ".join(result["labels"]))
        if result.get("metadata"):
            print("  metadata:   " + json.dumps(result["metadata"], ensure_ascii=False, sort_keys=True))
        if result.get("depends_on"):
            print("  depends on: " + ", ".join(f"OMNI-{i}" for i in result["depends_on"]))
        if result.get("blocks"):
            print("  blocks:     " + ", ".join(f"OMNI-{i}" for i in result["blocks"]))
        if result.get("body"):
            print("\n" + result["body"].rstrip() + "\n")
        for e in result["events"]:
            detail = {k: v for k, v in (e["data"] or {}).items() if v not in (None, "", False)}
            print(f"  {str(e['at'])[:16]}  {e['actor']}@{e['account']}  {e['kind']}"
                  + (f"  {json.dumps(detail, ensure_ascii=False)}" if detail else ""))
    elif "added" in result and "depends_on_id" in result:
        note = "" if result["added"] else " (already set)"
        print(f"OMNI-{result['card_id']} depends on OMNI-{result['depends_on_id']}{note}")
    elif "removed" in result and "depends_on_id" in result:
        note = "" if result["removed"] else " (was not set)"
        print(f"OMNI-{result['card_id']} no longer depends on OMNI-{result['depends_on_id']}{note}")
    elif "title" in result:
        print(_line(result))
    else:
        print(json.dumps(result, default=str))


def run(opts, board: Optional[Board] = None) -> int:
    board = board or Board()
    try:
        c = opts.board_cmd
        if c == "migrate":
            applied = board.migrate()
            if opts.json:
                print(json.dumps({"applied": applied}))
            else:
                print("applied: " + (", ".join(applied) or "nothing (up to date)"))
            return 0
        if c == "doctor":
            report = board.doctor()
            if opts.json:
                print(json.dumps(report, indent=2))
            else:
                owner = report["owner"] or "(no board schema yet)"
                print(f"role      {report['role']}{' (owner)' if report['is_owner'] else ''} on {report['database']}"
                      f"  os user {report['os_user']}")
                print(f"agent     {report['agent'] or '(OMNI_AGENT not set)'}")
                print(f"owner     {owner}")
                ident = report.get("identity")
                if ident:
                    print(f"board     {ident['repo']}  {ident['board_id']}")
                print(f"members   {', '.join(report['members']) or '(none)'}")
                print(f"schema    applied {', '.join(report['applied']) or '(none)'}"
                      + (f"; pending {', '.join(report['pending'])}" if report["pending"] else ""))
                print("ok" if report["ok"] else "\n".join(f"problem   {p}" for p in report["problems"]))
            return 0 if report["ok"] else 1
        if c in ("grant", "revoke"):
            result = board.grant(opts.role) if c == "grant" else board.revoke(opts.role)
            if opts.json:
                print(json.dumps(result, indent=2))
            elif c == "grant":
                print(f"granted {opts.role}: " + "; ".join(f"{t} {', '.join(p)}" for t, p in result["granted"].items()))
            else:
                print(f"revoked {opts.role}" if result["revoked"] else f"{opts.role} had no board access")
            return 0
        if c == "list":
            statuses = opts.status or (STATUSES if opts.all else OPEN)
            result = board.list(statuses, opts.scope, opts.mine, domain=opts.domain, labels=opts.labels)
        elif c == "show":
            result = board.show(opts.card)
        elif c == "add":
            if opts.ready and opts.status == "backlog":
                raise BoardError("cannot combine --ready with --status backlog")
            status = opts.status or ("ready" if opts.ready else "backlog")
            body = opts.body_file.read_text() if opts.body_file else opts.body
            meta = parse_meta_json(opts.meta_json) if opts.meta_json is not None else None
            result = board.add(
                opts.title,
                body,
                opts.scope,
                opts.priority,
                status,
                domain=opts.domain,
                labels=opts.labels,
                metadata=meta,
            )
        elif c == "claim":
            result = board.claim(opts.card, opts.branch, force=opts.force)
        elif c == "release":
            result = board.release(opts.card, opts.note, opts.force)
        elif c == "move":
            result = board.move(opts.card, opts.status, opts.note, opts.force)
        elif c == "comment":
            result = board.comment(opts.card, opts.text)
        elif c == "link":
            result = board.link(opts.card, opts.branch, opts.pr)
        elif c == "edit":
            if opts.clear_labels and opts.labels:
                raise BoardError("cannot combine --clear-labels with --label")
            labels = [] if opts.clear_labels else opts.labels
            meta = parse_meta_json(opts.meta_json) if opts.meta_json is not None else None
            result = board.edit(
                opts.card,
                opts.title,
                opts.body,
                opts.priority,
                opts.scope,
                domain=opts.domain,
                labels=labels,
                metadata=meta,
            )
        elif c == "depend":
            result = board.depend(opts.card, opts.depends_on)
        elif c == "undepend":
            result = board.undepend(opts.card, opts.depends_on)
        elif c == "graph":
            statuses = opts.status or (STATUSES if opts.all else OPEN)
            g = board.graph(statuses, opts.scope, domain=opts.domain, labels=opts.labels)
            edges = [(e["card_id"], e["depends_on_id"]) for e in g["edges"]]
            if opts.json or opts.format == "json":
                print(json.dumps(g, default=str, indent=2))
            elif opts.format == "dot":
                print(board_graph.render_dot(g["cards"], edges))
            else:
                print(board_graph.render_text(g["cards"], edges))
            return 0
        elif c == "next":
            result = board.next_cards(opts.scope, domain=opts.domain, labels=opts.labels)
        elif c in ("status", "coord"):
            report = board.status(scope=opts.scope)
            if opts.json:
                print(json.dumps(report, default=str, indent=2))
            else:
                print(_render_status_text(report))
            return 0
        elif c in ("sync", "sync-merged", "reconcile"):
            if opts.merged_prs:
                repo = load_pointer()["repo"]
                merged = {pr_ref(value, repo) for value in opts.merged_prs}
            else:
                urls = sorted({
                    card["pr_url"] for card in board.list(OPEN)
                    if card.get("pr_url") and parse_pr_url(card["pr_url"])
                })
                merged = merged_pr_keys_from_github(urls)
            report = board.reconcile_merged(merged, dry_run=opts.dry_run, force=opts.force)
            if opts.json:
                print(json.dumps(report, default=str, indent=2))
            else:
                verb = "would move" if opts.dry_run else "moved"
                for item in report["moved"]:
                    forced = " (forced)" if item.get("forced") else ""
                    print(f"{verb} OMNI-{item['id']} {item['from']} -> done (PR #{item['pr']}){forced}")
                if not report["moved"]:
                    print("no open cards linked to merged pull requests")
                elif opts.dry_run:
                    print(f"{report['matched']} card(s) would move to done")
                else:
                    print(f"{report['matched']} card(s) moved to done")
            return 0
        else:
            raise BoardError(f"unknown board command {c}")
    except BoardError as exc:
        print(f"omni board: {exc}", file=sys.stderr)
        return 2
    _print(result, opts.json)
    return 0

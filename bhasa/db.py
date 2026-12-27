"""Bhasa's database: the ``bhasa`` schema in ``BHASA_DATABASE_URL``, or else the Omni database."""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Mapping, Optional, Set

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
CONNECT_TIMEOUT_S = 10


class BhasaDBError(RuntimeError):
    """Configuration, connection or schema-version problem. Never carries a DSN."""


def dsn(env: Optional[Mapping[str, str]] = None) -> str:
    env = os.environ if env is None else env
    for key in ("BHASA_DATABASE_URL", "OMNI_DATABASE_URL"):
        if env.get(key):
            return env[key]
    raise BhasaDBError("no database: set BHASA_DATABASE_URL, or OMNI_DATABASE_URL "
                       "(core/bin/omni-svc loads it from ~/.config/omni)")


def connect(dsn_url: str):
    import psycopg2

    try:
        return psycopg2.connect(dsn_url, connect_timeout=CONNECT_TIMEOUT_S)
    except psycopg2.Error as exc:
        raise BhasaDBError("cannot connect to Bhasa's database: " + _safe_reason(exc, dsn_url)) from None


def _safe_reason(exc, dsn_url: str) -> str:
    """libpq quotes the offending part of a malformed URL, which can be the password: never echo it."""
    import psycopg2
    from psycopg2.extensions import parse_dsn

    first = (str(exc).strip().splitlines() or ["unknown error"])[0]
    lowered = first.lower()
    if isinstance(exc, psycopg2.ProgrammingError) or any(
            s in lowered for s in ("dsn", "connection info", "percent-encoded", "uri", "missing \"=\"")):
        return "the database URL (BHASA_DATABASE_URL or OMNI_DATABASE_URL) is malformed"
    try:
        password = parse_dsn(dsn_url).get("password")
    except psycopg2.Error:
        return "connection failed"
    return first.replace(password, "***") if password else first


def migration_files() -> List[Path]:
    return sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def applied(conn) -> Set[str]:
    with conn.cursor() as cur:
        cur.execute("select to_regclass('bhasa.schema_migrations')")
        if cur.fetchone()[0] is None:
            conn.rollback()
            return set()
        cur.execute("select version from bhasa.schema_migrations")
        rows = {r[0] for r in cur.fetchall()}
    conn.rollback()
    return rows


def pending(conn) -> List[Path]:
    done = applied(conn)
    return [p for p in migration_files() if p.stem not in done]


def migrate(conn, *, dry_run: bool = False) -> List[str]:
    """Apply pending migrations, each in its own transaction. Returns the versions applied."""
    todo = pending(conn)
    if dry_run:
        return [p.stem for p in todo]
    for path in todo:
        with conn:
            with conn.cursor() as cur:
                cur.execute(path.read_text(encoding="utf-8"))
                cur.execute("insert into bhasa.schema_migrations (version) values (%s) "
                            "on conflict do nothing", (path.stem,))
    return [p.stem for p in todo]


def require_current(conn) -> None:
    todo = pending(conn)
    if todo:
        raise BhasaDBError("Bhasa's schema is behind (" + ", ".join(p.stem for p in todo)
                           + " pending); run `bhasa migrate`")

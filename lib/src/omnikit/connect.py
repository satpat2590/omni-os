"""Postgres connection error redaction shared by Omni's core and domains."""
from __future__ import annotations


def safe_connect_reason(exc: BaseException, dsn_url: str, env_var: str = "OMNI_DATABASE_URL") -> str:
    """Format a psycopg2 connect error without ever echoing a DSN password.

    libpq quotes the offending fragment of a malformed URL or key/value DSN, which can be the
    password: return a fixed message naming ``env_var`` instead. For other connect errors,
    mask any password parsed from ``dsn_url``.
    """
    import psycopg2
    from psycopg2.extensions import parse_dsn

    first = (str(exc).strip().splitlines() or ["unknown error"])[0]
    lowered = first.lower()
    if isinstance(exc, psycopg2.ProgrammingError) or any(
        s in lowered
        for s in ("dsn", "connection info", "connection option", "percent-encoded", "uri", 'missing "="')
    ):
        return f"the database URL ({env_var}) is malformed"
    try:
        password = parse_dsn(dsn_url).get("password")
    except (psycopg2.Error, TypeError):
        return "connection failed"
    return first.replace(password, "***") if password else first

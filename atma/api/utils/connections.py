"""Owner-approved connections for one private Atma installation."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import secrets
import uuid

from fastapi.encoders import jsonable_encoder
from psycopg2.extras import Json

from .db import db

# confirm: attest for the owner, settling a completion Dokim left waiting for them (needs_owner).
# Grant it only to a client the owner alone uses, such as their own app.
# log_external: record off-Atma actions performed on external services (calendar, email, notes,
# reminders, etc.) so the owner can review capability gaps for Atma.
PERMISSIONS = {"read", "manage", "check_in", "confirm", "log_external"}
# What a calendar feed's link holds, and all it holds: without read, it opens no other API and no MCP.
# It can't be granted with anything else, because the link sits on a calendar provider's servers.
CALENDAR_FEED = "calendar_feed"


def owner_id() -> int:
    return int(os.environ.get("ATMA_OWNER_ID", "1"))


OWNER = owner_id()


_UNSET = object()
_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhd])\s*$", re.IGNORECASE)
_DURATION_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def parse_duration(spec: str) -> timedelta:
    """Parse a positive duration such as '30d', '24h', '12h', '30m', or '60s'."""
    match = _DURATION_RE.match(spec or "")
    if not match:
        raise ValueError("Duration must look like 30d, 24h, 15m, or 60s")
    amount = int(match.group(1))
    if amount <= 0:
        raise ValueError("Duration must be greater than zero")
    unit = _DURATION_UNITS[match.group(2).lower()]
    return timedelta(**{unit: amount})


def _normalize_expires_at(expires_at):
    if expires_at is None:
        return None
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    if not isinstance(expires_at, datetime):
        raise ValueError("expires_at must be a datetime or ISO-8601 timestamp")
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def issue(name, permissions, *, expires_at=None, cursor=None):
    _validate(name, permissions)
    return _insert(name, {"read", *permissions}, expires_at, cursor)


def issue_calendar_feed(name, *, cursor=None):
    """A key that reads the calendar feed and nothing else. Returns (connection_id, key)."""
    _validate(name, ())
    return _insert(name, {CALENDAR_FEED}, None, cursor)


def _insert(name, permissions, expires_at, cursor):
    expires = _normalize_expires_at(expires_at)
    token = secrets.token_urlsafe(32)
    connection_id = str(uuid.uuid4())
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""INSERT INTO atma_connections(id,name,permissions,token_digest,expires_at)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (connection_id, name.strip(), sorted(permissions), digest(token), expires))
    return connection_id, token


# Pairing codes: 10 characters from an alphabet without look-alikes (no I, L, O, U, 0, 1), shown as
# XXXXX-XXXXX. 30^10 is about 6e14, and a code lives minutes and is refused after one use.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
INVITE_MINUTES = 15
INVALID_CODE = "That pairing code is wrong, expired or already used. Ask the owner for a new one."


def _validate(name, permissions):
    if not name.strip() or len(name) > 100 or not set(permissions) <= PERMISSIONS:
        raise ValueError("Enter a connection name and supported permissions")


def normalize_code(code):
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _invite_digest(code, passkey_only):
    # Keep older bridge versions from redeeming a passkey invite as a bearer during a rollback.
    return digest(f"passkey:{code}" if passkey_only else code)


def invite(name, permissions, *, minutes=INVITE_MINUTES, passkey_only=False, cursor=None):
    """A one-time pairing code for a new client. Returns (invite_id, code, expires_at).

    The client redeems the code (``redeem``, ``POST /api/pair``) for its own credential, so the owner
    never copies a credential file between machines. Only the code's digest is stored.
    A ``passkey_only`` invite can be redeemed only by enrolling a WebAuthn key in the web app."""
    _validate(name, permissions)
    if not 1 <= minutes <= 24 * 60:
        raise ValueError("A pairing code lives between 1 minute and 24 hours")
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
    code = f"{raw[:5]}-{raw[5:]}"
    invite_id = str(uuid.uuid4())
    expires = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""INSERT INTO atma_connection_invites(id,name,permissions,code_digest,expires_at,passkey_only)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (invite_id, name.strip(), sorted({"read", *permissions}),
                     _invite_digest(normalize_code(raw), passkey_only), expires, passkey_only))
    return invite_id, code, expires


def lookup_invite(code, *, cursor=None):
    """Return a live pairing invite without redeeming it. Failures match ``redeem``."""
    normalized = normalize_code(code)
    if len(normalized) != 10:
        raise PermissionError(INVALID_CODE)
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT id,name,permissions FROM atma_connection_invites
                       WHERE code_digest=%s AND passkey_only=false
                         AND redeemed_at IS NULL AND expires_at > now()""",
                    (digest(normalized),))
        pending = cur.fetchone()
        if not pending:
            raise PermissionError(INVALID_CODE)
    return pending


def consume_invite(invite_id, connection_id, *, cursor=None):
    """Mark a live invite redeemed and attach the connection it authorized."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""UPDATE atma_connection_invites
                       SET redeemed_at=now(), connection_id=%s
                       WHERE id=%s AND redeemed_at IS NULL AND expires_at > now()
                       RETURNING id""",
                    (connection_id, invite_id))
        if not cur.fetchone():
            raise PermissionError(INVALID_CODE)


def redeem(code, *, passkey_only=False, cursor=None):
    """Exchange a live pairing code for a new connection, once. Returns its id, name, permissions and
    credential. Every failure raises the same PermissionError, so a guesser learns nothing."""
    normalized = normalize_code(code)
    if len(normalized) != 10:
        raise PermissionError(INVALID_CODE)
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT id,name,permissions FROM atma_connection_invites
                       WHERE code_digest=%s AND passkey_only=%s
                         AND redeemed_at IS NULL AND expires_at > now() FOR UPDATE""",
                    (_invite_digest(normalized, passkey_only), passkey_only))
        pending = cur.fetchone()
        if not pending:
            raise PermissionError(INVALID_CODE)
        connection_id, token = issue(pending["name"], pending["permissions"], cursor=cur)
        cur.execute("UPDATE atma_connection_invites SET redeemed_at=now(), connection_id=%s WHERE id=%s",
                    (connection_id, pending["id"]))
    return dict(connection_id=connection_id, name=pending["name"], permissions=sorted(pending["permissions"]),
                credential=token)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class BrowserSession(str):
    """A cookie credential checked separately from REST and MCP bearer tokens."""


def authorize(cur, token, permission, *, lock=False):
    if not token or len(token) > 512:
        raise PermissionError("Connection credential required")
    credential = "token_digest=%s"
    if isinstance(token, BrowserSession):
        credential = """id = (SELECT connection_id FROM atma_browser_sessions
                              WHERE token_digest=%s AND expires_at > now())"""
    cur.execute(f"""SELECT id,name,permissions FROM atma_connections
                    WHERE {credential} AND revoked_at IS NULL
                      AND (expires_at IS NULL OR expires_at > now())"""
                + (" FOR UPDATE" if lock else ""), (digest(token),))
    connection = cur.fetchone()
    if not connection or permission not in connection["permissions"]:
        raise PermissionError("Connection is unavailable or lacks this permission")
    cur.execute("UPDATE atma_connections SET last_used_at=now() WHERE id=%s", (connection["id"],))
    return connection


def rotate_connection(connection_id_or_name, *, expires_at=_UNSET, cursor=None):
    """Atomically replace a connection's bearer token (invalidating the previous one immediately).

    Accepts either a connection UUID or a unique active connection name. Refuses revoked
    connections. Returns connection metadata alongside the new plaintext ``token`` once.
    """
    target = (str(connection_id_or_name) if connection_id_or_name is not None else "").strip()
    if not target:
        raise ValueError("Specify a connection ID or name")
    try:
        parsed_uuid = str(uuid.UUID(target))
    except ValueError:
        parsed_uuid = None

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        if parsed_uuid is not None:
            cur.execute("""SELECT id,name,permissions,created_at,revoked_at,last_used_at,expires_at
                           FROM atma_connections WHERE id=%s FOR UPDATE""", (parsed_uuid,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"No connection found with ID {target}")
            if row["revoked_at"] is not None:
                raise ValueError("Cannot rotate a revoked connection")
        else:
            cur.execute("""SELECT id,name,permissions,created_at,revoked_at,last_used_at,expires_at
                           FROM atma_connections WHERE name=%s ORDER BY created_at DESC FOR UPDATE""", (target,))
            rows = cur.fetchall()
            if not rows:
                raise ValueError(f"No connection found named {target!r}")
            active = [r for r in rows if r["revoked_at"] is None]
            if not active:
                raise ValueError("Cannot rotate a revoked connection")
            if len(active) > 1:
                raise ValueError("Multiple active connections share that name; specify the connection ID")
            row = active[0]

        cur.execute("SELECT 1 FROM public.atma_passkeys WHERE connection_id=%s", (row["id"],))
        if cur.fetchone():
            raise ValueError("Revoke the passkey connection and enroll a new key to replace it")

        next_expires = row["expires_at"] if expires_at is _UNSET else _normalize_expires_at(expires_at)
        token = secrets.token_urlsafe(32)
        cur.execute("""UPDATE atma_connections
                       SET token_digest=%s, expires_at=%s
                       WHERE id=%s
                       RETURNING id,name,permissions,created_at,revoked_at,last_used_at,expires_at""",
                    (digest(token), next_expires, row["id"]))
        updated = cur.fetchone()

    return {
        "id": str(updated["id"]),
        "name": updated["name"],
        "permissions": sorted(updated["permissions"]),
        "created_at": _iso(updated["created_at"]),
        "last_used_at": _iso(updated["last_used_at"]),
        "expires_at": _iso(updated["expires_at"]),
        "token": token,
    }


def list_connections(*, cursor=None):
    """List connections with lifecycle metadata (never exposing token digests)."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT id,name,permissions,created_at,revoked_at,last_used_at,expires_at,
                              (expires_at IS NOT NULL AND expires_at <= now()) AS is_expired
                       FROM atma_connections ORDER BY created_at""")
        rows = cur.fetchall()
    result = []
    for row in rows:
        if row["revoked_at"] is not None:
            status = "revoked"
        elif row["is_expired"]:
            status = "expired"
        else:
            status = "active"
        result.append({
            "id": str(row["id"]),
            "name": row["name"],
            "permissions": sorted(row["permissions"]),
            "status": status,
            "created_at": _iso(row["created_at"]),
            "revoked_at": _iso(row["revoked_at"]),
            "last_used_at": _iso(row["last_used_at"]),
            "expires_at": _iso(row["expires_at"]),
        })
    return result


def list_connections_summary(*, cursor=None):
    """Safe connection summary for UI display (never exposing token digests)."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT c.id,c.name,c.permissions,c.created_at,c.revoked_at,c.last_used_at,c.expires_at,
                              (c.expires_at IS NOT NULL AND c.expires_at <= now()) AS is_expired,
                              EXISTS(SELECT 1 FROM public.atma_passkeys k WHERE k.connection_id=c.id) AS passkey
                       FROM atma_connections c
                       ORDER BY (c.revoked_at IS NULL AND (c.expires_at IS NULL OR c.expires_at > now())) DESC,
                                COALESCE(c.last_used_at, c.created_at) DESC,
                                c.created_at DESC""")
        rows = cur.fetchall()
    return [
        {
            "id": str(row["id"]),
            "name": row["name"],
            "permissions": sorted(row["permissions"]),
            "created_at": _iso(row["created_at"]),
            "last_used_at": _iso(row["last_used_at"]),
            "expires_at": _iso(row["expires_at"]),
            "revoked_at": _iso(row["revoked_at"]),
            "active": bool(row["revoked_at"] is None and not row["is_expired"]),
            "passkey": bool(row["passkey"]),
        }
        for row in rows
    ]


def revoke_connection(connection_id, *, cursor=None):
    """Revoke one connection by UUID. Raises ValueError on bad UUID, LookupError if unknown."""
    raw = (str(connection_id) if connection_id is not None else "").strip()
    try:
        parsed_uuid = str(uuid.UUID(raw))
    except ValueError as exc:
        raise ValueError("Invalid connection ID") from exc
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("SELECT id,name,revoked_at FROM atma_connections WHERE id=%s FOR UPDATE", (parsed_uuid,))
        row = cur.fetchone()
        if not row:
            raise LookupError("Unknown connection")
        if row["revoked_at"] is None:
            cur.execute("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (parsed_uuid,))
    return {"revoked": True, "connection_id": parsed_uuid}


def list_invites(*, include_expired=True, cursor=None):
    """List pairing invites (pending, redeemed, expired) without exposing code digests."""
    where = "" if include_expired else " WHERE redeemed_at IS NOT NULL OR expires_at > now()"
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT id,name,permissions,created_at,expires_at,redeemed_at,connection_id,passkey_only,
                              (redeemed_at IS NULL AND expires_at <= now()) AS is_expired
                       FROM atma_connection_invites""" + where + " ORDER BY created_at")
        rows = cur.fetchall()
    result = []
    for row in rows:
        if row["redeemed_at"] is not None:
            status = "redeemed"
        elif row["is_expired"]:
            status = "expired"
        else:
            status = "pending"
        result.append({
            "id": str(row["id"]),
            "name": row["name"],
            "permissions": sorted(row["permissions"]),
            "status": status,
            "created_at": _iso(row["created_at"]),
            "expires_at": _iso(row["expires_at"]),
            "redeemed_at": _iso(row["redeemed_at"]),
            "connection_id": str(row["connection_id"]) if row["connection_id"] else None,
            "passkey_only": bool(row["passkey_only"]),
        })
    return result


def read_identity(token):
    with db.cursor() as cur:
        return authorize(cur, token, "read")


def check_calendar_feed(key):
    with db.cursor() as cur:
        authorize(cur, key, CALENDAR_FEED)


def command(token, permission, request_id, operation, arguments, apply):
    """Run ``apply(cursor, identity)`` once per (connection, request ID) and keep its receipt."""
    if not request_id.strip() or len(request_id) > 180:
        raise ValueError("Supply a stable request ID of 1–180 characters")
    fingerprint = digest(json.dumps([operation,arguments], sort_keys=True, separators=(",",":")))
    with db.cursor() as cur:
        identity = authorize(cur, token, permission, lock=True)
        key = (identity["id"], request_id)
        cur.execute("SELECT fingerprint,result FROM atma_request_receipts WHERE connection_id=%s AND request_id=%s", key)
        previous = cur.fetchone()
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise ValueError("Request ID already used for a different command")
            return previous["result"]
        result = jsonable_encoder(apply(cur, identity))
        cur.execute("INSERT INTO atma_request_receipts VALUES (%s,%s,%s,%s)",
                    (*key, fingerprint, Json(result)))
        return result

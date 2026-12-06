"""Owner-approved connections for one private Atma installation."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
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


def owner_id() -> int:
    return int(os.environ.get("ATMA_OWNER_ID", "1"))


OWNER = owner_id()


def issue(name, permissions, *, cursor=None):
    _validate(name, permissions)
    token = secrets.token_urlsafe(32)
    connection_id = str(uuid.uuid4())
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""INSERT INTO atma_connections(id,name,permissions,token_digest)
                       VALUES (%s,%s,%s,%s)""",
                    (connection_id, name.strip(), sorted({"read", *permissions}), digest(token)))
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


def invite(name, permissions, *, minutes=INVITE_MINUTES, cursor=None):
    """A one-time pairing code for a new client. Returns (invite_id, code, expires_at).

    The client redeems the code (``redeem``, ``POST /api/pair``) for its own credential, so the owner
    never copies a credential file between machines. Only the code's digest is stored."""
    _validate(name, permissions)
    if not 1 <= minutes <= 24 * 60:
        raise ValueError("A pairing code lives between 1 minute and 24 hours")
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
    code = f"{raw[:5]}-{raw[5:]}"
    invite_id = str(uuid.uuid4())
    expires = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""INSERT INTO atma_connection_invites(id,name,permissions,code_digest,expires_at)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (invite_id, name.strip(), sorted({"read", *permissions}), digest(normalize_code(raw)), expires))
    return invite_id, code, expires


def redeem(code, *, cursor=None):
    """Exchange a live pairing code for a new connection, once. Returns its id, name, permissions and
    credential. Every failure raises the same PermissionError, so a guesser learns nothing."""
    normalized = normalize_code(code)
    if len(normalized) != 10:
        raise PermissionError(INVALID_CODE)
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT id,name,permissions FROM atma_connection_invites
                       WHERE code_digest=%s AND redeemed_at IS NULL AND expires_at > now() FOR UPDATE""",
                    (digest(normalized),))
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


def authorize(cur, token, permission, *, lock=False):
    if not token or len(token) > 512:
        raise PermissionError("Connection credential required")
    cur.execute("SELECT id,name,permissions FROM atma_connections WHERE token_digest=%s AND revoked_at IS NULL"
                + (" FOR UPDATE" if lock else ""), (digest(token),))
    connection = cur.fetchone()
    if not connection or permission not in connection["permissions"]:
        raise PermissionError("Connection is unavailable or lacks this permission")
    return connection


def read_identity(token):
    with db.cursor() as cur:
        return authorize(cur, token, "read")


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

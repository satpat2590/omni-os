"""Owner-approved connections for one private Atma installation."""
from contextlib import nullcontext
import hashlib
import json
import os
import secrets
import uuid

from fastapi.encoders import jsonable_encoder
from psycopg2.extras import Json

from .db import db

PERMISSIONS = {"read", "manage", "check_in"}


def owner_id() -> int:
    return int(os.environ.get("ATMA_OWNER_ID", "1"))


OWNER = owner_id()


def issue(name, permissions, *, cursor=None):
    if not name.strip() or len(name) > 100 or not set(permissions) <= PERMISSIONS:
        raise ValueError("Enter a connection name and supported permissions")
    token = secrets.token_urlsafe(32)
    connection_id = str(uuid.uuid4())
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""INSERT INTO atma_connections(id,name,permissions,token_digest)
                       VALUES (%s,%s,%s,%s)""",
                    (connection_id, name.strip(), sorted({"read", *permissions}), digest(token)))
    return connection_id, token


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

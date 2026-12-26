"""Password-based web sign-in and account management for the remote Atma UI.

Accounts live in ``public.atma_web_users`` (owner or read-only viewer). Successful sign-in
issues a normal time-bounded connection credential in ``public.atma_connections`` named
``web:<username>:<device>``, so bearer auth, permission checks, ``last_used_at``, ``expires_at``,
revocation, and request receipts all work identically to paired/granted connections.
"""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
import threading

from . import connections
from .connections import list_connections_summary
from .db import db

ROLES = ("owner", "viewer")
OWNER_DEFAULT_PERMISSIONS = ("check_in", "confirm", "manage", "read")
VIEWER_DEFAULT_PERMISSIONS = ("read",)

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16
SCRYPT_MAXMEM = 64 * 1024 * 1024

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024
MAX_CONNECTION_NAME_LENGTH = 64

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._@+-]{1,119}$")
_DEVICE_UNSAFE_RE = re.compile(r"[^a-z0-9._-]+")
_DUMMY_LOCK = threading.Lock()
_DUMMY_HASH: str | None = None


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _get_dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        with _DUMMY_LOCK:
            if _DUMMY_HASH is None:
                _DUMMY_HASH = hash_password("atma-timing-pad-not-a-user-password")
    return _DUMMY_HASH


def hash_password(password: str) -> str:
    """Hash a password using stdlib scrypt formatted as ``scrypt$N$r$p$<salt_hex>$<dk_hex>``."""
    if not isinstance(password, str):
        raise ValueError("Password must be a string")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters")
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=SCRYPT_MAXMEM,
        dklen=SCRYPT_DKLEN,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Verify a plaintext password against a ``scrypt$N$r$p$<salt_hex>$<dk_hex>`` digest."""
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
    except ValueError:
        return False
    if (
        n <= 1
        or (n & (n - 1)) != 0
        or n > 2**18
        or not (1 <= r <= 32)
        or not (1 <= p <= 16)
        or not (16 <= len(expected) <= 128)
        or len(salt) < 8
    ):
        return False
    try:
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(dk, expected)


def normalize_username(username: str) -> str:
    """Trim, lowercase, and validate a web sign-in username (2-120 chars)."""
    if not isinstance(username, str):
        raise ValueError("Username must be a string")
    cleaned = username.strip().lower()
    if not _USERNAME_RE.match(cleaned):
        raise ValueError(
            "Username must be 2-120 characters starting with a letter or digit "
            "(allowed: letters, digits, ., _, -, +, @)"
        )
    return cleaned


def sanitize_device_label(device_label: str | None) -> str:
    """Sanitize a free-form device label into a safe short token."""
    raw = (device_label or "").strip().lower()
    cleaned = _DEVICE_UNSAFE_RE.sub("-", raw).strip("._-")
    return cleaned or "web"


def _web_connection_prefix(username: str) -> str:
    """Deterministic prefix ``web:<username>:`` bounded so device label always fits in 64 chars."""
    if len(username) <= 55:
        return f"web:{username}:"
    digest = hashlib.sha256(username.encode("utf-8")).hexdigest()[:8]
    return f"web:{username[:46]}-{digest}:"


def build_web_connection_name(username: str, device_label: str | None = "web") -> str:
    """Construct a sanitized connection name ``web:<username>:<device>`` <= 64 characters."""
    prefix = _web_connection_prefix(username)
    device = sanitize_device_label(device_label)
    max_device = MAX_CONNECTION_NAME_LENGTH - len(prefix)
    return prefix + device[:max_device]


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _user_summary(row) -> dict:
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "permissions": sorted(row["permissions"]),
        "is_active": bool(row["is_active"]),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "last_login_at": _iso(row["last_login_at"]),
    }


def upsert_web_user(
    username: str,
    password: str,
    role: str = "owner",
    display_name: str = "",
    permissions=None,
    *,
    cursor=None,
) -> dict:
    """Create or update a web sign-in account. Returns user summary (never password_hash)."""
    cleaned_username = normalize_username(username)
    if role not in ROLES:
        raise ValueError("Role must be 'owner' or 'viewer'")
    cleaned_display = (display_name or "").strip()
    if len(cleaned_display) > 120:
        raise ValueError("Display name must be at most 120 characters")
    if permissions is None:
        resolved_perms = sorted(
            OWNER_DEFAULT_PERMISSIONS if role == "owner" else VIEWER_DEFAULT_PERMISSIONS
        )
    else:
        perm_set = set(permissions)
        if not perm_set <= connections.PERMISSIONS:
            raise ValueError("Unsupported permission specified")
        resolved_perms = sorted({"read", *perm_set})

    password_digest = hash_password(password)

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            "SELECT id, role, is_active FROM atma_web_users WHERE username=%s FOR UPDATE",
            (cleaned_username,),
        )
        existing = cur.fetchone()
        if existing and existing["is_active"] and existing["role"] == "owner" and role != "owner":
            cur.execute(
                "SELECT count(*) AS n FROM atma_web_users "
                "WHERE is_active = true AND role = 'owner' AND username <> %s",
                (cleaned_username,),
            )
            if cur.fetchone()["n"] == 0:
                raise ValueError("Cannot demote the last active owner")

        cur.execute(
            """INSERT INTO atma_web_users (username, display_name, password_hash, role, permissions, is_active)
               VALUES (%s, %s, %s, %s, %s, true)
               ON CONFLICT (username) DO UPDATE
               SET display_name = EXCLUDED.display_name,
                   password_hash = EXCLUDED.password_hash,
                   role = EXCLUDED.role,
                   permissions = EXCLUDED.permissions,
                   is_active = true,
                   updated_at = now()
               RETURNING id, username, display_name, role, permissions, is_active,
                         created_at, updated_at, last_login_at""",
            (cleaned_username, cleaned_display, password_digest, role, resolved_perms),
        )
        row = cur.fetchone()
    return _user_summary(row)


def verify_owner_login(username: str, password: str, *, cursor=None) -> dict | None:
    """Check an owner web account without issuing a session connection.

    Used by the OAuth consent page. Viewers and inactive accounts fail the same way
    as a wrong password, after the same dummy hash work as ``authenticate_web_user``.
    """
    cleaned_username = username.strip().lower() if isinstance(username, str) else ""
    candidate_password = password if isinstance(password, str) else ""

    if not cleaned_username or not candidate_password or len(candidate_password) > MAX_PASSWORD_LENGTH:
        verify_password(candidate_password[:MAX_PASSWORD_LENGTH], _get_dummy_hash())
        return None

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            """SELECT id, username, display_name, password_hash, role, permissions, is_active
               FROM atma_web_users WHERE username = %s""",
            (cleaned_username,),
        )
        row = cur.fetchone()
        if not row:
            verify_password(candidate_password, _get_dummy_hash())
            return None

        verified = verify_password(candidate_password, row["password_hash"])
        if not verified or not row["is_active"] or row["role"] != "owner":
            return None

    return {
        "id": int(row["id"]),
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "permissions": sorted({"read", *row["permissions"]}),
    }


def authenticate_web_user(
    username: str,
    password: str,
    *,
    device_label: str = "web",
    ttl_days: int = 30,
    cursor=None,
) -> dict | None:
    """Authenticate a web user and issue a scoped connection in ``atma_connections``.

    Performs constant-time scrypt verification even when the user does not exist so
    timing does not distinguish valid usernames from unknown ones.
    """
    if not isinstance(ttl_days, int) or not (1 <= ttl_days <= 365):
        raise ValueError("ttl_days must be between 1 and 365")

    cleaned_username = username.strip().lower() if isinstance(username, str) else ""
    candidate_password = password if isinstance(password, str) else ""

    if not cleaned_username or not candidate_password or len(candidate_password) > MAX_PASSWORD_LENGTH:
        verify_password(candidate_password[:MAX_PASSWORD_LENGTH], _get_dummy_hash())
        return None

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            """SELECT id, username, display_name, password_hash, role, permissions, is_active
               FROM atma_web_users WHERE username = %s""",
            (cleaned_username,),
        )
        row = cur.fetchone()
        if not row:
            verify_password(candidate_password, _get_dummy_hash())
            return None

        verified = verify_password(candidate_password, row["password_hash"])
        if not verified or not row["is_active"]:
            return None

        cur.execute(
            "UPDATE atma_web_users SET last_login_at = now(), updated_at = now() WHERE id = %s",
            (row["id"],),
        )
        expires_at = datetime.now(timezone.utc) + timedelta(days=ttl_days)
        conn_name = build_web_connection_name(row["username"], device_label)
        conn_perms = sorted({"read", *row["permissions"]})
        connection_id, credential = connections.issue(
            conn_name, conn_perms, expires_at=expires_at, cursor=cur
        )

    return {
        "connection_id": connection_id,
        "name": conn_name,
        "permissions": conn_perms,
        "credential": credential,
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "expires_at": expires_at.isoformat(),
    }


def list_web_users(*, cursor=None) -> list[dict]:
    """List web sign-in users without ever returning password hashes."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            """SELECT id, username, display_name, role, permissions, is_active,
                      created_at, updated_at, last_login_at
               FROM atma_web_users
               ORDER BY created_at, id"""
        )
        rows = cur.fetchall()
    return [_user_summary(row) for row in rows]


def disable_web_user(username: str, *, protect_last_owner: bool = False, cursor=None) -> bool:
    """Disable a web user and revoke all of their active ``web:<username>:%`` connections."""
    cleaned = username.strip().lower() if isinstance(username, str) else ""
    if not cleaned:
        return False

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            "SELECT id, username, role, is_active FROM atma_web_users WHERE username = %s FOR UPDATE",
            (cleaned,),
        )
        row = cur.fetchone()
        if not row:
            return False

        if protect_last_owner and row["is_active"] and row["role"] == "owner":
            cur.execute(
                "SELECT count(*) AS n FROM atma_web_users "
                "WHERE is_active = true AND role = 'owner' AND username <> %s",
                (row["username"],),
            )
            if cur.fetchone()["n"] == 0:
                raise ValueError("Cannot disable the last active owner")

        cur.execute(
            "UPDATE atma_web_users SET is_active = false, updated_at = now() WHERE id = %s",
            (row["id"],),
        )
        like_pattern = _escape_like(_web_connection_prefix(row["username"])) + "%"
        cur.execute(
            "UPDATE atma_connections SET revoked_at = now() "
            "WHERE name LIKE %s ESCAPE '\\' AND revoked_at IS NULL",
            (like_pattern,),
        )
    return True


def has_active_web_users(*, cursor=None) -> bool:
    """Return True when at least one active web sign-in account exists."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("SELECT EXISTS(SELECT 1 FROM atma_web_users WHERE is_active = true) AS has_any")
        return bool(cur.fetchone()["has_any"])


__all__ = [
    "OWNER_DEFAULT_PERMISSIONS",
    "ROLES",
    "VIEWER_DEFAULT_PERMISSIONS",
    "authenticate_web_user",
    "build_web_connection_name",
    "disable_web_user",
    "has_active_web_users",
    "hash_password",
    "list_connections_summary",
    "list_web_users",
    "normalize_username",
    "sanitize_device_label",
    "upsert_web_user",
    "verify_owner_login",
    "verify_password",
]

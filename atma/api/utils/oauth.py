"""OAuth 2.1 authorization server for the Atma MCP bridge.

Dynamic clients (RFC 7591), authorization codes with PKCE S256, and access tokens
that are ordinary ``atma_connections`` rows. Consent requires an owner pairing
code, owner web password, or an existing manage connection.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import html
import re
import secrets
import uuid
from urllib.parse import urlencode, urlsplit, urlunsplit

from . import connections, web_auth
from .db import db

OAUTH_SCOPES = ("read", "check_in", "manage")
REQUEST_MINUTES = 10
CODE_MINUTES = 10
TOKEN_DAYS = 30
MAX_REDIRECTS = 10
MAX_CLIENT_NAME = 100
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
BLOCKED_SCHEMES = {"javascript", "data", "file", "vbscript", "about"}
VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
CSP_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*$")
CSP_HOST_RE = re.compile(r"^[a-z0-9.-]+$")


class OAuthError(Exception):
    """An OAuth protocol error. ``redirect`` is true when the client may be sent the error."""

    def __init__(self, error, description, *, status=400, redirect=False):
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status
        self.redirect = redirect

    def as_dict(self):
        return {"error": self.error, "error_description": self.description}


def _now():
    return datetime.now(timezone.utc)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def s256_challenge(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def verify_pkce(verifier: str, challenge: str) -> bool:
    if not isinstance(verifier, str) or not VERIFIER_RE.match(verifier):
        return False
    if not isinstance(challenge, str) or not challenge:
        return False
    return hmac.compare_digest(s256_challenge(verifier), challenge)


def parse_scopes(raw) -> list[str]:
    if raw is None or raw == "":
        return list(OAUTH_SCOPES)
    if isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw]
    else:
        parts = str(raw).replace(",", " ").split()
    scopes = []
    for part in parts:
        name = part.strip()
        if not name:
            continue
        if name not in OAUTH_SCOPES:
            raise OAuthError("invalid_scope", f"Unsupported scope {name!r}")
        if name not in scopes:
            scopes.append(name)
    if "read" not in scopes:
        scopes.insert(0, "read")
    return scopes


def validate_redirect_uri(uri: str) -> str:
    if not isinstance(uri, str) or not uri or len(uri) > 2000:
        raise OAuthError("invalid_redirect_uri", "Each redirect URI must be a non-empty absolute URI")
    parts = urlsplit(uri)
    if parts.fragment:
        raise OAuthError("invalid_redirect_uri", "Redirect URIs must not include a fragment")
    scheme = (parts.scheme or "").lower()
    if not scheme or scheme in BLOCKED_SCHEMES:
        raise OAuthError("invalid_redirect_uri", "Redirect URI scheme is not allowed")
    if scheme == "https":
        if not parts.hostname:
            raise OAuthError("invalid_redirect_uri", "HTTPS redirect URIs need a host")
        return uri
    if scheme == "http":
        host = (parts.hostname or "").lower()
        if host not in LOOPBACK_HOSTS:
            raise OAuthError("invalid_redirect_uri", "HTTP redirect URIs are allowed only on loopback")
        return uri
    # Native-app custom schemes (RFC 8252), e.g. com.example.app:/oauth/callback
    if not (parts.netloc or parts.path):
        raise OAuthError("invalid_redirect_uri", "Redirect URI is missing a target")
    return uri


def csp_form_action_source(redirect_uri: str) -> str:
    """CSP ``form-action`` source for a validated redirect URI.

    Built only from parsed scheme/host/port so a registered URI cannot inject
    extra CSP directives. HTTP(S) callbacks contribute their origin; custom
    app schemes contribute ``scheme:``.
    """
    validate_redirect_uri(redirect_uri)
    parts = urlsplit(redirect_uri)
    scheme = (parts.scheme or "").lower()
    if not CSP_SCHEME_RE.match(scheme):
        raise OAuthError("invalid_redirect_uri", "Redirect URI scheme is not allowed")
    if scheme in ("http", "https"):
        host = (parts.hostname or "").lower()
        if not host:
            raise OAuthError("invalid_redirect_uri", "Redirect URI is missing a host")
        if ":" in host:
            host_fmt = f"[{host}]"
        elif not CSP_HOST_RE.match(host):
            raise OAuthError("invalid_redirect_uri", "Redirect URI host is not allowed")
        else:
            host_fmt = host
        port = parts.port
        origin = f"{scheme}://{host_fmt}"
        if port:
            origin += f":{port}"
        return origin
    return f"{scheme}:"


def consent_content_security_policy(redirect_uri: str) -> str:
    """Consent-page CSP: forms may post here and then follow the client redirect."""
    source = csp_form_action_source(redirect_uri)
    return (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"form-action 'self' {source}; base-uri 'none'"
    )


def canonical_resource(base: str) -> str:
    return base.rstrip("/") + "/mcp"


def resource_matches(requested: str | None, base: str) -> bool:
    if not requested:
        return True
    value = requested.strip()
    if not value:
        return True
    allowed = {
        canonical_resource(base),
        base.rstrip("/"),
        base.rstrip("/") + "/",
    }
    return value.rstrip("/") in {item.rstrip("/") for item in allowed} or value in allowed


def redirect_with(redirect_uri: str, params: dict) -> str:
    parts = urlsplit(redirect_uri)
    query = parts.query
    extra = urlencode({k: v for k, v in params.items() if v is not None})
    joined = f"{query}&{extra}" if query and extra else (query or extra)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, joined, ""))


def register_client(body: dict, *, cursor=None) -> dict:
    if not isinstance(body, dict):
        raise OAuthError("invalid_client_metadata", "Registration body must be a JSON object")
    raw_uris = body.get("redirect_uris")
    if not isinstance(raw_uris, list) or not raw_uris:
        raise OAuthError("invalid_redirect_uri", "redirect_uris must be a non-empty array")
    if len(raw_uris) > MAX_REDIRECTS:
        raise OAuthError("invalid_redirect_uri", f"At most {MAX_REDIRECTS} redirect URIs")
    redirect_uris = [validate_redirect_uri(uri) for uri in raw_uris]
    if len(set(redirect_uris)) != len(redirect_uris):
        raise OAuthError("invalid_redirect_uri", "redirect_uris must be unique")

    grant_types = body.get("grant_types") or ["authorization_code"]
    response_types = body.get("response_types") or ["code"]
    auth_method = body.get("token_endpoint_auth_method") or "none"
    if grant_types != ["authorization_code"]:
        raise OAuthError("invalid_client_metadata", "Only the authorization_code grant is supported")
    if response_types != ["code"]:
        raise OAuthError("invalid_client_metadata", "Only the code response type is supported")
    if auth_method != "none":
        raise OAuthError("invalid_client_metadata", "Public clients must use token_endpoint_auth_method none")

    name = str(body.get("client_name") or "MCP client").strip() or "MCP client"
    if len(name) > MAX_CLIENT_NAME:
        raise OAuthError("invalid_client_metadata", "client_name is too long")

    client_id = "atma_" + secrets.token_urlsafe(18)
    issued = int(_now().timestamp())
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            """INSERT INTO atma_oauth_clients(client_id, client_name, redirect_uris)
               VALUES (%s, %s, %s)""",
            (client_id, name, redirect_uris),
        )
    return {
        "client_id": client_id,
        "client_id_issued_at": issued,
        "client_name": name,
        "redirect_uris": redirect_uris,
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def _client(cur, client_id):
    if not client_id:
        return None
    cur.execute(
        "SELECT client_id, client_name, redirect_uris FROM atma_oauth_clients WHERE client_id=%s",
        (client_id,),
    )
    return cur.fetchone()


def start_authorization(params: dict, *, base: str, cursor=None) -> dict:
    """Validate an authorization request and store a pending consent record."""
    client_id = str(params.get("client_id") or "")
    redirect_uri = str(params.get("redirect_uri") or "")
    state = params.get("state")
    if state is not None:
        state = str(state)
        if len(state) > 512:
            raise OAuthError("invalid_request", "state is too long")

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        client = _client(cur, client_id)
        if not client:
            raise OAuthError("invalid_client", "Unknown client_id", status=401)
        try:
            validate_redirect_uri(redirect_uri)
        except OAuthError:
            raise OAuthError("invalid_request", "redirect_uri is not allowed") from None
        if redirect_uri not in list(client["redirect_uris"]):
            raise OAuthError("invalid_request", "redirect_uri is not registered for this client")

        response_type = str(params.get("response_type") or "")
        if response_type != "code":
            raise OAuthError("unsupported_response_type", "response_type must be code", redirect=True)
        method = str(params.get("code_challenge_method") or "")
        challenge = str(params.get("code_challenge") or "")
        if method != "S256" or not CHALLENGE_RE.match(challenge):
            raise OAuthError("invalid_request", "PKCE S256 code_challenge is required", redirect=True)
        if not resource_matches(params.get("resource"), base):
            raise OAuthError("invalid_target", "resource does not match this Atma bridge", redirect=True)
        try:
            scopes = parse_scopes(params.get("scope"))
        except OAuthError as exc:
            exc.redirect = True
            raise

        request_id = str(uuid.uuid4())
        expires = _now() + timedelta(minutes=REQUEST_MINUTES)
        resource = str(params.get("resource") or canonical_resource(base))
        cur.execute(
            """INSERT INTO atma_oauth_requests
               (id, client_id, redirect_uri, state, scopes, code_challenge, resource, expires_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (request_id, client_id, redirect_uri, state, scopes, challenge, resource, expires),
        )
    return {
        "request_id": request_id,
        "client_id": client_id,
        "client_name": client["client_name"],
        "redirect_uri": redirect_uri,
        "state": state,
        "scopes": scopes,
        "resource": resource,
    }


def _pending(cur, request_id):
    try:
        parsed = str(uuid.UUID(str(request_id)))
    except (ValueError, TypeError, AttributeError):
        raise OAuthError("invalid_request", "Unknown or expired authorization request") from None
    cur.execute(
        """SELECT r.id, r.client_id, r.redirect_uri, r.state, r.scopes, r.code_challenge, r.resource,
                  c.client_name
           FROM atma_oauth_requests r
           JOIN atma_oauth_clients c ON c.client_id = r.client_id
           WHERE r.id=%s AND r.expires_at > now()
           FOR UPDATE OF r""",
        (parsed,),
    )
    row = cur.fetchone()
    if not row:
        raise OAuthError("invalid_request", "Unknown or expired authorization request")
    return row


def _owner_grant(proof: dict, *, cursor) -> tuple[list[str], str | None]:
    """Return (allowed scopes, invite_id or None) after proving the owner."""
    pairing = str(proof.get("pairing_code") or "").strip()
    username = str(proof.get("username") or "").strip()
    password = proof.get("password") if isinstance(proof.get("password"), str) else ""
    credential = str(proof.get("owner_credential") or "").strip()

    if pairing:
        invite = connections.lookup_invite(pairing, cursor=cursor)
        allowed = [scope for scope in OAUTH_SCOPES if scope in set(invite["permissions"]) | {"read"}]
        return allowed, str(invite["id"])

    if username or password:
        owner = web_auth.verify_owner_login(username, password, cursor=cursor)
        if not owner:
            raise PermissionError("Owner sign-in failed")
        allowed = [scope for scope in OAUTH_SCOPES if scope in set(owner["permissions"]) | {"read"}]
        return allowed, None

    if credential:
        identity = connections.authorize(cursor, credential, "manage")
        allowed = [scope for scope in OAUTH_SCOPES if scope in set(identity["permissions"]) | {"read"}]
        return allowed, None

    raise PermissionError("Owner pairing code, owner password, or owner session required")


def decide_authorization(request_id, *, approve: bool, proof: dict, approved_scopes=None, cursor=None) -> str:
    """Approve or deny consent. Returns the client redirect URL."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        pending = _pending(cur, request_id)
        redirect_uri = pending["redirect_uri"]
        state = pending["state"]
        if not approve:
            cur.execute("DELETE FROM atma_oauth_requests WHERE id=%s", (pending["id"],))
            return redirect_with(redirect_uri, {"error": "access_denied", "state": state})

        allowed, invite_id = _owner_grant(proof or {}, cursor=cur)
        requested = list(pending["scopes"])
        chosen = parse_scopes(approved_scopes if approved_scopes is not None else requested)
        granted = [scope for scope in chosen if scope in requested and scope in allowed]
        if "read" not in granted:
            granted.insert(0, "read")
        if not set(granted) <= set(allowed):
            raise PermissionError("This owner proof cannot grant the requested scopes")

        code = secrets.token_urlsafe(32)
        expires = _now() + timedelta(minutes=CODE_MINUTES)
        cur.execute(
            """INSERT INTO atma_oauth_codes
               (code_digest, client_id, redirect_uri, scopes, code_challenge, resource, invite_id, expires_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (connections.digest(code), pending["client_id"], redirect_uri, granted,
             pending["code_challenge"], pending["resource"], invite_id, expires),
        )
        cur.execute("DELETE FROM atma_oauth_requests WHERE id=%s", (pending["id"],))
    return redirect_with(redirect_uri, {"code": code, "state": state})


def exchange_code(form: dict, *, base: str, cursor=None) -> dict:
    grant_type = str(form.get("grant_type") or "")
    if grant_type != "authorization_code":
        raise OAuthError("unsupported_grant_type", "grant_type must be authorization_code")
    code = str(form.get("code") or "")
    redirect_uri = str(form.get("redirect_uri") or "")
    client_id = str(form.get("client_id") or "")
    verifier = str(form.get("code_verifier") or "")
    if not code or not redirect_uri or not client_id or not verifier:
        raise OAuthError("invalid_request", "code, redirect_uri, client_id and code_verifier are required")
    if not resource_matches(form.get("resource"), base):
        raise OAuthError("invalid_target", "resource does not match this Atma bridge")

    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        client = _client(cur, client_id)
        if not client:
            raise OAuthError("invalid_client", "Unknown client_id", status=401)
        cur.execute(
            """SELECT code_digest, client_id, redirect_uri, scopes, code_challenge, resource, invite_id
               FROM atma_oauth_codes
               WHERE code_digest=%s AND used_at IS NULL AND expires_at > now()
               FOR UPDATE""",
            (connections.digest(code),),
        )
        row = cur.fetchone()
        if not row or row["client_id"] != client_id or row["redirect_uri"] != redirect_uri:
            raise OAuthError("invalid_grant", "Authorization code is invalid, expired, or already used")
        if not verify_pkce(verifier, row["code_challenge"]):
            raise OAuthError("invalid_grant", "PKCE verification failed")
        if row["resource"] and not resource_matches(row["resource"], base):
            raise OAuthError("invalid_grant", "Authorization code was issued for a different resource")

        cur.execute("UPDATE atma_oauth_codes SET used_at=now() WHERE code_digest=%s", (row["code_digest"],))
        expires_at = _now() + timedelta(days=TOKEN_DAYS)
        name = f"oauth:{client['client_name']}"[:100]
        connection_id, token = connections.issue(name, list(row["scopes"]), expires_at=expires_at, cursor=cur)
        if row["invite_id"]:
            connections.consume_invite(row["invite_id"], connection_id, cursor=cur)

    scopes = sorted(row["scopes"])
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": TOKEN_DAYS * 24 * 3600,
        "scope": " ".join(scopes),
        "connection_id": connection_id,
    }


def consent_page(pending: dict, *, error: str | None = None) -> str:
    """Owner consent form. All interpolated values are HTML-escaped."""
    scopes = "".join(
        f'<label><input type="checkbox" name="scope" value="{html.escape(scope)}" checked> '
        f"{html.escape(scope)}</label> "
        for scope in pending["scopes"]
    )
    err = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Authorize Atma access</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body {{ font-family: sans-serif; max-width: 36rem; margin: 2rem auto; padding: 0 1rem; }}
label {{ display: block; margin: 0.4rem 0; }}
input[type=text], input[type=password] {{ width: 100%; padding: 0.4rem; }}
.error {{ color: #a40000; }}
.actions {{ margin-top: 1rem; display: flex; gap: 0.5rem; }}
</style></head><body>
<h1>Authorize Atma access</h1>
<p><strong>{html.escape(pending["client_name"])}</strong> wants to connect to this Atma bridge.</p>
<p>Redirect: <code>{html.escape(pending["redirect_uri"])}</code></p>
{err}
<form method="post" action="/oauth/authorize">
<input type="hidden" name="request_id" value="{html.escape(pending["request_id"])}">
<p>Scopes</p>
{scopes}
<p>Prove you are the owner with one of:</p>
<label>Pairing code <input type="text" name="pairing_code" autocomplete="one-time-code"></label>
<label>Owner username <input type="text" name="username" autocomplete="username"></label>
<label>Owner password <input type="password" name="password" autocomplete="current-password"></label>
<label>Owner connection credential <input type="password" name="owner_credential" autocomplete="off"></label>
<div class="actions">
<button type="submit" name="decision" value="approve">Approve</button>
<button type="submit" name="decision" value="deny">Deny</button>
</div>
</form>
</body></html>
"""


def error_page(message: str) -> str:
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>Authorization error</title></head><body>"
        f"<h1>Authorization error</h1><p>{html.escape(message)}</p></body></html>"
    )


def protected_resource_metadata(base: str) -> dict:
    return {
        "resource": canonical_resource(base),
        "authorization_servers": [base.rstrip("/")],
        "bearer_methods_supported": ["header"],
        "scopes_supported": list(OAUTH_SCOPES),
        "resource_name": "Atma",
        "resource_documentation": base.rstrip("/") + "/.well-known/atma",
    }


def authorization_server_metadata(base: str) -> dict:
    issuer = base.rstrip("/")
    return {
        "issuer": issuer,
        "authorization_endpoint": issuer + "/oauth/authorize",
        "token_endpoint": issuer + "/oauth/token",
        "registration_endpoint": issuer + "/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": list(OAUTH_SCOPES),
        "service_documentation": issuer + "/.well-known/atma",
    }

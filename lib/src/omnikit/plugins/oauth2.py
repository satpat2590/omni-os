"""Shared OAuth2 authorization, token refresh, and atomic mode-0600 .env persistence (OMNI-139).

Supports WHOOP, Google Drive, Spotify, and future OAuth2 plugins with:
- Interactive loopback callback flow + manual code/URL fallback
- Automatic refresh_token exchange with in-process + fcntl.flock serialization
- Atomic mode-0600 persistence to ~/.config/omni/plugins.env (or provider-specific .env)
- Consistent health/auth error classification (auth_missing, auth_expired, rate_limited, unreachable)

Secrets never enter Git, YAML, Postgres, logs, or returned summary dicts.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import shlex
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

DEFAULT_TIMEOUT_S = 10.0
HEALTH_TIMEOUT_S = 5.0
USER_AGENT = "omnikit-oauth2/1.0"

TransportResponse = Union[
    Tuple[int, Union[bytes, str, Dict[str, Any]]],
    Tuple[int, Mapping[str, str], Union[bytes, str, Dict[str, Any]]],
]
HttpTransport = Callable[..., TransportResponse]


class OAuth2Error(RuntimeError):
    """Base OAuth2 error; messages never include secrets."""


class OAuth2ConfigError(OAuth2Error):
    """Missing client credentials, refresh token, or writable token file (maps to auth_missing)."""


class OAuth2AuthError(OAuth2Error):
    """Authorization or refresh token rejected/expired (maps to auth_expired)."""


class OAuth2RateLimitError(OAuth2Error):
    """Token endpoint rate limited (maps to rate_limited)."""


class OAuth2NetworkError(OAuth2Error):
    """Token endpoint unreachable (maps to unreachable)."""


@dataclass(frozen=True)
class OAuth2ProviderConfig:
    """Declarative OAuth2 endpoints and env conventions for a plugin provider."""

    plugin_id: str
    env_prefix: str
    authorize_url: str
    token_url: str
    default_scopes: Tuple[str, ...]
    default_redirect_uri: str
    use_pkce: bool = False
    require_client_secret: bool = True
    refresh_scope: Optional[str] = None
    extra_authorize_params: Mapping[str, str] = field(default_factory=dict)
    default_env_filename: str = "plugins.env"

    @property
    def env_access_token(self) -> str:
        return f"{self.env_prefix}ACCESS_TOKEN"

    @property
    def env_refresh_token(self) -> str:
        return f"{self.env_prefix}REFRESH_TOKEN"

    @property
    def env_client_id(self) -> str:
        return f"{self.env_prefix}CLIENT_ID"

    @property
    def env_client_secret(self) -> str:
        return f"{self.env_prefix}CLIENT_SECRET"

    @property
    def env_token_url(self) -> str:
        return f"{self.env_prefix}TOKEN_URL"

    @property
    def env_token_file(self) -> str:
        return f"{self.env_prefix}TOKEN_FILE"

    @property
    def env_credentials_file(self) -> str:
        return f"{self.env_prefix}CREDENTIALS_FILE"

    @property
    def env_expires_at(self) -> str:
        return f"{self.env_prefix}EXPIRES_AT"

    @property
    def env_scopes(self) -> str:
        return f"{self.env_prefix}SCOPES"


OAUTH2_PROVIDERS: Dict[str, OAuth2ProviderConfig] = {
    "whoop": OAuth2ProviderConfig(
        plugin_id="whoop",
        env_prefix="OMNI_PLUGIN_WHOOP_",
        authorize_url="https://api.prod.whoop.com/oauth/oauth2/auth",
        token_url="https://api.prod.whoop.com/oauth/oauth2/token",
        default_scopes=("offline", "read:profile", "read:workout", "read:cycles", "read:recovery", "read:sleep"),
        default_redirect_uri="http://127.0.0.1:8769/whoop/callback",
        use_pkce=False,
        require_client_secret=True,
        refresh_scope="offline",
        default_env_filename="plugins.env",
    ),
    "google_drive": OAuth2ProviderConfig(
        plugin_id="google_drive",
        env_prefix="OMNI_PLUGIN_GOOGLE_DRIVE_",
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        default_scopes=("https://www.googleapis.com/auth/drive.metadata.readonly",),
        default_redirect_uri="http://127.0.0.1:8770/google_drive/callback",
        use_pkce=False,
        require_client_secret=True,
        extra_authorize_params={"access_type": "offline", "prompt": "consent"},
        default_env_filename="plugins.env",
    ),
    "spotify": OAuth2ProviderConfig(
        plugin_id="spotify",
        env_prefix="OMNI_PLUGIN_SPOTIFY_",
        authorize_url="https://accounts.spotify.com/authorize",
        token_url="https://accounts.spotify.com/api/token",
        default_scopes=("user-read-recently-played", "user-read-private"),
        default_redirect_uri="http://127.0.0.1:8768/spotify/callback",
        use_pkce=True,
        require_client_secret=False,
        default_env_filename="spotify.env",
    ),
}


@dataclass(frozen=True)
class OAuth2Session:
    """Ephemeral OAuth2 authorization session (state + optional PKCE verifier)."""

    provider_id: str
    url: str
    state: str
    redirect_uri: str
    scopes: Tuple[str, ...]
    code_verifier: Optional[str] = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def default_http_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    timeout: float,
    body: Optional[bytes] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **headers}
    req = urllib.request.Request(url, headers=req_headers, method=method, data=body)
    try:
        resp = urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        resp = exc
    with resp:
        return int(resp.code), dict(resp.headers.items()), resp.read(8 * 1024 * 1024)


def _decode_json_response(resp: TransportResponse) -> Tuple[int, Optional[Dict[str, Any]]]:
    if len(resp) == 2:
        status, body = resp
    elif len(resp) == 3:
        status, _headers, body = resp
    else:
        raise RuntimeError(f"transport returned invalid tuple length {len(resp)}")

    if isinstance(body, dict):
        return int(status), body
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body)
    if not text.strip():
        return int(status), None
    try:
        parsed = json.loads(text)
        return int(status), parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return int(status), None


_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: Dict[Path, threading.Lock] = {}


def _get_process_lock(path: Path) -> threading.Lock:
    resolved = path.resolve()
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _PROCESS_LOCKS[resolved] = lock
        return lock


@contextlib.contextmanager
def token_file_lock(path: Path):
    """Serialize token refreshes across threads (threading.Lock) and processes (fcntl.flock)."""
    proc_lock = _get_process_lock(path)
    with proc_lock:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = path.with_name(f".{path.name}.lock")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(lock_path), flags, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                if not os.fstat(fd).st_size:
                    os.write(fd, b"0")
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if os.name == "nt":
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def env_base_dir(env: Mapping[str, str]) -> Path:
    env_dir = str(env.get("OMNI_ENV_DIR", "")).strip()
    if env_dir:
        return Path(env_dir).expanduser()
    home = str(env.get("HOME", "")).strip()
    if home:
        return Path(home).expanduser() / ".config" / "omni"
    return Path.home() / ".config" / "omni"


def resolve_token_file(
    provider: OAuth2ProviderConfig,
    env: Mapping[str, str],
    *,
    override: Optional[Union[str, Path]] = None,
    create_default: bool = False,
) -> Optional[Path]:
    """Resolve the private .env file used to read/persist tokens for ``provider``."""
    if override:
        return Path(override).expanduser()
    for env_key in (provider.env_token_file, provider.env_credentials_file):
        explicit = str(env.get(env_key, "")).strip()
        if explicit:
            return Path(explicit).expanduser()
    base = env_base_dir(env)
    if base.is_dir():
        for candidate in sorted(base.glob("*.env")):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            try:
                text = candidate.read_text()
            except OSError:
                continue
            if f"{provider.env_access_token}=" in text or f"{provider.env_client_id}=" in text:
                return candidate
    default_path = base / provider.default_env_filename
    if create_default or default_path.exists():
        return default_path
    return None


def read_env_tokens(path: Path, env_prefix: str) -> Dict[str, str]:
    """Read ``<env_prefix>*`` key/value pairs from ``path``."""
    if not path.exists():
        return {}
    if path.is_symlink():
        raise OAuth2ConfigError(f"credential file {path} must not be a symlink")
    try:
        text = path.read_text()
    except OSError as exc:
        raise OAuth2ConfigError(f"cannot read credential file {path}: {exc}") from exc
    out: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, raw_val = line.partition("=")
        key = key.strip()
        if not sep or not key.startswith(env_prefix):
            continue
        try:
            parts = shlex.split(raw_val, comments=True)
            val = parts[0] if parts else ""
        except ValueError:
            val = raw_val.strip().strip('"').strip("'")
        if val:
            out[key] = val
    return out


def persist_env_tokens(path: Path, updates: Mapping[str, Optional[str]]) -> None:
    """Atomically update ``updates`` in ``path`` with mode 0600, preserving all other lines."""
    if path.is_symlink():
        raise OAuth2ConfigError(f"credential file {path} must not be a symlink")
    for k, v in updates.items():
        if not k or not k.replace("_", "").isalnum():
            raise ValueError(f"invalid env key {k!r}")
        if v is not None and ("\n" in str(v) or "\r" in str(v)):
            raise ValueError(f"credential value for {k} must be single-line")

    try:
        existing = path.read_text() if path.exists() else ""
    except OSError as exc:
        raise OAuth2ConfigError(f"cannot read credential file {path}: {exc}") from exc

    pending = {k: v for k, v in updates.items() if v is not None}
    written: set[str] = set()
    out_lines: List[str] = []

    for line in existing.splitlines():
        stripped = line.strip()
        candidate = stripped[len("export "):].lstrip() if stripped.startswith("export ") else stripped
        key, sep, _ = candidate.partition("=")
        key = key.strip()
        if sep and key in updates:
            val = updates[key]
            if val is not None:
                out_lines.append(f"{key}={shlex.quote(str(val))}")
                written.add(key)
            # If val is None, omit line (explicit clear)
        else:
            out_lines.append(line)

    for key in sorted(pending):
        if key not in written:
            out_lines.append(f"{key}={shlex.quote(str(pending[key]))}")

    new_text = "\n".join(out_lines).rstrip("\n") + "\n" if out_lines else ""

    parent = path.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise OAuth2ConfigError(f"cannot create credential dir {parent}: {exc}") from exc

    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_env_dir(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Merge process env with ``$OMNI_ENV_DIR/*.env`` (or ``~/.config/omni/*.env``)."""
    merged = dict(os.environ if env is None else env)
    base = env_base_dir(merged)
    if base.is_dir():
        for path in sorted(base.glob("*.env")):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                text = path.read_text()
            except OSError:
                continue
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].lstrip()
                key, sep, raw_val = line.partition("=")
                key = key.strip()
                if not sep or not key or key in merged:
                    continue
                try:
                    parts = shlex.split(raw_val, comments=True)
                    val = parts[0] if parts else ""
                except ValueError:
                    val = raw_val.strip().strip('"').strip("'")
                if val:
                    merged[key] = val
    return merged


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def validate_loopback_redirect(uri: str) -> str:
    parsed = urllib.parse.urlsplit(uri)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
        raise ValueError("redirect URI must have a host and no credentials, query, or fragment")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1", "localhost")
    ):
        raise ValueError("redirect URI must use HTTPS or an HTTP loopback address")
    return uri


def build_authorize_url(
    provider: OAuth2ProviderConfig,
    client_id: str,
    redirect_uri: Optional[str] = None,
    *,
    scopes: Optional[Sequence[str]] = None,
) -> OAuth2Session:
    if not str(client_id or "").strip():
        raise OAuth2ConfigError(f"missing {provider.env_client_id}")
    redir = validate_loopback_redirect(redirect_uri or provider.default_redirect_uri)
    scope_tuple = tuple(scopes) if scopes is not None else provider.default_scopes
    state = secrets.token_urlsafe(24)
    params: Dict[str, str] = {
        "response_type": "code",
        "client_id": str(client_id).strip(),
        "redirect_uri": redir,
        "scope": " ".join(scope_tuple),
        "state": state,
        **dict(provider.extra_authorize_params),
    }
    verifier: Optional[str] = None
    if provider.use_pkce:
        verifier = secrets.token_urlsafe(48)
        params["code_challenge_method"] = "S256"
        params["code_challenge"] = _pkce_challenge(verifier)

    url = provider.authorize_url + "?" + urllib.parse.urlencode(params)
    return OAuth2Session(
        provider_id=provider.plugin_id,
        url=url,
        state=state,
        redirect_uri=redir,
        scopes=scope_tuple,
        code_verifier=verifier,
    )


def _extract_code_and_verify_state(session: OAuth2Session, raw_input: str) -> str:
    text = str(raw_input or "").strip()
    if not text:
        raise OAuth2AuthError("authorization code or callback URL is empty")
    if "://" in text or text.startswith("?") or "code=" in text:
        parsed = urllib.parse.urlsplit(text if "://" in text else ("http://localhost" + (text if text.startswith("?") else "?" + text)))
        query = urllib.parse.parse_qs(parsed.query)
        if query.get("error"):
            raise OAuth2AuthError(f"OAuth2 consent denied: {query['error'][0]}")
        state = query.get("state", [""])[0]
        if state and not hmac.compare_digest(state, session.state):
            raise OAuth2AuthError("OAuth2 state mismatch")
        code = query.get("code", [""])[0]
        if not code:
            raise OAuth2AuthError("callback URL missing authorization code")
        return code
    return text


def exchange_authorization_code(
    provider: OAuth2ProviderConfig,
    session: OAuth2Session,
    callback_or_code: str,
    env: Mapping[str, str],
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    token_file: Optional[Union[str, Path]] = None,
    transport: Optional[HttpTransport] = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> Dict[str, Any]:
    """Exchange an authorization code (or callback URL) and persist tokens atomically (0600)."""
    cid = str(client_id or env.get(provider.env_client_id, "")).strip()
    csec = str(client_secret or env.get(provider.env_client_secret, "")).strip()
    if not cid:
        raise OAuth2ConfigError(f"missing {provider.env_client_id}")
    if provider.require_client_secret and not csec:
        raise OAuth2ConfigError(f"missing {provider.env_client_secret}")

    code = _extract_code_and_verify_state(session, callback_or_code)
    dest = resolve_token_file(provider, env, override=token_file, create_default=True)
    if dest is None:
        raise OAuth2ConfigError(f"cannot determine credential file for {provider.plugin_id}")

    form_fields: Dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": session.redirect_uri,
        "client_id": cid,
    }
    if csec:
        form_fields["client_secret"] = csec
    if session.code_verifier:
        form_fields["code_verifier"] = session.code_verifier

    token_url = str(env.get(provider.env_token_url, "")).strip() or provider.token_url
    http = transport or default_http_transport
    body_bytes = urllib.parse.urlencode(form_fields).encode("utf-8")
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}

    try:
        resp = http("POST", token_url, headers, timeout_s, body_bytes)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise OAuth2NetworkError(f"{provider.plugin_id} token endpoint unreachable: {type(exc).__name__}") from exc

    status, data = _decode_json_response(resp)
    if status in (400, 401, 403):
        raise OAuth2AuthError(f"{provider.plugin_id} authorization code exchange rejected (HTTP {status})")
    if status == 429:
        raise OAuth2RateLimitError(f"{provider.plugin_id} token endpoint rate limited (HTTP 429)")
    if status != 200 or not isinstance(data, dict):
        raise OAuth2Error(f"{provider.plugin_id} token exchange failed (HTTP {status})")

    access = data.get("access_token")
    if not isinstance(access, str) or not access:
        raise OAuth2Error(f"{provider.plugin_id} token exchange response missing access_token")
    refresh = data.get("refresh_token")
    expires_in = data.get("expires_in")
    expires_at: Optional[str] = None
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))).isoformat().replace("+00:00", "Z")
    granted_scopes = str(data.get("scope") or " ".join(session.scopes)).strip()

    updates: Dict[str, Optional[str]] = {
        provider.env_client_id: cid,
        provider.env_access_token: access,
        provider.env_scopes: granted_scopes,
    }
    if csec:
        updates[provider.env_client_secret] = csec
    if isinstance(refresh, str) and refresh:
        updates[provider.env_refresh_token] = refresh
    if expires_at:
        updates[provider.env_expires_at] = expires_at

    with token_file_lock(dest):
        persist_env_tokens(dest, updates)

    return {
        "plugin_id": provider.plugin_id,
        "token_file": str(dest),
        "scopes": granted_scopes.split() if granted_scopes else [],
        "expires_at": expires_at,
        "has_refresh_token": bool(isinstance(refresh, str) and refresh),
    }


def refresh_oauth2_token(
    provider: OAuth2ProviderConfig,
    env: Mapping[str, str],
    *,
    stale_access_token: Optional[str] = None,
    token_file_override: Optional[Union[str, Path]] = None,
    transport: Optional[HttpTransport] = None,
    timeout_s: float = HEALTH_TIMEOUT_S,
) -> str:
    """Refresh an OAuth2 access token with lock + atomic mode-0600 persistence."""
    cid = str(env.get(provider.env_client_id, "")).strip()
    csec = str(env.get(provider.env_client_secret, "")).strip()
    env_refresh = str(env.get(provider.env_refresh_token, "")).strip()

    if not cid:
        raise OAuth2ConfigError(f"missing {provider.env_client_id}; cannot refresh {provider.plugin_id} access token")
    if provider.require_client_secret and not csec:
        raise OAuth2ConfigError(f"missing {provider.env_client_secret}; cannot refresh {provider.plugin_id} access token")

    token_file = resolve_token_file(provider, env, override=token_file_override, create_default=False)
    if token_file is None:
        raise OAuth2ConfigError(
            f"no {provider.plugin_id} token file to persist refreshed tokens into "
            f"(set {provider.env_token_file} or place {provider.env_access_token} in $OMNI_ENV_DIR/*.env)"
        )

    http = transport or default_http_transport
    with token_file_lock(token_file):
        stored = read_env_tokens(token_file, provider.env_prefix)
        file_access = stored.get(provider.env_access_token)
        if file_access and (stale_access_token is None or file_access != stale_access_token):
            return file_access

        refresh_token = stored.get(provider.env_refresh_token) or env_refresh
        if not refresh_token:
            raise OAuth2ConfigError(
                f"missing {provider.env_refresh_token}; cannot refresh {provider.plugin_id} access token"
            )

        form_fields: Dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": cid,
        }
        if csec:
            form_fields["client_secret"] = csec
        if provider.refresh_scope:
            form_fields["scope"] = provider.refresh_scope

        token_url = str(env.get(provider.env_token_url, "")).strip() or provider.token_url
        body_bytes = urllib.parse.urlencode(form_fields).encode("utf-8")
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}

        try:
            resp = http("POST", token_url, headers, timeout_s, body_bytes)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise OAuth2NetworkError(f"{provider.plugin_id} token endpoint unreachable: {type(exc).__name__}") from exc

        status, data = _decode_json_response(resp)
        if status in (400, 401, 403):
            raise OAuth2AuthError(f"{provider.plugin_id} token refresh rejected (HTTP {status})")
        if status == 429:
            raise OAuth2RateLimitError(f"{provider.plugin_id} token refresh rate limited (HTTP 429)")
        if status != 200 or not isinstance(data, dict):
            raise OAuth2Error(f"{provider.plugin_id} token refresh HTTP {status}")

        new_access = data.get("access_token")
        if not isinstance(new_access, str) or not new_access:
            raise OAuth2Error(f"{provider.plugin_id} token refresh response missing access_token")
        new_refresh = data.get("refresh_token")

        updates: Dict[str, Optional[str]] = {
            provider.env_access_token: new_access,
            provider.env_refresh_token: str(new_refresh or refresh_token),
        }
        expires_in = data.get("expires_in")
        if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
            updates[provider.env_expires_at] = (
                (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in)))
                .isoformat()
                .replace("+00:00", "Z")
            )
        persist_env_tokens(token_file, updates)
        return new_access


def run_interactive_oauth2_flow(
    provider_id: str,
    env: Mapping[str, str],
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    scopes: Optional[Sequence[str]] = None,
    token_file: Optional[Union[str, Path]] = None,
    no_browser: bool = False,
    manual: bool = False,
    timeout_s: int = 300,
    browser_open: Callable[[str], Any] = webbrowser.open,
    input_fn: Callable[[str], str] = input,
    transport: Optional[HttpTransport] = None,
) -> Dict[str, Any]:
    """Run an interactive OAuth2 loopback flow with manual code/URL fallback."""
    if provider_id not in OAUTH2_PROVIDERS:
        raise ValueError(
            f"OAuth2 interactive flow is not configured for {provider_id!r}; "
            f"supported: {', '.join(sorted(OAUTH2_PROVIDERS))}"
        )
    provider = OAUTH2_PROVIDERS[provider_id]
    merged_env = load_env_dir(env)
    cid = str(client_id or merged_env.get(provider.env_client_id, "")).strip()
    csec = str(client_secret or merged_env.get(provider.env_client_secret, "")).strip()

    session = build_authorize_url(provider, cid, redirect_uri, scopes=scopes)
    parsed_redir = urllib.parse.urlsplit(session.redirect_uri)

    print(f"Authorize {provider.plugin_id} in your browser:", flush=True)
    print(session.url, flush=True)

    callback_value: Optional[str] = None
    use_loopback = (
        not manual
        and parsed_redir.scheme == "http"
        and parsed_redir.hostname in ("127.0.0.1", "::1", "localhost")
    )

    if use_loopback:
        result: Dict[str, str] = {}

        class _CallbackHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # Callback URLs contain authorization codes.

            def do_GET(self):
                req_parsed = urllib.parse.urlsplit(self.path)
                if req_parsed.path != parsed_redir.path:
                    self.send_error(404, "Not found")
                    return
                result["callback"] = session.redirect_uri + ("?" + req_parsed.query if req_parsed.query else "")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(
                    f"{provider.plugin_id} authorized. You may close this tab and return to the terminal.".encode()
                )

        class _IPv6Server(HTTPServer):
            address_family = socket.AF_INET6

        bind_host = "127.0.0.1" if parsed_redir.hostname == "localhost" else parsed_redir.hostname
        server_cls = _IPv6Server if bind_host == "::1" else HTTPServer
        try:
            with server_cls((bind_host, parsed_redir.port or 80), _CallbackHandler) as server:
                server.timeout = 1
                if not no_browser:
                    browser_open(session.url)
                deadline = time.monotonic() + min(600, max(1, int(timeout_s)))
                while "callback" not in result and time.monotonic() < deadline:
                    server.handle_request()
            callback_value = result.get("callback")
        except OSError:
            callback_value = None

    if not callback_value:
        if not no_browser and not use_loopback:
            browser_open(session.url)
        callback_value = input_fn("Paste the full callback URL (or authorization code): ").strip()

    return exchange_authorization_code(
        provider,
        session,
        callback_value,
        merged_env,
        client_id=cid,
        client_secret=csec,
        token_file=token_file,
        transport=transport,
    )

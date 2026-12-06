"""Spotify PKCE and refreshable credentials. Values stay in a private .env file."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import shlex
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

PREFIX = "OMNI_PLUGIN_SPOTIFY_"
TOKEN_URL = "https://accounts.spotify.com/api/token"
AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
READ_SCOPES = (
    "user-read-private", "user-read-email", "user-read-recently-played", "user-top-read",
    "user-library-read", "user-follow-read", "playlist-read-private",
    "playlist-read-collaborative", "user-read-playback-state", "user-read-currently-playing",
    "user-read-playback-position",
)
WRITE_SCOPES = (
    "user-library-modify", "user-follow-modify", "playlist-modify-private",
    "playlist-modify-public", "user-modify-playback-state", "ugc-image-upload",
)
SCOPE_PRESETS = {"history": ("user-read-recently-played",), "read": READ_SCOPES,
                 "all": READ_SCOPES + WRITE_SCOPES}
KNOWN_SCOPES = frozenset(READ_SCOPES + WRITE_SCOPES + ("streaming", "app-remote-control", "user-personalized"))


class SpotifyAuthError(RuntimeError):
    """Safe-to-display authentication error; never includes upstream bodies or credentials."""


def resolve_scopes(preset="all", scopes=None):
    if scopes is None:
        if preset not in SCOPE_PRESETS:
            raise ValueError("scope_preset must be history, read, or all")
        scopes = SCOPE_PRESETS[preset]
    if isinstance(scopes, str):
        scopes = scopes.replace(",", " ").split()
    if not isinstance(scopes, (list, tuple)) or not all(isinstance(s, str) for s in scopes):
        raise ValueError("scopes must be a list of scope names")
    unknown = set(scopes) - KNOWN_SCOPES
    if unknown:
        raise ValueError("unknown Spotify scope(s): " + ", ".join(sorted(unknown)))
    return tuple(sorted(set(scopes)))


def validate_redirect(uri):
    p = urllib.parse.urlsplit(uri)
    if p.username or p.password or p.query or p.fragment or not p.hostname:
        raise ValueError("redirect URI must have a host and no credentials, query, or fragment")
    if p.scheme != "https" and not (p.scheme == "http" and p.hostname in ("127.0.0.1", "::1")):
        raise ValueError("redirect URI requires HTTPS or an explicit HTTP loopback IP; localhost is unsupported")
    return uri


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_transport(method, url, headers, timeout, body=None):
    """No redirects: authorization headers and token request bodies stay on their intended host."""
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": "omnikit-spotify/2", "Accept": "application/json", **headers,
    }, method=method)
    try:
        response = urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.code, dict(response.headers.items()), response.read(8 * 1024 * 1024)


def decode_response(response):
    if len(response) == 2:
        status, body = response
        headers = {}
    else:
        status, headers, body = response
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        try:
            body = json.loads(body) if body else {}
        except ValueError:
            body = {}
    return int(status), {str(k).lower(): str(v) for k, v in headers.items()}, body


def credential_path(env):
    configured = env.get(PREFIX + "CREDENTIALS_FILE")
    if configured:
        return Path(configured).expanduser()
    # Minimal injected test/consumer mappings do not implicitly read a real user's home.
    if env.get("HOME"):
        return Path(env["HOME"]) / ".config" / "omni" / "spotify.env"
    return None


class TokenStore:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        if self.path.suffix != ".env":
            raise ValueError("Spotify credentials must be stored in a private .env file")

    @contextlib.contextmanager
    def locked(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(str(self.path) + ".lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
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
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def read(self):
        if not self.path.exists():
            return {}
        if self.path.is_symlink():
            raise SpotifyAuthError("Spotify credential file must not be a symlink")
        mode = self.path.stat().st_mode
        if os.name != "nt" and mode & 0o077:
            raise SpotifyAuthError("Spotify credential file must have permissions 0600")
        out = {}
        for line in self.path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.startswith(PREFIX):
                try:
                    values = shlex.split(value, comments=True)
                except ValueError:
                    raise SpotifyAuthError("Spotify credential file is malformed") from None
                out[key] = values[0] if values else ""
        return out

    def write(self, values):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise SpotifyAuthError("Spotify credential file must not be a symlink")
        fd, tmp = tempfile.mkstemp(prefix=".spotify-", suffix=".env", dir=self.path.parent)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            # Preserve unrelated credentials if the configured env file is shared.
            previous = self.path.read_text().splitlines() if self.path.exists() else []
            unrelated = [line for line in previous if not line.startswith(PREFIX)]
            with os.fdopen(fd, "w") as f:
                for line in unrelated:
                    f.write(line + "\n")
                for key, value in sorted(values.items()):
                    if not key.startswith(PREFIX) or not key.replace("_", "").isalnum():
                        raise ValueError("invalid Spotify credential key")
                    if "\n" in str(value) or "\r" in str(value):
                        raise ValueError("Spotify credential values must be single-line")
                    f.write(key + "=" + shlex.quote(str(value)) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


@dataclass(frozen=True)
class AuthSession:
    client_id: str
    redirect_uri: str
    scopes: tuple[str, ...]
    state: str = field(repr=False)
    verifier: str = field(repr=False)
    created_at: float = 0

    @property
    def url(self):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).decode().rstrip("=")
        return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.scopes), "state": self.state, "code_challenge_method": "S256",
            "code_challenge": challenge, "show_dialog": "true",
        })


class SpotifyAuth:
    def __init__(self, transport=None, clock=time.time):
        self.transport = transport or http_transport
        self.clock = clock

    def begin(self, client_id, redirect_uri, *, preset="all", scopes=None):
        if not client_id or any(c.isspace() for c in client_id):
            raise ValueError("a Spotify Developer app Client ID is required")
        return AuthSession(client_id, validate_redirect(redirect_uri), resolve_scopes(preset, scopes),
                           secrets.token_urlsafe(32), secrets.token_urlsafe(64), self.clock())

    def _post(self, values):
        try:
            response = self.transport("POST", TOKEN_URL,
                                      {"Content-Type": "application/x-www-form-urlencoded"},
                                      10, urllib.parse.urlencode(values).encode())
            status, _, body = decode_response(response)
        except Exception:
            raise SpotifyAuthError("Spotify token endpoint could not be reached") from None
        if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
            raise SpotifyAuthError("Spotify authorization expired or token exchange failed; reconnect")
        if body.get("token_type", "Bearer").lower() != "bearer":
            raise SpotifyAuthError("Spotify returned an unsupported token type")
        return body

    def _merge_tokens(self, current, response):
        out = dict(current)
        out[PREFIX + "ACCESS_TOKEN"] = response["access_token"]
        if response.get("refresh_token"):
            out[PREFIX + "REFRESH_TOKEN"] = response["refresh_token"]
        if "scope" in response:
            out[PREFIX + "SCOPES"] = response["scope"]
        try:
            lifetime = int(response["expires_in"])
            if lifetime < 1:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise SpotifyAuthError("Spotify returned an invalid token lifetime") from None
        out[PREFIX + "EXPIRES_AT"] = str(int(self.clock()) + lifetime)
        return out

    def complete(self, session, callback_url, store):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(callback_url).query)
        if self.clock() - session.created_at > 600:
            raise SpotifyAuthError("Spotify authorization session expired; start again")
        if not hmac.compare_digest(query.get("state", [""])[0], session.state):
            raise SpotifyAuthError("Spotify callback state did not match")
        if query.get("error") or not query.get("code"):
            raise SpotifyAuthError("Spotify consent was denied or no authorization code was returned")
        response = self._post({"grant_type": "authorization_code", "client_id": session.client_id,
                               "redirect_uri": session.redirect_uri, "code": query["code"][0],
                               "code_verifier": session.verifier})
        current = {PREFIX + "CLIENT_ID": session.client_id, PREFIX + "SCOPES": " ".join(session.scopes)}
        values = self._merge_tokens(current, response)
        if not values.get(PREFIX + "REFRESH_TOKEN"):
            raise SpotifyAuthError("Spotify did not return a refresh token; reconnect")
        with store.locked():
            previous = store.read()
            auth_keys = {PREFIX + key for key in ("ACCESS_TOKEN", "REFRESH_TOKEN", "CLIENT_ID",
                        "CLIENT_SECRET", "SCOPES", "EXPIRES_AT")}
            values = {**{k: v for k, v in previous.items() if k not in auth_keys}, **values}
            store.write(values)
        return {"connected": True, "scopes": values[PREFIX + "SCOPES"].split(),
                "expires_at": int(values[PREFIX + "EXPIRES_AT"])}

    def credentials(self, env, *, force_refresh=False, rejected_token=None):
        path = credential_path(env)
        store = TokenStore(path) if path else None
        with store.locked() if store else contextlib.nullcontext():
            values = {k: v for k, v in env.items() if k.startswith(PREFIX)}
            if store:
                values.update(store.read())
            access = values.get(PREFIX + "ACCESS_TOKEN", "").strip()
            expiry = float(values.get(PREFIX + "EXPIRES_AT") or 0)
            # Another process may already have refreshed the token rejected by this caller.
            refresh_needed = force_refresh and (rejected_token is None or access == rejected_token)
            refresh_needed |= not access or bool(expiry and expiry <= self.clock() + 60)
            if refresh_needed:
                refresh = values.get(PREFIX + "REFRESH_TOKEN")
                client = values.get(PREFIX + "CLIENT_ID")
                if not refresh or not client:
                    raise SpotifyAuthError("missing OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN or refresh credentials; run omni plugin connect spotify")
                if not store:
                    raise SpotifyAuthError("refresh requires OMNI_PLUGIN_SPOTIFY_CREDENTIALS_FILE for persisted rotation")
                values = self._merge_tokens(values, self._post({
                    "grant_type": "refresh_token", "refresh_token": refresh, "client_id": client,
                }))
                store.write(values)
            if not values.get(PREFIX + "ACCESS_TOKEN"):
                raise SpotifyAuthError("missing Spotify access token")
            return values

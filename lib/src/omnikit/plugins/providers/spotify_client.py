"""Bounded Spotify API requests, scope checks, persisted refresh, and safe diagnostics."""
from __future__ import annotations

import time
import urllib.parse

from .spotify_auth import PREFIX, SpotifyAuth, SpotifyAuthError, decode_response, http_transport


class SpotifyAPIError(RuntimeError):
    def __init__(self, status, *, retry_after=None, quota=False):
        self.status = status
        self.retry_after = retry_after
        self.quota = quota
        detail = {401: "authorization expired; reconnect", 403: "scope or app access restriction",
                  429: "developer quota exceeded" if quota else "rate limited"}.get(status, "request failed")
        super().__init__(f"Spotify HTTP {status}: {detail}" +
                         (f"; retry after {retry_after}s" if retry_after is not None else ""))


class SpotifyClient:
    def __init__(self, env, *, api_base="https://api.spotify.com/v1", transport=None,
                 auth=None, timeout=10, sleep=time.sleep, max_retries=2, max_retry_after_s=5, allowed_scopes=None):
        self.env = env
        self.auth = auth or SpotifyAuth()
        self.transport = transport
        self.api_base = api_base.rstrip("/")
        parsed = urllib.parse.urlsplit(self.api_base)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Spotify API base requires HTTPS without credentials, query, or fragment")
        self.origin = (parsed.scheme, parsed.netloc)
        self.timeout = timeout
        self.sleep = sleep
        self.max_retries = max_retries
        self.max_retry_after_s = max_retry_after_s
        self.allowed_scopes = set(allowed_scopes) if allowed_scopes is not None else None

    def credentials(self):
        return self.auth.credentials(self.env)

    def require_scopes(self, required, credentials=None, *, explicit=False):
        credentials = credentials or self.credentials()
        if self.allowed_scopes is not None and set(required) - self.allowed_scopes:
            raise SpotifyAuthError("operation disabled by Spotify scope configuration; reconnect if scopes change")
        if explicit and PREFIX + "SCOPES" not in credentials:
            raise SpotifyAuthError("Spotify permission metadata unavailable; reconnect")
        # Legacy manually supplied bearer tokens may not include scope metadata.
        if PREFIX + "SCOPES" in credentials:
            granted = set(credentials[PREFIX + "SCOPES"].split())
            missing = set(required) - granted
            if missing:
                raise SpotifyAuthError("missing Spotify scopes: " + ", ".join(sorted(missing)) + "; reconnect")

    def request(self, method, path, *, payload=None, required_scopes=(), explicit_scopes=False):
        """Reusable by domains; callers explicitly declare scopes for their API operation."""
        url = path if path.startswith("https://") else self.api_base + path
        p = urllib.parse.urlsplit(url)
        if (p.scheme, p.netloc) != self.origin or p.username or p.password or p.fragment:
            raise ValueError("Spotify pagination URL points to a different origin")
        if method not in ("GET", "POST", "PUT", "DELETE"):
            raise ValueError("unsupported Spotify HTTP method")
        if method != "GET" and not required_scopes:
            raise ValueError("Spotify write requests must declare required_scopes")
        import json
        body = json.dumps(payload).encode() if payload is not None else None
        credentials = self.credentials()
        self.require_scopes(required_scopes, credentials, explicit=explicit_scopes)
        refreshed = False
        for attempt in range(self.max_retries + 2):
            token = credentials[PREFIX + "ACCESS_TOKEN"]
            headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            try:
                if self.transport:
                    if body is not None:
                        response = self.transport(method, url, headers, self.timeout, body)
                    else:
                        response = self.transport(method, url, headers, self.timeout)
                else:
                    response = http_transport(method, url, headers, self.timeout, body)
            except Exception:
                raise OSError("Spotify request transport failed") from None
            status, response_headers, data = decode_response(response)
            if status == 401 and not refreshed:
                try:
                    credentials = self.auth.credentials(self.env, force_refresh=True, rejected_token=token)
                except SpotifyAuthError:
                    raise SpotifyAPIError(401) from None
                self.require_scopes(required_scopes, credentials, explicit=explicit_scopes)
                refreshed = True
                continue
            if status == 429:
                try:
                    retry_after = max(1, int(response_headers.get("retry-after", "60")))
                except ValueError:
                    retry_after = 60
                error = data.get("error", {}) if isinstance(data, dict) else {}
                reason = data.get("reason") if isinstance(data, dict) else None
                quota = reason == "QUOTA_EXCEEDED" or (isinstance(error, dict) and error.get("reason") == "QUOTA_EXCEEDED")
                if not quota and retry_after <= self.max_retry_after_s and attempt < self.max_retries:
                    self.sleep(retry_after)
                    continue
                raise SpotifyAPIError(status, retry_after=retry_after, quota=quota)
            if status in (200, 201):
                if not isinstance(data, dict):
                    raise SpotifyAPIError(502)
                return status, data
            if status in (202, 204):
                return status, {}
            raise SpotifyAPIError(status)
        raise SpotifyAPIError(401)

    def legacy_transport(self, method, url, headers, timeout):
        status, data = self.request(method, url)
        return status, data

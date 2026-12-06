"""Google Drive API v3 plugin provider.

Reads credentials strictly from environment variables (injected via ``omni-svc``):
    OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN    (required)
    OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN   (optional)
    OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID       (optional)
    OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET   (optional)
    OMNI_PLUGIN_GOOGLE_DRIVE_API_BASE        (optional; default https://www.googleapis.com/drive/v3)

Uses stdlib ``urllib.request`` with an injectable ``transport`` callable so tests run
100% offline with zero live credentials.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from ..contract import (
    AtmaCompatSpec,
    AuthSpec,
    HealthResult,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    StreamSpec,
    SyncResult,
    ensure_utc,
    format_utc,
)
from ..oauth2 import (
    OAUTH2_PROVIDERS,
    OAuth2AuthError,
    OAuth2ConfigError,
    OAuth2NetworkError,
    OAuth2RateLimitError,
    refresh_oauth2_token,
)

DEFAULT_API_BASE = "https://www.googleapis.com/drive/v3"
DEFAULT_TIMEOUT_S = 10.0
HEALTH_TIMEOUT_S = 5.0
DEFAULT_LOOKBACK_DAYS = 7
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
MAX_PAGES = 100
USER_AGENT = "omnikit-plugin-google-drive/1.0"

_FILE_FIELDS = (
    "id,name,mimeType,modifiedTime,createdTime,size,parents,trashed,webViewLink"
)
_FILES_LIST_FIELDS = f"nextPageToken,files({_FILE_FIELDS})"
_CHANGES_LIST_FIELDS = (
    f"nextPageToken,newStartPageToken,changes(changeType,time,removed,fileId,file({_FILE_FIELDS}))"
)
_ABOUT_FIELDS = "user(permissionId),storageQuota(usage,limit)"

TransportResponse = Union[
    Tuple[int, Union[bytes, str, Dict[str, Any]]],
    Tuple[int, Mapping[str, str], Union[bytes, str, Dict[str, Any]]],
]
HttpTransport = Callable[..., TransportResponse]


def _default_urllib_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    timeout: float,
    body: Optional[bytes] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **headers}
    req = urllib.request.Request(url, headers=req_headers, method=method, data=body)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or 200
            raw = resp.read()
            resp_headers = dict(resp.headers.items()) if resp.headers else {}
            return int(status), resp_headers, raw
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001
            body = b""
        resp_headers = dict(exc.headers.items()) if exc.headers else {}
        return int(exc.code), resp_headers, body


def _int_or_none(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _escape_drive_query_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _is_google_rate_limit_error(data: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(data, Mapping):
        return False
    err = data.get("error")
    if not isinstance(err, Mapping):
        return False
    errors = err.get("errors")
    if not isinstance(errors, list):
        return False
    for item in errors:
        if isinstance(item, Mapping):
            reason = str(item.get("reason") or "")
            if reason in ("rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"):
                return True
    return False


class GoogleDrivePlugin:
    """Google Drive API v3 provider emitting ``document_activity`` and ``file_change`` records."""

    ENV_ACCESS_TOKEN = "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN"
    ENV_REFRESH_TOKEN = "OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN"
    ENV_CLIENT_ID = "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID"
    ENV_CLIENT_SECRET = "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET"
    ENV_API_BASE = "OMNI_PLUGIN_GOOGLE_DRIVE_API_BASE"
    ENV_TOKEN_URL = "OMNI_PLUGIN_GOOGLE_DRIVE_TOKEN_URL"
    ENV_TOKEN_FILE = "OMNI_PLUGIN_GOOGLE_DRIVE_TOKEN_FILE"

    _MANIFEST = PluginManifest(
        id="google_drive",
        version="1.0.0",
        display_name="Google Drive",
        description=(
            "Google Drive API v3 connector pulling modified document metadata and "
            "incremental file change events."
        ),
        auth=AuthSpec(
            kind="oauth2",
            env_vars=(ENV_ACCESS_TOKEN,),
            optional_env_vars=(
                ENV_REFRESH_TOKEN,
                ENV_CLIENT_ID,
                ENV_CLIENT_SECRET,
                ENV_API_BASE,
                ENV_TOKEN_URL,
                ENV_TOKEN_FILE,
            ),
            refresh_supported=True,
            scopes=("https://www.googleapis.com/auth/drive.metadata.readonly",),
        ),
        streams=(
            StreamSpec(
                name="files",
                record_type="document_activity",
                description="Modified Google Drive files with metadata, folder parents, and links.",
            ),
            StreamSpec(
                name="changes",
                record_type="file_change",
                description="Incremental Google Drive change events tracked via Drive page tokens.",
            ),
        ),
        capabilities=("pull", "health_check"),
        default_schedule="every 1h",
        atma_compat=AtmaCompatSpec(
            compatible=True,
            dokim_sources=("google_drive",),
            signal_types=("document_activity",),
            suggested_subtrees=(
                "mental/reading-and-research",
                "mental/writing-and-communication",
            ),
        ),
    )

    def __init__(
        self,
        transport: Optional[HttpTransport] = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        token_file: Optional[str] = None,
    ) -> None:
        self._transport: HttpTransport = transport or _default_urllib_transport
        self._timeout_s = float(timeout_s)
        self._token_file_override: Optional[str] = token_file

    def _refresh_access_token(
        self,
        env: Mapping[str, str],
        *,
        stale_access_token: Optional[str] = None,
    ) -> str:
        return refresh_oauth2_token(
            OAUTH2_PROVIDERS["google_drive"],
            env,
            stale_access_token=stale_access_token,
            token_file_override=self._token_file_override,
            transport=self._transport,
            timeout_s=min(self._timeout_s, HEALTH_TIMEOUT_S),
        )

    def manifest(self) -> PluginManifest:
        return self._MANIFEST

    def _api_base(self, config: PluginConfig, env: Mapping[str, str]) -> str:
        raw = (
            str(env.get(self.ENV_API_BASE, "")).strip()
            or str(config.options.get("api_base_url", "")).strip()
            or DEFAULT_API_BASE
        )
        return raw.rstrip("/")

    def _request_json(
        self,
        url: str,
        *,
        token: str,
        timeout: float,
    ) -> Tuple[int, Optional[Dict[str, Any]], str]:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        resp = self._transport("GET", url, headers, timeout)
        if len(resp) == 2:
            status, body = resp
        elif len(resp) == 3:
            status, _resp_headers, body = resp
        else:
            raise RuntimeError(f"transport returned invalid tuple length {len(resp)}")

        if isinstance(body, dict):
            return int(status), body, ""
        if isinstance(body, bytes):
            text = body.decode("utf-8", errors="replace")
        else:
            text = str(body)
        if not text.strip():
            return int(status), None, ""
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return int(status), parsed, text
            return int(status), None, text
        except json.JSONDecodeError:
            return int(status), None, text

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        t0 = time.monotonic()
        token = str(env.get(self.ENV_ACCESS_TOKEN, "")).strip()
        if not token:
            if not str(env.get(self.ENV_REFRESH_TOKEN, "")).strip():
                return HealthResult(
                    ok=False,
                    status="auth_missing",
                    latency_ms=0,
                    detail=f"missing {self.ENV_ACCESS_TOKEN}",
                )
            try:
                token = self._refresh_access_token(env, stale_access_token=None)
            except OAuth2ConfigError:
                return HealthResult(
                    ok=False,
                    status="auth_missing",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail=f"missing {self.ENV_ACCESS_TOKEN}",
                )
            except OAuth2AuthError:
                return HealthResult(
                    ok=False,
                    status="auth_expired",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail="Google Drive refresh token rejected or expired",
                )
            except OAuth2RateLimitError:
                return HealthResult(
                    ok=False,
                    status="rate_limited",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail="HTTP 429: Google Drive token endpoint rate limit exceeded",
                )
            except OAuth2NetworkError as exc:
                return HealthResult(
                    ok=False,
                    status="unreachable",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail=str(exc),
                )
            except Exception as exc:  # noqa: BLE001
                return HealthResult(
                    ok=False,
                    status="error",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail=f"Google Drive token refresh error: {type(exc).__name__}",
                )

        query = urllib.parse.urlencode({"fields": _ABOUT_FIELDS}, safe="(),")
        url = f"{self._api_base(config, env)}/about?{query}"
        try:
            status, data, _text = self._request_json(
                url,
                token=token,
                timeout=min(self._timeout_s, HEALTH_TIMEOUT_S),
            )
            if status == 401 and str(env.get(self.ENV_REFRESH_TOKEN, "")).strip():
                try:
                    token = self._refresh_access_token(env, stale_access_token=token)
                    status, data, _text = self._request_json(
                        url,
                        token=token,
                        timeout=min(self._timeout_s, HEALTH_TIMEOUT_S),
                    )
                except OAuth2ConfigError:
                    pass
                except OAuth2AuthError:
                    return HealthResult(
                        ok=False,
                        status="auth_expired",
                        latency_ms=int((time.monotonic() - t0) * 1000),
                        detail="Google Drive refresh token rejected or expired",
                    )
                except OAuth2RateLimitError:
                    return HealthResult(
                        ok=False,
                        status="rate_limited",
                        latency_ms=int((time.monotonic() - t0) * 1000),
                        detail="HTTP 429: Google Drive token endpoint rate limit exceeded",
                    )
                except OAuth2NetworkError as exc:
                    return HealthResult(
                        ok=False,
                        status="unreachable",
                        latency_ms=int((time.monotonic() - t0) * 1000),
                        detail=str(exc),
                    )
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return HealthResult(
                ok=False,
                status="unreachable",
                latency_ms=latency_ms,
                detail=f"Google Drive API unreachable: {type(exc).__name__}",
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = int((time.monotonic() - t0) * 1000)
            return HealthResult(
                ok=False,
                status="error",
                latency_ms=latency_ms,
                detail=f"Google Drive health check error: {type(exc).__name__}",
            )

        latency_ms = int((time.monotonic() - t0) * 1000)
        if status == 200:
            if data is None:
                return HealthResult(
                    ok=False,
                    status="error",
                    latency_ms=latency_ms,
                    detail="Google Drive about response was not valid JSON",
                )
            user = data.get("user") if isinstance(data.get("user"), Mapping) else {}
            perm_id = user.get("permissionId")
            hint = f"perm:{perm_id}" if perm_id is not None and str(perm_id).strip() else None
            return HealthResult(
                ok=True,
                status="ok",
                latency_ms=latency_ms,
                detail="Google Drive API reachable and token valid",
                account_hint=hint,
            )
        if status == 401:
            return HealthResult(
                ok=False,
                status="auth_expired",
                latency_ms=latency_ms,
                detail="HTTP 401: access token rejected or expired",
            )
        if status == 403:
            if _is_google_rate_limit_error(data):
                return HealthResult(
                    ok=False,
                    status="rate_limited",
                    latency_ms=latency_ms,
                    detail="HTTP 403: Google Drive API rate limit exceeded",
                )
            return HealthResult(
                ok=False,
                status="auth_expired",
                latency_ms=latency_ms,
                detail="HTTP 403: access token rejected or insufficient scope",
            )
        if status == 429:
            return HealthResult(
                ok=False,
                status="rate_limited",
                latency_ms=latency_ms,
                detail="HTTP 429: Google Drive API rate limit exceeded",
            )
        return HealthResult(
            ok=False,
            status="error",
            latency_ms=latency_ms,
            detail=f"HTTP {status}: unexpected Google Drive API response",
        )

    def _build_files_query(
        self,
        *,
        start_dt: Optional[datetime],
        options: Mapping[str, Any],
    ) -> str:
        clauses: List[str] = []
        if start_dt is not None:
            clauses.append(f"modifiedTime > '{format_utc(start_dt)}'")

        folder_id_raw = options.get("folder_id")
        if folder_id_raw is not None:
            folder_id = str(folder_id_raw).strip()
            if folder_id:
                clauses.append(f"'{_escape_drive_query_value(folder_id)}' in parents")

        mime_types_raw = options.get("mime_types")
        if mime_types_raw is not None:
            if isinstance(mime_types_raw, str):
                mime_list = [m.strip() for m in mime_types_raw.split(",") if m.strip()]
            elif isinstance(mime_types_raw, (list, tuple, set)):
                mime_list = [str(m).strip() for m in mime_types_raw if str(m).strip()]
            else:
                raise ValueError("options.mime_types must be a list of MIME type strings")
            if len(mime_list) == 1:
                clauses.append(f"mimeType = '{_escape_drive_query_value(mime_list[0])}'")
            elif len(mime_list) > 1:
                parts = [f"mimeType = '{_escape_drive_query_value(m)}'" for m in mime_list]
                clauses.append("(" + " or ".join(parts) + ")")

        if options.get("exclude_trashed") is True or options.get("include_trashed") is False:
            clauses.append("trashed = false")

        return " and ".join(clauses)

    def _fetch_files(
        self,
        *,
        api_base: str,
        token: str,
        start_dt: Optional[datetime],
        options: Mapping[str, Any],
        page_size: int,
    ) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        next_token: Optional[str] = None
        seen_tokens: set[str] = set()
        query_expr = self._build_files_query(start_dt=start_dt, options=options)

        for _page in range(MAX_PAGES):
            params: Dict[str, str] = {
                "fields": _FILES_LIST_FIELDS,
                "pageSize": str(page_size),
                "orderBy": "modifiedTime asc",
            }
            if query_expr:
                params["q"] = query_expr
            if next_token:
                params["pageToken"] = next_token
            if options.get("include_shared_drives"):
                params["supportsAllDrives"] = "true"
                params["includeItemsFromAllDrives"] = "true"

            url = f"{api_base}/files?{urllib.parse.urlencode(params)}"
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            self._raise_for_status(status, data, "/files")

            items = data.get("files") if data else None
            if isinstance(items, list):
                collected.extend(item for item in items if isinstance(item, dict))

            raw_next = data.get("nextPageToken") if data else None
            if not raw_next:
                break
            next_str = str(raw_next)
            if next_str in seen_tokens:
                break
            seen_tokens.add(next_str)
            next_token = next_str

        return collected

    def _fetch_start_page_token(
        self,
        *,
        api_base: str,
        token: str,
        options: Mapping[str, Any],
    ) -> str:
        params: Dict[str, str] = {}
        if options.get("include_shared_drives"):
            params["supportsAllDrives"] = "true"
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{api_base}/changes/startPageToken{qs}"
        status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
        self._raise_for_status(status, data, "/changes/startPageToken")
        start_token = str((data or {}).get("startPageToken") or "").strip()
        if not start_token:
            raise RuntimeError("Google Drive /changes/startPageToken returned no startPageToken")
        return start_token

    def _fetch_changes(
        self,
        *,
        api_base: str,
        token: str,
        initial_page_token: Optional[str],
        options: Mapping[str, Any],
        page_size: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        page_token = (initial_page_token or "").strip()
        if not page_token:
            page_token = self._fetch_start_page_token(
                api_base=api_base,
                token=token,
                options=options,
            )

        collected: List[Dict[str, Any]] = []
        seen_tokens: set[str] = {page_token}
        new_start_token: Optional[str] = page_token

        for _page in range(MAX_PAGES):
            params: Dict[str, str] = {
                "pageToken": page_token,
                "pageSize": str(page_size),
                "fields": _CHANGES_LIST_FIELDS,
            }
            if options.get("include_shared_drives"):
                params["supportsAllDrives"] = "true"
                params["includeItemsFromAllDrives"] = "true"

            url = f"{api_base}/changes?{urllib.parse.urlencode(params)}"
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            self._raise_for_status(status, data, "/changes")

            items = data.get("changes") if data else None
            if isinstance(items, list):
                collected.extend(item for item in items if isinstance(item, dict))

            raw_new_start = data.get("newStartPageToken") if data else None
            if raw_new_start:
                new_start_token = str(raw_new_start)

            raw_next = data.get("nextPageToken") if data else None
            if not raw_next:
                break
            next_str = str(raw_next)
            if next_str in seen_tokens:
                break
            seen_tokens.add(next_str)
            page_token = next_str

        return collected, new_start_token

    def _raise_for_status(
        self,
        status: int,
        data: Optional[Dict[str, Any]],
        endpoint: str,
    ) -> None:
        if status == 401:
            raise PermissionError(
                f"Google Drive HTTP 401 on {endpoint}: token rejected or expired"
            )
        if status == 403:
            if _is_google_rate_limit_error(data):
                raise RuntimeError(f"Google Drive HTTP 403 on {endpoint}: rate limited")
            raise PermissionError(
                f"Google Drive HTTP 403 on {endpoint}: token rejected or insufficient scope"
            )
        if status == 429:
            raise RuntimeError(f"Google Drive HTTP 429 on {endpoint}: rate limited")
        if status != 200 or data is None:
            raise RuntimeError(f"Google Drive HTTP {status} on {endpoint}")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        started_at = datetime.now(timezone.utc)
        token = str(env.get(self.ENV_ACCESS_TOKEN, "")).strip()
        if not token and str(env.get(self.ENV_REFRESH_TOKEN, "")).strip():
            try:
                token = self._refresh_access_token(env, stale_access_token=None)
            except Exception as exc:  # noqa: BLE001
                return SyncResult(
                    plugin_id="google_drive",
                    ok=False,
                    errors=[str(exc)],
                    started_at=started_at,
                    ended_at=datetime.now(timezone.utc),
                )
        if not token:
            return SyncResult(
                plugin_id="google_drive",
                ok=False,
                errors=[f"missing {self.ENV_ACCESS_TOKEN}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        valid_streams = set(self._MANIFEST.stream_names())
        requested_streams = (
            tuple(config.streams) if config.streams else self._MANIFEST.default_streams()
        )
        unknown = [s for s in requested_streams if s not in valid_streams]
        if unknown:
            return SyncResult(
                plugin_id="google_drive",
                ok=False,
                errors=[f"unknown Google Drive stream(s): {', '.join(unknown)}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        effective_cursor = dict(cursor if cursor is not None else config.cursor)
        if since is not None:
            start_dt: Optional[datetime] = ensure_utc(since)
        elif effective_cursor.get("last_sync_at"):
            start_dt = ensure_utc(effective_cursor["last_sync_at"])
        else:
            lookback_days = int(config.options.get("lookback_days", DEFAULT_LOOKBACK_DAYS))
            start_dt = started_at - timedelta(days=max(1, lookback_days))

        raw_page_size = config.options.get(
            "page_size",
            config.options.get("page_limit", DEFAULT_PAGE_SIZE),
        )
        page_size = min(max(1, int(raw_page_size)), MAX_PAGE_SIZE)
        api_base = self._api_base(config, env)

        raw_files: List[Dict[str, Any]] = []
        raw_changes: List[Dict[str, Any]] = []
        next_changes_token: Optional[str] = (
            str(effective_cursor["changes_page_token"]).strip()
            if effective_cursor.get("changes_page_token")
            else None
        )
        errors: List[str] = []

        refreshed_once = False

        def _with_refresh(fn):
            nonlocal token, refreshed_once
            try:
                return fn(token)
            except PermissionError:
                if refreshed_once or not str(env.get(self.ENV_REFRESH_TOKEN, "")).strip():
                    raise
                token = self._refresh_access_token(env, stale_access_token=token)
                refreshed_once = True
                return fn(token)

        if "files" in requested_streams:
            try:
                raw_files = _with_refresh(
                    lambda tok: self._fetch_files(
                        api_base=api_base,
                        token=tok,
                        start_dt=start_dt,
                        options=config.options,
                        page_size=page_size,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"files: {exc}")

        if "changes" in requested_streams:
            initial_token = next_changes_token or (
                str(config.options.get("changes_start_page", "")).strip() or None
            )
            try:
                raw_changes, next_changes_token = _with_refresh(
                    lambda tok: self._fetch_changes(
                        api_base=api_base,
                        token=tok,
                        initial_page_token=initial_token,
                        options=config.options,
                        page_size=page_size,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"changes: {exc}")

        if errors:
            return SyncResult(
                plugin_id="google_drive",
                ok=False,
                errors=errors,
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        records: List[PluginRecord] = []
        counts: Dict[str, int] = {s: 0 for s in requested_streams}

        if "files" in requested_streams:
            for item in raw_files:
                rec = self._normalize_file(item)
                if rec is not None:
                    records.append(rec)
                    counts["files"] += 1

        if "changes" in requested_streams:
            for item in raw_changes:
                rec = self._normalize_change(item)
                if rec is not None:
                    records.append(rec)
                    counts["changes"] += 1

        ended_at = datetime.now(timezone.utc)
        next_cursor: Dict[str, Any] = {"streams": dict(counts)}
        if records:
            next_cursor["last_sync_at"] = format_utc(max(r.observed_at for r in records))
        elif effective_cursor.get("last_sync_at"):
            next_cursor["last_sync_at"] = format_utc(ensure_utc(effective_cursor["last_sync_at"]))
        if next_changes_token:
            next_cursor["changes_page_token"] = next_changes_token

        return SyncResult(
            plugin_id="google_drive",
            ok=True,
            records=records,
            next_cursor=next_cursor,
            counts=counts,
            errors=[],
            started_at=started_at,
            ended_at=ended_at,
        )

    def _normalize_file(self, item: Dict[str, Any]) -> Optional[PluginRecord]:
        file_id = item.get("id")
        modified_raw = item.get("modifiedTime")
        created_raw = item.get("createdTime")
        if not file_id or (not modified_raw and not created_raw):
            return None

        modified_dt = ensure_utc(modified_raw) if modified_raw else None
        created_dt = ensure_utc(created_raw) if created_raw else None
        observed_dt = modified_dt or created_dt
        assert observed_dt is not None

        raw_parents = item.get("parents")
        parents = [str(p) for p in raw_parents] if isinstance(raw_parents, list) else []
        web_link = item.get("webViewLink")

        normalized: Dict[str, Any] = {
            "name": str(item.get("name") or ""),
            "mime_type": str(item.get("mimeType") or ""),
            "modified_time": format_utc(modified_dt) if modified_dt is not None else None,
            "created_time": format_utc(created_dt) if created_dt is not None else None,
            "size_bytes": _int_or_none(item.get("size")),
            "parents": parents,
            "trashed": bool(item.get("trashed", False)),
            "web_view_link": str(web_link) if web_link else None,
        }
        return PluginRecord(
            plugin_id="google_drive",
            stream="files",
            external_id=f"file:{file_id}",
            record_type="document_activity",
            observed_at=observed_dt,
            ended_at=None,
            normalized=normalized,
            raw=item,
        )

    def _normalize_change(self, item: Dict[str, Any]) -> Optional[PluginRecord]:
        file_obj = item.get("file") if isinstance(item.get("file"), Mapping) else {}
        file_id = item.get("fileId") or file_obj.get("id")
        time_raw = item.get("time") or file_obj.get("modifiedTime") or file_obj.get("createdTime")
        if not file_id or not time_raw:
            return None

        change_dt = ensure_utc(time_raw)
        modified_raw = file_obj.get("modifiedTime")
        modified_dt = ensure_utc(modified_raw) if modified_raw else None
        raw_parents = file_obj.get("parents")
        parents = [str(p) for p in raw_parents] if isinstance(raw_parents, list) else []
        web_link = file_obj.get("webViewLink")

        normalized: Dict[str, Any] = {
            "file_id": str(file_id),
            "change_type": str(item.get("changeType") or "file"),
            "removed": bool(item.get("removed", False)),
            "time": format_utc(change_dt),
            "name": str(file_obj["name"]) if file_obj.get("name") is not None else None,
            "mime_type": str(file_obj["mimeType"]) if file_obj.get("mimeType") is not None else None,
            "modified_time": format_utc(modified_dt) if modified_dt is not None else None,
            "size_bytes": _int_or_none(file_obj.get("size")),
            "parents": parents,
            "trashed": bool(file_obj.get("trashed", False)),
            "web_view_link": str(web_link) if web_link else None,
        }
        return PluginRecord(
            plugin_id="google_drive",
            stream="changes",
            external_id=f"change:{file_id}:{format_utc(change_dt)}",
            record_type="file_change",
            observed_at=change_dt,
            ended_at=None,
            normalized=normalized,
            raw=item,
        )

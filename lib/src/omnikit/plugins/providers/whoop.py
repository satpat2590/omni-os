"""WHOOP Developer API v2 plugin provider.

Reads credentials strictly from environment variables (injected via ``omni-svc``):
    OMNI_PLUGIN_WHOOP_ACCESS_TOKEN    (required)
    OMNI_PLUGIN_WHOOP_REFRESH_TOKEN   (optional)
    OMNI_PLUGIN_WHOOP_CLIENT_ID       (optional)
    OMNI_PLUGIN_WHOOP_CLIENT_SECRET   (optional)
    OMNI_PLUGIN_WHOOP_API_BASE        (optional; default https://api.prod.whoop.com/developer)
    OMNI_PLUGIN_WHOOP_TOKEN_URL       (optional; default https://api.prod.whoop.com/oauth/oauth2/token)
    OMNI_PLUGIN_WHOOP_TOKEN_FILE      (optional; env file to write refreshed tokens back into)

On a 401/403 the plugin performs a single OAuth2 ``refresh_token`` exchange (``POST
{token_url}``, ``application/x-www-form-urlencoded``) using the refresh token + client
credentials, then retries once. The rotated ``access_token``/``refresh_token`` pair is written
back into the credential env file that supplied it (``$OMNI_ENV_DIR/*.env`` via ``omni-svc``, or
the explicit ``OMNI_PLUGIN_WHOOP_TOKEN_FILE``), so later scheduled runs stay authenticated. A
refresh is only attempted when a writable token file is resolvable, so WHOOP's token rotation is
never stranded in memory.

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

API_VERSION = "v2"
DEFAULT_API_BASE = "https://api.prod.whoop.com/developer"
DEFAULT_TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
TOKEN_SCOPE = "offline"
DEFAULT_TIMEOUT_S = 10.0
HEALTH_TIMEOUT_S = 5.0
DEFAULT_LOOKBACK_DAYS = 7
DEFAULT_OVERLAP_HOURS = 24
DEFAULT_PAGE_LIMIT = 25
MAX_PAGE_LIMIT = 25  # WHOOP collection endpoints reject limit > 25
MAX_PAGES = 100
USER_AGENT = "omnikit-plugin-whoop/1.3"

# WHOOP Developer API v2 collection endpoints. v1 was retired; its workout/recovery paths 404.
API_ENDPOINTS: Dict[str, str] = {
    "profile": "/v2/user/profile/basic",
    "workouts": "/v2/activity/workout",
    "cycles": "/v2/cycle",
    "recovery": "/v2/recovery",
    "sleep": "/v2/activity/sleep",
}

# Subset of WHOOP v2 sport_id -> canonical snake_case name. Unknown IDs fall back to sport_<id>.
# v2 always returns ``sport_name`` on a workout, so this is only a fallback for partial payloads.
SPORT_MAP: Dict[int, str] = {
    -1: "activity",
    0: "running",
    1: "cycling",
    16: "baseball",
    17: "basketball",
    18: "rowing",
    22: "golf",
    24: "ice_hockey",
    33: "swimming",
    34: "tennis",
    42: "dance",
    43: "pilates",
    44: "yoga",
    45: "weightlifting",
    47: "cross_country_skiing",
    48: "functional_fitness",
    49: "duathlon",
    51: "gymnastics",
    52: "hiking_rucking",
    55: "kayaking",
    56: "martial_arts",
    57: "mountain_biking",
    59: "powerlifting",
    60: "rock_climbing",
    61: "paddleboarding",
    62: "triathlon",
    63: "walking",
    70: "meditation",
    71: "other",
    73: "diving",
    82: "ultimate",
    83: "climber",
    84: "jumping_rope",
    88: "ice_bath",
    96: "hiit",
    97: "spin",
    121: "massage_therapy",
    123: "strength_trainer",
    126: "assault_bike",
    128: "stretching",
    233: "sauna",
}

TransportResponse = Union[
    Tuple[int, Union[bytes, str, Dict[str, Any]]],
    Tuple[int, Mapping[str, str], Union[bytes, str, Dict[str, Any]]],
]
# ``body`` is an optional 5th positional argument used only for the OAuth2 refresh POST.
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


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def _milli_to_min(value: Any) -> Optional[float]:
    millis = _num(value)
    if millis is None:
        return None
    return round(millis / 60_000.0, 2)


def _clamp_page_limit(limit: Any) -> int:
    try:
        parsed = int(limit)
    except (TypeError, ValueError):
        parsed = DEFAULT_PAGE_LIMIT
    return max(1, min(parsed, MAX_PAGE_LIMIT))


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_zones(zone_duration: Any) -> Tuple[Dict[str, int], Optional[float]]:
    """Extract zone durations in milliseconds and compute elevated minutes (zones 2..5).

    Accepts the v2 workout field ``score.zone_durations`` (or the legacy v1
    ``score.zone_duration``); both use the same ``zone_*_milli`` keys.
    """
    if not isinstance(zone_duration, Mapping) or not zone_duration:
        return {}, None
    mapping = (
        ("zone_zero_milli", "zone_0"),
        ("zone_one_milli", "zone_1"),
        ("zone_two_milli", "zone_2"),
        ("zone_three_milli", "zone_3"),
        ("zone_four_milli", "zone_4"),
        ("zone_five_milli", "zone_5"),
    )
    zones: Dict[str, int] = {}
    for src_key, dst_key in mapping:
        val = zone_duration.get(src_key)
        if val is None:
            val = zone_duration.get(dst_key)
        if val is not None and not isinstance(val, bool):
            try:
                zones[dst_key] = int(val)
            except (TypeError, ValueError):
                pass
    if not zones:
        return {}, None
    elevated_ms = sum(zones.get(k, 0) for k in ("zone_2", "zone_3", "zone_4", "zone_5"))
    return zones, round(elevated_ms / 60_000.0, 2)


class WhoopPlugin:
    """WHOOP API v2 provider emitting canonical ``workout``, ``daily_hr``, ``recovery``, and ``sleep`` records."""

    ENV_ACCESS_TOKEN = "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN"
    ENV_REFRESH_TOKEN = "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN"
    ENV_CLIENT_ID = "OMNI_PLUGIN_WHOOP_CLIENT_ID"
    ENV_CLIENT_SECRET = "OMNI_PLUGIN_WHOOP_CLIENT_SECRET"
    ENV_API_BASE = "OMNI_PLUGIN_WHOOP_API_BASE"
    ENV_TOKEN_URL = "OMNI_PLUGIN_WHOOP_TOKEN_URL"
    ENV_TOKEN_FILE = "OMNI_PLUGIN_WHOOP_TOKEN_FILE"

    _MANIFEST = PluginManifest(
        id="whoop",
        version="1.3.0",
        display_name="WHOOP",
        description=(
            "WHOOP Developer API v2 connector pulling logged workouts, physiological daily "
            "cycles (heart rate + resting HR delta), recovery telemetry, and sleep."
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
            scopes=("read:profile", "read:workout", "read:cycles", "read:recovery", "read:sleep"),
        ),
        streams=(
            StreamSpec(
                name="workouts",
                record_type="workout",
                description="Logged WHOOP workouts with duration, strain, HR, and HR zones.",
            ),
            StreamSpec(
                name="cycles",
                record_type="daily_hr",
                description="Daily physiological cycles joined with recovery for resting HR delta.",
            ),
            StreamSpec(
                name="recovery",
                record_type="recovery",
                description="Daily recovery score, resting HR, HRV (RMSSD), and SpO2.",
            ),
            StreamSpec(
                name="sleep",
                record_type="sleep",
                description=(
                    "WHOOP sleep sessions with duration, performance, efficiency, "
                    "stage minutes, and respiratory rate."
                ),
            ),
        ),
        capabilities=("pull", "health_check"),
        default_schedule="every 30m",
        atma_compat=AtmaCompatSpec(
            compatible=True,
            dokim_sources=("whoop",),
            signal_types=("workout", "daily_hr", "recovery", "sleep"),
            suggested_subtrees=("physical", "physical/movement", "physical/sleep-and-recovery"),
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
        # Optional token-file override for tests/embedding; production resolves it from env.
        self._token_file_override: Optional[str] = token_file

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
        token: Optional[str] = None,
        timeout: float,
        method: str = "GET",
        body: Optional[bytes] = None,
    ) -> Tuple[int, Optional[Dict[str, Any]], str]:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if body is not None:
            resp = self._transport(method, url, headers, timeout, body)
        else:
            resp = self._transport(method, url, headers, timeout)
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

    def _refresh_access_token(
        self,
        env: Mapping[str, str],
        *,
        stale_access_token: Optional[str] = None,
    ) -> str:
        """Refresh the WHOOP access token via shared ``omnikit.plugins.oauth2``."""
        return refresh_oauth2_token(
            OAUTH2_PROVIDERS["whoop"],
            env,
            stale_access_token=stale_access_token,
            token_file_override=self._token_file_override,
            transport=self._transport,
            timeout_s=min(self._timeout_s, HEALTH_TIMEOUT_S),
        )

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
                    detail="WHOOP refresh token rejected or expired",
                )
            except OAuth2RateLimitError:
                return HealthResult(
                    ok=False,
                    status="rate_limited",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail="HTTP 429: WHOOP token endpoint rate limit exceeded",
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
                    detail=f"WHOOP token refresh error: {type(exc).__name__}",
                )

        url = f"{self._api_base(config, env)}{API_ENDPOINTS['profile']}"

        def _profile_status(access_token: str) -> Tuple[int, Optional[Dict[str, Any]]]:
            return self._request_json(
                url,
                token=access_token,
                timeout=min(self._timeout_s, HEALTH_TIMEOUT_S),
            )[:2]

        try:
            status, data = _profile_status(token)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return HealthResult(
                ok=False,
                status="unreachable",
                latency_ms=latency_ms,
                detail=f"WHOOP API unreachable: {type(exc).__name__}",
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = int((time.monotonic() - t0) * 1000)
            return HealthResult(
                ok=False,
                status="error",
                latency_ms=latency_ms,
                detail=f"WHOOP health check error: {type(exc).__name__}",
            )

        if status in (401, 403):
            try:
                new_access = self._refresh_access_token(env, stale_access_token=token)
                status, data = _profile_status(new_access)
            except (OAuth2NetworkError, urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                latency_ms = int((time.monotonic() - t0) * 1000)
                return HealthResult(
                    ok=False,
                    status="unreachable",
                    latency_ms=latency_ms,
                    detail="WHOOP API unreachable during token refresh",
                )
            except OAuth2RateLimitError:
                latency_ms = int((time.monotonic() - t0) * 1000)
                return HealthResult(
                    ok=False,
                    status="rate_limited",
                    latency_ms=latency_ms,
                    detail="HTTP 429: WHOOP token endpoint rate limit exceeded",
                )
            except Exception:  # noqa: BLE001
                # Missing refresh credentials or WHOOP rejected the refresh: keep the original
                # auth_expired classification below and never leak token values.
                pass

        latency_ms = int((time.monotonic() - t0) * 1000)
        if status == 200:
            if data is None:
                return HealthResult(
                    ok=False,
                    status="error",
                    latency_ms=latency_ms,
                    detail="WHOOP profile response was not valid JSON",
                )
            user_id = data.get("user_id")
            hint = f"user:{user_id}" if user_id is not None else None
            return HealthResult(
                ok=True,
                status="ok",
                latency_ms=latency_ms,
                detail="WHOOP API reachable and token valid",
                account_hint=hint,
            )
        if status in (401, 403):
            return HealthResult(
                ok=False,
                status="auth_expired",
                latency_ms=latency_ms,
                detail=f"HTTP {status}: access token rejected or expired",
            )
        if status == 429:
            return HealthResult(
                ok=False,
                status="rate_limited",
                latency_ms=latency_ms,
                detail="HTTP 429: WHOOP API rate limit exceeded",
            )
        return HealthResult(
            ok=False,
            status="error",
            latency_ms=latency_ms,
            detail=f"HTTP {status}: unexpected WHOOP API response",
        )

    def _fetch_paginated(
        self,
        endpoint: str,
        *,
        api_base: str,
        token: str,
        start: Optional[datetime],
        limit: int,
    ) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        next_token: Optional[str] = None
        offset = 0
        seen_cursors: set[str] = set()
        page_limit = _clamp_page_limit(limit)

        for _page in range(MAX_PAGES):
            params: Dict[str, str] = {"limit": str(page_limit)}
            if start is not None:
                params["start"] = format_utc(start)
            if next_token:
                params["nextToken"] = next_token
            elif offset:
                params["offset"] = str(offset)
            url = f"{api_base}{endpoint}?{urllib.parse.urlencode(params)}"
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            if status in (401, 403):
                raise PermissionError(f"WHOOP HTTP {status} on {endpoint}: token rejected or expired")
            if status == 429:
                raise RuntimeError(f"WHOOP HTTP 429 on {endpoint}: rate limited")
            if status != 200 or data is None:
                raise RuntimeError(f"WHOOP HTTP {status} on {endpoint}")

            page_records = data.get("records")
            page_items: List[Dict[str, Any]] = []
            if isinstance(page_records, list):
                page_items = [item for item in page_records if isinstance(item, dict)]
                collected.extend(page_items)

            raw_next = data.get("next_token") or data.get("nextToken")
            if raw_next:
                next_str = str(raw_next)
                if next_str in seen_cursors:
                    break
                seen_cursors.add(next_str)
                next_token = next_str
                continue

            next_token = None
            raw_next_offset = data.get("next_offset")
            if raw_next_offset is None:
                raw_next_offset = data.get("nextOffset")
            parsed_next_offset = _as_int(raw_next_offset)
            if parsed_next_offset is None:
                break
            if parsed_next_offset <= offset:
                break
            marker = f"offset:{parsed_next_offset}"
            if marker in seen_cursors:
                break
            seen_cursors.add(marker)
            offset = parsed_next_offset

        return collected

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
        if not token:
            if str(env.get(self.ENV_REFRESH_TOKEN, "")).strip():
                try:
                    token = self._refresh_access_token(env, stale_access_token=None)
                except Exception as exc:  # noqa: BLE001
                    return SyncResult(
                        plugin_id="whoop",
                        ok=False,
                        errors=[f"missing {self.ENV_ACCESS_TOKEN}; token refresh failed: {exc}"],
                        started_at=started_at,
                        ended_at=datetime.now(timezone.utc),
                    )
            else:
                return SyncResult(
                    plugin_id="whoop",
                    ok=False,
                    errors=[f"missing {self.ENV_ACCESS_TOKEN}"],
                    started_at=started_at,
                    ended_at=datetime.now(timezone.utc),
                )

        valid_streams = set(self._MANIFEST.stream_names())
        requested_streams = tuple(config.streams) if config.streams else self._MANIFEST.default_streams()
        unknown = [s for s in requested_streams if s not in valid_streams]
        if unknown:
            return SyncResult(
                plugin_id="whoop",
                ok=False,
                errors=[f"unknown WHOOP stream(s): {', '.join(unknown)}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        effective_cursor = dict(cursor if cursor is not None else config.cursor)
        overlap_hours = max(0.0, float(config.options.get("overlap_hours", DEFAULT_OVERLAP_HOURS)))
        raw_stream_cursors = effective_cursor.get("stream_cursors")
        prior_stream_cursors: Dict[str, Any] = (
            dict(raw_stream_cursors) if isinstance(raw_stream_cursors, Mapping) else {}
        )
        prior_pending_since = effective_cursor.get("pending_since")
        lookback_days = int(config.options.get("lookback_days", DEFAULT_LOOKBACK_DAYS))

        def _stream_start(stream_name: str) -> datetime:
            if since is not None:
                return ensure_utc(since)
            raw_cursor = prior_stream_cursors.get(stream_name) or effective_cursor.get("last_sync_at")
            if raw_cursor:
                base_dt = ensure_utc(raw_cursor) - timedelta(hours=overlap_hours)
            else:
                base_dt = started_at - timedelta(days=max(1, lookback_days))
            if prior_pending_since:
                pending_dt = ensure_utc(prior_pending_since)
                if pending_dt < base_dt:
                    base_dt = pending_dt
            return base_dt

        limit = int(config.options.get("page_limit", DEFAULT_PAGE_LIMIT))
        api_base = self._api_base(config, env)

        raw_workouts: List[Dict[str, Any]] = []
        raw_cycles: List[Dict[str, Any]] = []
        raw_recoveries: List[Dict[str, Any]] = []
        errors: List[str] = []

        def fetch_all(
            access_token: str,
        ) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str], bool]:
            fetched: Dict[str, List[Dict[str, Any]]] = {}
            loop_errors: List[str] = []
            auth_failed = False
            for stream_name in requested_streams:
                try:
                    fetched[stream_name] = self._fetch_paginated(
                        API_ENDPOINTS[stream_name],
                        api_base=api_base,
                        token=access_token,
                        start=_stream_start(stream_name),
                        limit=limit,
                    )
                except PermissionError as exc:
                    auth_failed = True
                    loop_errors.append(f"{stream_name}: {exc}")
                except Exception as exc:  # noqa: BLE001
                    loop_errors.append(f"{stream_name}: {exc}")
            return fetched, loop_errors, auth_failed

        fetched_raw, errors, auth_failed = fetch_all(token)

        if auth_failed:
            try:
                new_access = self._refresh_access_token(env, stale_access_token=token)
                fetched_raw, errors, _ = fetch_all(new_access)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"token refresh failed: {exc}")

        if errors:
            return SyncResult(
                plugin_id="whoop",
                ok=False,
                errors=errors,
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        raw_workouts = fetched_raw.get("workouts", [])
        raw_cycles = fetched_raw.get("cycles", [])
        raw_recoveries = fetched_raw.get("recovery", [])

        # Index recoveries and cycles by cycle_id so cycles can join resting_hr_bpm -> hr_delta_bpm.
        recovery_by_cycle: Dict[str, Dict[str, Any]] = {}
        for item in raw_recoveries:
            cid = item.get("cycle_id")
            if cid is not None:
                recovery_by_cycle[str(cid)] = item

        cycle_by_id: Dict[str, Dict[str, Any]] = {}
        for item in raw_cycles:
            cid = item.get("id")
            if cid is not None:
                cycle_by_id[str(cid)] = item

        records: List[PluginRecord] = []
        counts: Dict[str, int] = {s: 0 for s in requested_streams}

        if "workouts" in requested_streams:
            for item in raw_workouts:
                rec = self._normalize_workout(item)
                if rec is not None:
                    records.append(rec)
                    counts["workouts"] += 1

        if "cycles" in requested_streams:
            for item in raw_cycles:
                cid = str(item.get("id")) if item.get("id") is not None else ""
                rec = self._normalize_cycle(item, recovery_by_cycle.get(cid))
                if rec is not None:
                    records.append(rec)
                    counts["cycles"] += 1

        if "recovery" in requested_streams:
            for item in raw_recoveries:
                cid = str(item.get("cycle_id")) if item.get("cycle_id") is not None else ""
                rec = self._normalize_recovery(item, cycle_by_id.get(cid))
                if rec is not None:
                    records.append(rec)
                    counts["recovery"] += 1

        if "sleep" in requested_streams:
            for item in fetched_raw.get("sleep", []):
                rec = self._normalize_sleep(item)
                if rec is not None:
                    records.append(rec)
                    counts["sleep"] += 1

        ended_at = datetime.now(timezone.utc)
        next_stream_cursors: Dict[str, str] = {
            str(k): format_utc(ensure_utc(v))
            for k, v in prior_stream_cursors.items()
            if v
        }
        for stream_name in requested_streams:
            stream_obs = [r.observed_at for r in records if r.stream == stream_name]
            if not stream_obs:
                continue
            stream_max = max(stream_obs)
            if stream_name in next_stream_cursors:
                stream_max = max(stream_max, ensure_utc(next_stream_cursors[stream_name]))
            next_stream_cursors[stream_name] = format_utc(stream_max)

        next_cursor: Dict[str, Any] = {"streams": dict(counts)}
        if next_stream_cursors:
            next_cursor["stream_cursors"] = next_stream_cursors

        if records:
            overall_max = max(r.observed_at for r in records)
            if effective_cursor.get("last_sync_at"):
                overall_max = max(overall_max, ensure_utc(effective_cursor["last_sync_at"]))
            next_cursor["last_sync_at"] = format_utc(overall_max)
        elif effective_cursor.get("last_sync_at"):
            next_cursor["last_sync_at"] = format_utc(ensure_utc(effective_cursor["last_sync_at"]))

        pending_times = [
            r.observed_at
            for r in records
            if isinstance(r.raw, Mapping)
            and str(r.raw.get("score_state") or "").upper() == "PENDING_SCORE"
        ]
        if pending_times:
            next_cursor["pending_since"] = format_utc(min(pending_times))

        return SyncResult(
            plugin_id="whoop",
            ok=True,
            records=records,
            next_cursor=next_cursor,
            counts=counts,
            errors=[],
            started_at=started_at,
            ended_at=ended_at,
        )

    def _normalize_workout(self, item: Dict[str, Any]) -> Optional[PluginRecord]:
        wid = item.get("id")
        start_raw = item.get("start")
        if wid is None or not start_raw:
            return None
        start_dt = ensure_utc(start_raw)
        end_dt = ensure_utc(item["end"]) if item.get("end") else None
        duration_min = (
            round(max(0.0, (end_dt - start_dt).total_seconds()) / 60.0, 2)
            if end_dt is not None
            else None
        )
        score = item.get("score") if isinstance(item.get("score"), Mapping) else {}
        sport_id = item.get("sport_id")
        sport_name = item.get("sport_name")
        if not sport_name and isinstance(sport_id, int):
            sport_name = SPORT_MAP.get(sport_id, f"sport_{sport_id}")
        elif not sport_name:
            sport_name = "unknown"

        zone_source = score.get("zone_durations")
        if zone_source is None:
            zone_source = score.get("zone_duration")  # legacy v1 payloads
        zones, elevated_minutes = _normalize_zones(zone_source)
        normalized: Dict[str, Any] = {
            "duration_min": duration_min,
            "strain": _num(score.get("strain")),
            "sport_id": sport_id,
            "sport": str(sport_name),
            "avg_hr_bpm": _num(score.get("average_heart_rate")),
            "max_hr_bpm": _num(score.get("max_heart_rate")),
            "kilojoules": _num(score.get("kilojoule")),
            "zone_duration_ms": zones,
            "elevated_minutes": elevated_minutes,
        }
        if item.get("score_state") is not None:
            normalized["score_state"] = str(item["score_state"])
        return PluginRecord(
            plugin_id="whoop",
            stream="workouts",
            external_id=f"workout:{wid}",
            record_type="workout",
            observed_at=start_dt,
            ended_at=end_dt,
            normalized=normalized,
            raw=item,
        )

    def _normalize_cycle(
        self,
        item: Dict[str, Any],
        matching_recovery: Optional[Dict[str, Any]],
    ) -> Optional[PluginRecord]:
        cid = item.get("id")
        start_raw = item.get("start")
        if cid is None or not start_raw:
            return None
        start_dt = ensure_utc(start_raw)
        end_dt = ensure_utc(item["end"]) if item.get("end") else None
        score = item.get("score") if isinstance(item.get("score"), Mapping) else {}

        avg_hr = _num(score.get("average_heart_rate"))
        max_hr = _num(score.get("max_heart_rate"))
        resting_hr: Optional[float] = None
        if matching_recovery and isinstance(matching_recovery.get("score"), Mapping):
            resting_hr = _num(matching_recovery["score"].get("resting_heart_rate"))

        hr_delta: Optional[float] = None
        if max_hr is not None and resting_hr is not None:
            hr_delta = round(max_hr - resting_hr, 2)

        normalized: Dict[str, Any] = {
            "cycle_id": cid,
            "avg_hr_bpm": avg_hr,
            "max_hr_bpm": max_hr,
            "resting_hr_bpm": resting_hr,
            "hr_delta_bpm": hr_delta,
            "strain": _num(score.get("strain")),
            "kilojoules": _num(score.get("kilojoule")),
            "elevated_minutes": None,
        }
        return PluginRecord(
            plugin_id="whoop",
            stream="cycles",
            external_id=f"cycle:{cid}",
            record_type="daily_hr",
            observed_at=start_dt,
            ended_at=end_dt,
            normalized=normalized,
            raw=item,
        )

    def _normalize_recovery(
        self,
        item: Dict[str, Any],
        matching_cycle: Optional[Dict[str, Any]],
    ) -> Optional[PluginRecord]:
        cid = item.get("cycle_id")
        if cid is None:
            return None
        obs_raw = (
            item.get("created_at")
            or item.get("updated_at")
            or (matching_cycle.get("start") if matching_cycle else None)
        )
        if not obs_raw:
            return None
        obs_dt = ensure_utc(obs_raw)
        score = item.get("score") if isinstance(item.get("score"), Mapping) else {}
        normalized: Dict[str, Any] = {
            "cycle_id": cid,
            "recovery_score": _num(score.get("recovery_score")),
            "resting_hr_bpm": _num(score.get("resting_heart_rate")),
            "hrv_rmssd_milli": _num(score.get("hrv_rmssd_milli")),
            "spo2_percentage": _num(score.get("spo2_percentage")),
        }
        return PluginRecord(
            plugin_id="whoop",
            stream="recovery",
            external_id=f"recovery:{cid}",
            record_type="recovery",
            observed_at=obs_dt,
            ended_at=None,
            normalized=normalized,
            raw=item,
        )

    def _normalize_sleep(self, item: Dict[str, Any]) -> Optional[PluginRecord]:
        sid = item.get("id")
        start_raw = item.get("start")
        if sid is None or not start_raw:
            return None
        start_dt = ensure_utc(start_raw)
        end_dt = ensure_utc(item["end"]) if item.get("end") else None
        duration_min = (
            round(max(0.0, (end_dt - start_dt).total_seconds()) / 60.0, 2)
            if end_dt is not None
            else None
        )
        score = item.get("score") if isinstance(item.get("score"), Mapping) else {}
        stages = score.get("stage_summary") if isinstance(score.get("stage_summary"), Mapping) else {}
        in_bed_min = _milli_to_min(stages.get("total_in_bed_time_milli"))
        awake_min = _milli_to_min(stages.get("total_awake_time_milli"))
        light_min = _milli_to_min(stages.get("total_light_sleep_time_milli"))
        slow_wave_min = _milli_to_min(stages.get("total_slow_wave_sleep_time_milli"))
        rem_min = _milli_to_min(stages.get("total_rem_sleep_time_milli"))
        asleep_min: Optional[float] = None
        stage_parts = [v for v in (light_min, slow_wave_min, rem_min) if v is not None]
        if stage_parts:
            asleep_min = round(sum(stage_parts), 2)
        elif in_bed_min is not None and awake_min is not None:
            asleep_min = round(max(0.0, in_bed_min - awake_min), 2)

        normalized: Dict[str, Any] = {
            "cycle_id": item.get("cycle_id"),
            "nap": bool(item.get("nap")) if item.get("nap") is not None else False,
            "duration_min": duration_min,
            "asleep_min": asleep_min,
            "in_bed_min": in_bed_min,
            "awake_min": awake_min,
            "light_sleep_min": light_min,
            "slow_wave_sleep_min": slow_wave_min,
            "rem_sleep_min": rem_min,
            "sleep_cycle_count": _as_int(stages.get("sleep_cycle_count")),
            "disturbance_count": _as_int(stages.get("disturbance_count")),
            "respiratory_rate": _num(score.get("respiratory_rate")),
            "sleep_performance_pct": _num(score.get("sleep_performance_percentage")),
            "sleep_efficiency_pct": _num(score.get("sleep_efficiency_percentage")),
            "sleep_consistency_pct": _num(score.get("sleep_consistency_percentage")),
        }
        if item.get("score_state") is not None:
            normalized["score_state"] = str(item["score_state"])
        return PluginRecord(
            plugin_id="whoop",
            stream="sleep",
            external_id=f"sleep:{sid}",
            record_type="sleep",
            observed_at=start_dt,
            ended_at=end_dt,
            normalized=normalized,
            raw=item,
        )

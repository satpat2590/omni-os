"""WHOOP Developer API v2 plugin provider.

Reads credentials strictly from environment variables (injected via ``omni-svc``):
    OMNI_PLUGIN_WHOOP_ACCESS_TOKEN    (required)
    OMNI_PLUGIN_WHOOP_REFRESH_TOKEN   (optional)
    OMNI_PLUGIN_WHOOP_CLIENT_ID       (optional)
    OMNI_PLUGIN_WHOOP_CLIENT_SECRET   (optional)
    OMNI_PLUGIN_WHOOP_API_BASE        (optional; default https://api.prod.whoop.com/developer)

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

API_VERSION = "v2"
DEFAULT_API_BASE = "https://api.prod.whoop.com/developer"
DEFAULT_TIMEOUT_S = 10.0
HEALTH_TIMEOUT_S = 5.0
DEFAULT_LOOKBACK_DAYS = 7
DEFAULT_PAGE_LIMIT = 25
MAX_PAGES = 100
USER_AGENT = "omnikit-plugin-whoop/1.1"

# WHOOP Developer API v2 collection endpoints. v1 was retired; its workout/recovery paths 404.
API_ENDPOINTS: Dict[str, str] = {
    "profile": "/v2/user/profile/basic",
    "workouts": "/v2/activity/workout",
    "cycles": "/v2/cycle",
    "recovery": "/v2/recovery",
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
HttpTransport = Callable[[str, str, Dict[str, str], float], TransportResponse]


def _default_urllib_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    timeout: float,
) -> Tuple[int, Dict[str, str], bytes]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **headers}
    req = urllib.request.Request(url, headers=req_headers, method=method)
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
    """WHOOP API v2 provider emitting canonical ``workout``, ``daily_hr``, and ``recovery`` records."""

    ENV_ACCESS_TOKEN = "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN"
    ENV_REFRESH_TOKEN = "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN"
    ENV_CLIENT_ID = "OMNI_PLUGIN_WHOOP_CLIENT_ID"
    ENV_CLIENT_SECRET = "OMNI_PLUGIN_WHOOP_CLIENT_SECRET"
    ENV_API_BASE = "OMNI_PLUGIN_WHOOP_API_BASE"

    _MANIFEST = PluginManifest(
        id="whoop",
        version="1.1.0",
        display_name="WHOOP",
        description=(
            "WHOOP Developer API v2 connector pulling logged workouts, physiological daily "
            "cycles (heart rate + resting HR delta), and recovery telemetry."
        ),
        auth=AuthSpec(
            kind="oauth2",
            env_vars=(ENV_ACCESS_TOKEN,),
            optional_env_vars=(
                ENV_REFRESH_TOKEN,
                ENV_CLIENT_ID,
                ENV_CLIENT_SECRET,
                ENV_API_BASE,
            ),
            refresh_supported=True,
            scopes=("read:profile", "read:workout", "read:cycles", "read:recovery"),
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
        ),
        capabilities=("pull", "health_check"),
        default_schedule="every 30m",
        atma_compat=AtmaCompatSpec(
            compatible=True,
            dokim_sources=("whoop",),
            signal_types=("workout", "daily_hr", "recovery"),
            suggested_subtrees=("physical", "physical/movement", "physical/sleep-and-recovery"),
        ),
    )

    def __init__(
        self,
        transport: Optional[HttpTransport] = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._transport: HttpTransport = transport or _default_urllib_transport
        self._timeout_s = float(timeout_s)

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
        token = str(env.get(self.ENV_ACCESS_TOKEN, "")).strip()
        if not token:
            return HealthResult(
                ok=False,
                status="auth_missing",
                latency_ms=0,
                detail=f"missing {self.ENV_ACCESS_TOKEN}",
            )

        url = f"{self._api_base(config, env)}{API_ENDPOINTS['profile']}"
        t0 = time.monotonic()
        try:
            status, data, _text = self._request_json(
                url,
                token=token,
                timeout=min(self._timeout_s, HEALTH_TIMEOUT_S),
            )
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
        seen_tokens: set[str] = set()

        for _page in range(MAX_PAGES):
            params: Dict[str, str] = {"limit": str(limit)}
            if start is not None:
                params["start"] = format_utc(start)
            if next_token:
                params["nextToken"] = next_token
            url = f"{api_base}{endpoint}?{urllib.parse.urlencode(params)}"
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            if status in (401, 403):
                raise PermissionError(f"WHOOP HTTP {status} on {endpoint}: token rejected or expired")
            if status == 429:
                raise RuntimeError(f"WHOOP HTTP 429 on {endpoint}: rate limited")
            if status != 200 or data is None:
                raise RuntimeError(f"WHOOP HTTP {status} on {endpoint}")

            page_records = data.get("records")
            if isinstance(page_records, list):
                collected.extend(item for item in page_records if isinstance(item, dict))

            raw_next = data.get("next_token") or data.get("nextToken")
            if not raw_next:
                break
            next_str = str(raw_next)
            if next_str in seen_tokens:
                break
            seen_tokens.add(next_str)
            next_token = next_str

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
        if since is not None:
            start_dt: Optional[datetime] = ensure_utc(since)
        elif effective_cursor.get("last_sync_at"):
            start_dt = ensure_utc(effective_cursor["last_sync_at"])
        else:
            lookback_days = int(config.options.get("lookback_days", DEFAULT_LOOKBACK_DAYS))
            start_dt = started_at - timedelta(days=max(1, lookback_days))

        limit = int(config.options.get("page_limit", DEFAULT_PAGE_LIMIT))
        api_base = self._api_base(config, env)

        raw_workouts: List[Dict[str, Any]] = []
        raw_cycles: List[Dict[str, Any]] = []
        raw_recoveries: List[Dict[str, Any]] = []
        errors: List[str] = []

        fetched_raw: Dict[str, List[Dict[str, Any]]] = {}

        for stream_name in requested_streams:
            try:
                fetched_raw[stream_name] = self._fetch_paginated(
                    API_ENDPOINTS[stream_name],
                    api_base=api_base,
                    token=token,
                    start=start_dt,
                    limit=limit,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{stream_name}: {exc}")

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

        ended_at = datetime.now(timezone.utc)
        next_cursor: Dict[str, Any] = {"streams": dict(counts)}
        if records:
            next_cursor["last_sync_at"] = format_utc(max(r.observed_at for r in records))
        elif effective_cursor.get("last_sync_at"):
            next_cursor["last_sync_at"] = format_utc(ensure_utc(effective_cursor["last_sync_at"]))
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

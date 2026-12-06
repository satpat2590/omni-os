"""Apple Health local export plugin provider (XML and JSON exports).

Emits the exact same canonical ``workout`` and ``daily_hr`` record shapes as
``WhoopPlugin`` so downstream Atma / Dokim verification rules work identically
across wearables. Because Apple Health exports include granular heart-rate samples,
``daily_hr`` records also populate ``elevated_minutes``.

Path configuration:
    OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH   (env var pointing to export.xml or export.json)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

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

DEFAULT_ELEVATED_HR_BPM = 110.0
DEFAULT_MAX_SAMPLE_GAP_MIN = 5.0
KCAL_TO_KJ = 4.184

_HK_WORKOUT_PREFIX = "HKWorkoutActivityType"
_CAMEL_BOUNDARY_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_BOUNDARY_2 = re.compile(r"([a-z0-9])([A-Z])")
_APPLE_DATE_FMT = "%Y-%m-%d %H:%M:%S %z"

_SPORT_ALIASES: Dict[str, str] = {
    "traditional_strength_training": "strength_training",
    "functional_strength_training": "functional_fitness",
    "high_intensity_interval_training": "hiit",
}


def _parse_apple_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return ensure_utc(value)
    text = str(value).strip()
    if not text:
        raise ValueError("empty timestamp")
    try:
        return datetime.strptime(text, _APPLE_DATE_FMT).astimezone(timezone.utc)
    except ValueError:
        return ensure_utc(text)


def _normalize_sport(raw: Any) -> str:
    text = str(raw or "unknown").strip()
    if text.startswith(_HK_WORKOUT_PREFIX):
        text = text[len(_HK_WORKOUT_PREFIX):]
    s1 = _CAMEL_BOUNDARY_1.sub(r"\1_\2", text)
    snake = _CAMEL_BOUNDARY_2.sub(r"\1_\2", s1).lower()
    snake = re.sub(r"[^a-z0-9]+", "_", snake).strip("_") or "unknown"
    return _SPORT_ALIASES.get(snake, snake)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def _energy_to_kj(value: Any, unit: Optional[str]) -> Optional[float]:
    num = _num(value)
    if num is None:
        return None
    u = (unit or "kcal").strip().lower()
    if u in ("kj", "kilojoule", "kilojoules"):
        return round(num, 2)
    if u in ("kcal", "cal", "kilocalorie", "kilocalories"):
        return round(num * KCAL_TO_KJ, 2)
    return round(num, 2)


def _compute_elevated_minutes(
    samples: List[Tuple[datetime, Optional[datetime], float]],
    *,
    threshold_bpm: float,
    max_gap_min: float = DEFAULT_MAX_SAMPLE_GAP_MIN,
) -> float:
    """Compute minutes spent at or above ``threshold_bpm`` from chronological HR samples."""
    if not samples:
        return 0.0
    ordered = sorted(samples, key=lambda s: s[0])
    total_min = 0.0
    for idx, (start_dt, end_dt, bpm) in enumerate(ordered):
        if bpm < threshold_bpm:
            continue
        if end_dt is not None and end_dt > start_dt:
            total_min += (end_dt - start_dt).total_seconds() / 60.0
        else:
            # Point sample: credit distance to next sample up to max_gap_min, else 1.0 min.
            if idx + 1 < len(ordered):
                gap_min = (ordered[idx + 1][0] - start_dt).total_seconds() / 60.0
                if 0 < gap_min <= max_gap_min:
                    total_min += gap_min
                else:
                    total_min += 1.0
            else:
                total_min += 1.0
    return round(total_min, 2)


class AppleHealthPlugin:
    """Apple Health local XML/JSON export provider."""

    ENV_EXPORT_PATH = "OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH"

    _MANIFEST = PluginManifest(
        id="apple_health",
        version="1.0.0",
        display_name="Apple Health",
        description=(
            "Apple Health local export (XML or JSON) parser emitting canonical workout "
            "and daily heart-rate records with elevated HR minutes."
        ),
        auth=AuthSpec(
            kind="local_export",
            env_vars=(ENV_EXPORT_PATH,),
            refresh_supported=False,
        ),
        streams=(
            StreamSpec(
                name="workouts",
                record_type="workout",
                description="Exported Apple Health workouts normalized to canonical workout shape.",
            ),
            StreamSpec(
                name="daily_hr",
                record_type="daily_hr",
                description="Daily heart-rate summary aggregated from HR and resting HR samples.",
            ),
        ),
        capabilities=("pull", "health_check"),
        default_schedule="every 2h",
        atma_compat=AtmaCompatSpec(
            compatible=True,
            dokim_sources=("apple_health",),
            signal_types=("workout", "daily_hr"),
            suggested_subtrees=("physical", "physical/movement", "physical/sleep-and-recovery"),
        ),
    )

    def manifest(self) -> PluginManifest:
        return self._MANIFEST

    def _resolve_path(self, config: PluginConfig, env: Mapping[str, str]) -> Optional[Path]:
        raw = str(env.get(self.ENV_EXPORT_PATH, "")).strip() or str(config.options.get("export_path", "")).strip()
        if not raw:
            return None
        return Path(raw).expanduser()

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        t0 = time.monotonic()
        path = self._resolve_path(config, env)
        if path is None:
            return HealthResult(
                ok=False,
                status="auth_missing",
                latency_ms=0,
                detail=f"missing {self.ENV_EXPORT_PATH}",
            )
        if not path.exists() or not path.is_file():
            return HealthResult(
                ok=False,
                status="unreachable",
                latency_ms=int((time.monotonic() - t0) * 1000),
                detail=f"export file does not exist: {path.name}",
            )
        if not os.access(path, os.R_OK):
            return HealthResult(
                ok=False,
                status="unreachable",
                latency_ms=int((time.monotonic() - t0) * 1000),
                detail=f"export file is not readable: {path.name}",
            )

        try:
            with path.open("rb") as fh:
                head = fh.read(512).lstrip()
            size = path.stat().st_size
            suffix = path.suffix.lower()
            is_json = suffix == ".json" or head.startswith((b"{", b"["))
            is_xml = suffix == ".xml" or head.startswith(b"<")
            if not (is_json or is_xml):
                return HealthResult(
                    ok=False,
                    status="error",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    detail=f"unrecognized Apple Health export format: {path.name}",
                )
            if is_json:
                json.loads(path.read_text(encoding="utf-8"))
            else:
                # Validate XML root tag without loading huge exports into memory.
                it = ET.iterparse(path, events=("start",))
                next(it)
        except Exception as exc:  # noqa: BLE001
            return HealthResult(
                ok=False,
                status="error",
                latency_ms=int((time.monotonic() - t0) * 1000),
                detail=f"invalid Apple Health export ({path.name}): {type(exc).__name__}",
            )

        return HealthResult(
            ok=True,
            status="ok",
            latency_ms=int((time.monotonic() - t0) * 1000),
            detail=f"Apple Health export readable ({path.name})",
            account_hint=f"file:{path.name} ({size}B)",
        )

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        started_at = datetime.now(timezone.utc)
        path = self._resolve_path(config, env)
        if path is None:
            return SyncResult(
                plugin_id="apple_health",
                ok=False,
                errors=[f"missing {self.ENV_EXPORT_PATH}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )
        if not path.is_file():
            return SyncResult(
                plugin_id="apple_health",
                ok=False,
                errors=[f"export file not found: {path.name}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        valid_streams = set(self._MANIFEST.stream_names())
        requested_streams = tuple(config.streams) if config.streams else self._MANIFEST.default_streams()
        unknown = [s for s in requested_streams if s not in valid_streams]
        if unknown:
            return SyncResult(
                plugin_id="apple_health",
                ok=False,
                errors=[f"unknown Apple Health stream(s): {', '.join(unknown)}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        effective_cursor = dict(cursor if cursor is not None else config.cursor)
        since_dt: Optional[datetime] = None
        if since is not None:
            since_dt = ensure_utc(since)
        elif effective_cursor.get("last_sync_at"):
            since_dt = ensure_utc(effective_cursor["last_sync_at"])

        elevated_threshold = float(config.options.get("elevated_hr_bpm", DEFAULT_ELEVATED_HR_BPM))

        try:
            workouts_raw, hr_samples, resting_hr_samples = self._parse_export(path)
        except Exception as exc:  # noqa: BLE001
            return SyncResult(
                plugin_id="apple_health",
                ok=False,
                errors=[f"failed to parse {path.name}: {exc}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        records: List[PluginRecord] = []
        counts: Dict[str, int] = {s: 0 for s in requested_streams}

        if "workouts" in requested_streams:
            for item in workouts_raw:
                rec = self._build_workout_record(item, hr_samples, elevated_threshold)
                if rec is None:
                    continue
                if since_dt is not None and rec.observed_at < since_dt:
                    continue
                records.append(rec)
                counts["workouts"] += 1

        if "daily_hr" in requested_streams:
            daily_recs = self._build_daily_hr_records(hr_samples, resting_hr_samples, elevated_threshold)
            for rec in daily_recs:
                if since_dt is not None and rec.observed_at < since_dt:
                    continue
                records.append(rec)
                counts["daily_hr"] += 1

        ended_at = datetime.now(timezone.utc)
        next_cursor: Dict[str, Any] = {"streams": dict(counts)}
        if records:
            next_cursor["last_sync_at"] = format_utc(max(r.observed_at for r in records))
        elif effective_cursor.get("last_sync_at"):
            next_cursor["last_sync_at"] = format_utc(ensure_utc(effective_cursor["last_sync_at"]))
        return SyncResult(
            plugin_id="apple_health",
            ok=True,
            records=records,
            next_cursor=next_cursor,
            counts=counts,
            errors=[],
            started_at=started_at,
            ended_at=ended_at,
        )

    def _parse_export(
        self,
        path: Path,
    ) -> Tuple[
        List[Dict[str, Any]],
        List[Tuple[datetime, Optional[datetime], float]],
        List[Tuple[datetime, float]],
    ]:
        with path.open("rb") as fh:
            head = fh.read(256).lstrip()
        if path.suffix.lower() == ".json" or head.startswith((b"{", b"[")):
            return self._parse_json(path)
        return self._parse_xml(path)

    def _parse_xml(
        self,
        path: Path,
    ) -> Tuple[
        List[Dict[str, Any]],
        List[Tuple[datetime, Optional[datetime], float]],
        List[Tuple[datetime, float]],
    ]:
        workouts: List[Dict[str, Any]] = []
        hr_samples: List[Tuple[datetime, Optional[datetime], float]] = []
        resting_hr_samples: List[Tuple[datetime, float]] = []

        for _event, elem in ET.iterparse(path, events=("end",)):
            tag = elem.tag
            if tag == "Record":
                rtype = elem.attrib.get("type", "")
                if rtype == "HKQuantityTypeIdentifierHeartRate":
                    val = _num(elem.attrib.get("value"))
                    s_raw = elem.attrib.get("startDate")
                    e_raw = elem.attrib.get("endDate")
                    if val is not None and s_raw:
                        start_dt = _parse_apple_dt(s_raw)
                        end_dt = _parse_apple_dt(e_raw) if e_raw else None
                        hr_samples.append((start_dt, end_dt, val))
                elif rtype == "HKQuantityTypeIdentifierRestingHeartRate":
                    val = _num(elem.attrib.get("value"))
                    s_raw = elem.attrib.get("startDate")
                    if val is not None and s_raw:
                        resting_hr_samples.append((_parse_apple_dt(s_raw), val))
                elem.clear()
            elif tag == "Workout":
                attrib = dict(elem.attrib)
                stats: Dict[str, Dict[str, str]] = {}
                for child in elem:
                    if child.tag == "WorkoutStatistics" and child.attrib.get("type"):
                        stats[child.attrib["type"]] = dict(child.attrib)
                workouts.append({"attrib": attrib, "stats": stats})
                elem.clear()

        return workouts, hr_samples, resting_hr_samples

    def _parse_json(
        self,
        path: Path,
    ) -> Tuple[
        List[Dict[str, Any]],
        List[Tuple[datetime, Optional[datetime], float]],
        List[Tuple[datetime, float]],
    ]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Apple Health JSON export must be an object")
        root = payload.get("data") if isinstance(payload.get("data"), dict) else payload

        workouts: List[Dict[str, Any]] = []
        for item in root.get("workouts") or []:
            if isinstance(item, dict):
                workouts.append({"json": item})

        hr_samples: List[Tuple[datetime, Optional[datetime], float]] = []
        for item in root.get("heart_rate") or root.get("heartRate") or []:
            if not isinstance(item, dict):
                continue
            val = _num(item.get("bpm") if "bpm" in item else item.get("value") if "value" in item else item.get("qty"))
            s_raw = item.get("start") or item.get("startDate") or item.get("date")
            e_raw = item.get("end") or item.get("endDate")
            if val is not None and s_raw:
                hr_samples.append((_parse_apple_dt(s_raw), _parse_apple_dt(e_raw) if e_raw else None, val))

        resting_hr_samples: List[Tuple[datetime, float]] = []
        for item in root.get("resting_heart_rate") or root.get("restingHeartRate") or []:
            if not isinstance(item, dict):
                continue
            val = _num(item.get("bpm") if "bpm" in item else item.get("value") if "value" in item else item.get("qty"))
            s_raw = item.get("start") or item.get("startDate") or item.get("date")
            if val is not None and s_raw:
                resting_hr_samples.append((_parse_apple_dt(s_raw), val))

        # Support Health Auto Export style {"metrics": [{"name": "heart_rate", "data": [...]}]}
        for metric in root.get("metrics") or []:
            if not isinstance(metric, dict):
                continue
            mname = str(metric.get("name", "")).lower()
            for pt in metric.get("data") or []:
                if not isinstance(pt, dict):
                    continue
                s_raw = pt.get("date") or pt.get("start")
                if not s_raw:
                    continue
                if mname in ("heart_rate", "heartrate"):
                    val = _num(pt.get("Avg") or pt.get("qty") or pt.get("value") or pt.get("bpm"))
                    if val is not None:
                        hr_samples.append((_parse_apple_dt(s_raw), None, val))
                elif mname in ("resting_heart_rate", "restingheartrate"):
                    val = _num(pt.get("qty") or pt.get("value") or pt.get("bpm"))
                    if val is not None:
                        resting_hr_samples.append((_parse_apple_dt(s_raw), val))

        return workouts, hr_samples, resting_hr_samples

    def _build_workout_record(
        self,
        item: Dict[str, Any],
        hr_samples: List[Tuple[datetime, Optional[datetime], float]],
        elevated_threshold: float,
    ) -> Optional[PluginRecord]:
        if "attrib" in item:
            attrib = item["attrib"]
            stats = item.get("stats") or {}
            s_raw = attrib.get("startDate")
            e_raw = attrib.get("endDate")
            if not s_raw:
                return None
            start_dt = _parse_apple_dt(s_raw)
            end_dt = _parse_apple_dt(e_raw) if e_raw else None
            sport = _normalize_sport(attrib.get("workoutActivityType"))
            dur_val = _num(attrib.get("duration"))
            dur_unit = (attrib.get("durationUnit") or "min").lower()
            if dur_val is not None:
                duration_min = round(dur_val / 60.0, 2) if dur_unit.startswith("s") else round(dur_val, 2)
            elif end_dt is not None:
                duration_min = round(max(0.0, (end_dt - start_dt).total_seconds()) / 60.0, 2)
            else:
                duration_min = None

            energy_stat = stats.get("HKQuantityTypeIdentifierActiveEnergyBurned") or {}
            kilojoules = _energy_to_kj(
                attrib.get("totalEnergyBurned") or energy_stat.get("sum"),
                attrib.get("totalEnergyBurnedUnit") or energy_stat.get("unit"),
            )
            hr_stat = stats.get("HKQuantityTypeIdentifierHeartRate") or {}
            avg_hr = _num(hr_stat.get("average"))
            max_hr = _num(hr_stat.get("maximum"))
            raw_obj: Dict[str, Any] = {"attrib": attrib, "stats": stats}
            explicit_id = attrib.get("uuid") or attrib.get("id")
        else:
            obj = item["json"]
            s_raw = obj.get("start") or obj.get("startDate")
            e_raw = obj.get("end") or obj.get("endDate")
            if not s_raw:
                return None
            start_dt = _parse_apple_dt(s_raw)
            end_dt = _parse_apple_dt(e_raw) if e_raw else None
            sport = _normalize_sport(obj.get("sport") or obj.get("name") or obj.get("workoutActivityType"))
            dur_min_raw = _num(obj.get("duration_min"))
            dur_sec_raw = _num(obj.get("duration"))
            if dur_min_raw is not None:
                duration_min = round(dur_min_raw, 2)
            elif dur_sec_raw is not None:
                unit = str(obj.get("durationUnit") or "s").lower()
                duration_min = round(dur_sec_raw if unit.startswith("m") else dur_sec_raw / 60.0, 2)
            elif end_dt is not None:
                duration_min = round(max(0.0, (end_dt - start_dt).total_seconds()) / 60.0, 2)
            else:
                duration_min = None

            if obj.get("kilojoules") is not None:
                kilojoules = _num(obj.get("kilojoules"))
            else:
                kilojoules = _energy_to_kj(
                    obj.get("activeEnergyBurned") or obj.get("totalEnergyBurned") or obj.get("kcal"),
                    obj.get("energyUnit") or "kcal",
                )
            avg_hr = _num(obj.get("avg_hr_bpm") if "avg_hr_bpm" in obj else obj.get("averageHeartRate"))
            max_hr = _num(obj.get("max_hr_bpm") if "max_hr_bpm" in obj else obj.get("maxHeartRate"))
            raw_obj = obj
            explicit_id = obj.get("id") or obj.get("uuid")

        # Enrich from HR samples inside [start_dt, end_dt] when present.
        window_samples: List[Tuple[datetime, Optional[datetime], float]] = []
        if end_dt is not None:
            window_samples = [s for s in hr_samples if start_dt <= s[0] <= end_dt]
        if window_samples:
            bpms = [s[2] for s in window_samples]
            if avg_hr is None:
                avg_hr = round(sum(bpms) / len(bpms), 2)
            if max_hr is None:
                max_hr = round(max(bpms), 2)
            elevated_minutes: Optional[float] = _compute_elevated_minutes(
                window_samples,
                threshold_bpm=elevated_threshold,
            )
        else:
            elevated_minutes = None

        if explicit_id:
            ext_id = f"workout:{explicit_id}"
        else:
            sig = f"{format_utc(start_dt)}|{sport}|{duration_min}"
            ext_id = "workout:" + hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]

        normalized: Dict[str, Any] = {
            "duration_min": duration_min,
            "strain": None,
            "sport_id": None,
            "sport": sport,
            "avg_hr_bpm": avg_hr,
            "max_hr_bpm": max_hr,
            "kilojoules": kilojoules,
            "zone_duration_ms": {},
            "elevated_minutes": elevated_minutes,
        }
        return PluginRecord(
            plugin_id="apple_health",
            stream="workouts",
            external_id=ext_id,
            record_type="workout",
            observed_at=start_dt,
            ended_at=end_dt,
            normalized=normalized,
            raw=raw_obj,
        )

    def _build_daily_hr_records(
        self,
        hr_samples: List[Tuple[datetime, Optional[datetime], float]],
        resting_hr_samples: List[Tuple[datetime, float]],
        elevated_threshold: float,
    ) -> List[PluginRecord]:
        hr_by_day: Dict[str, List[Tuple[datetime, Optional[datetime], float]]] = defaultdict(list)
        for sample in hr_samples:
            day_key = sample[0].astimezone(timezone.utc).strftime("%Y-%m-%d")
            hr_by_day[day_key].append(sample)

        rest_by_day: Dict[str, List[float]] = defaultdict(list)
        for dt, bpm in resting_hr_samples:
            day_key = dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
            rest_by_day[day_key].append(bpm)

        all_days = sorted(set(hr_by_day) | set(rest_by_day))
        out: List[PluginRecord] = []
        for day_key in all_days:
            day_samples = hr_by_day.get(day_key, [])
            rest_vals = rest_by_day.get(day_key, [])
            if not day_samples and not rest_vals:
                continue

            bpms = [s[2] for s in day_samples]
            avg_hr = round(sum(bpms) / len(bpms), 2) if bpms else None
            max_hr = round(max(bpms), 2) if bpms else None
            resting_hr = round(sum(rest_vals) / len(rest_vals), 2) if rest_vals else None
            hr_delta = (
                round(max_hr - resting_hr, 2)
                if max_hr is not None and resting_hr is not None
                else None
            )
            elevated_min = (
                _compute_elevated_minutes(day_samples, threshold_bpm=elevated_threshold)
                if day_samples
                else None
            )

            day_start = ensure_utc(f"{day_key}T00:00:00Z")
            day_end = ensure_utc(f"{day_key}T23:59:59Z")
            normalized: Dict[str, Any] = {
                "avg_hr_bpm": avg_hr,
                "max_hr_bpm": max_hr,
                "resting_hr_bpm": resting_hr,
                "hr_delta_bpm": hr_delta,
                "strain": None,
                "kilojoules": None,
                "elevated_minutes": elevated_min,
            }
            out.append(
                PluginRecord(
                    plugin_id="apple_health",
                    stream="daily_hr",
                    external_id=f"daily_hr:{day_key}",
                    record_type="daily_hr",
                    observed_at=day_start,
                    ended_at=day_end,
                    normalized=normalized,
                    raw={
                        "date": day_key,
                        "hr_sample_count": len(day_samples),
                        "resting_hr_sample_count": len(rest_vals),
                    },
                )
            )
        return out

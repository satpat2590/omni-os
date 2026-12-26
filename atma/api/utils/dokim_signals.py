"""Dokim unified signal adapter & provider discovery (OMNI-126).

Reads canonical telemetry signals from:
1. ``public.plugin_records`` for enabled & ``dokim_registered`` plugins in ``public.plugin_configs``
   (the single canonical provider registry in the Atma database — no duplicate table).
2. Already-pushed ``public.evidence`` rows (``kind = 'telemetry'``).
3. Built-in legacy verifiers in ``utils.verifiers`` (``whoop_workout``, ``git_ship``, etc.) as a
   backward-compatible fallback shim.

Canonical wearable signals (``workout``, ``daily_hr``, ``recovery``) normalize consistently across
WHOOP and Apple Health. When a ``daily_hr`` record lacks ``hr_delta_bpm``, this adapter derives
``hr_delta_bpm = max_hr_bpm - resting_hr_bpm`` by joining the same-day (or same-``cycle_id``)
``recovery`` record from the same provider.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import verifiers
from .db import Database, db as default_db

# Built-in non-plugin verifiers merged with DB-registered plugins in list_dokim_providers().
BUILTIN_VERIFIER_METADATA: Dict[str, Dict[str, Any]] = {
    "whoop_workout": {
        "display_name": "Built-in WHOOP Workout Verifier (legacy)",
        "signal_types": ["workout"],
        "suggested_subtrees": ["physical", "physical/movement"],
    },
    "whoop_deficit": {
        "display_name": "Built-in WHOOP Calorie Deficit Verifier (legacy)",
        "signal_types": ["daily_hr"],
        "suggested_subtrees": ["physical", "physical/nutrition"],
    },
    "vault_poem": {
        "display_name": "Built-in Vault Poetry Verifier",
        "signal_types": ["document_activity"],
        "suggested_subtrees": ["mental", "mental/writing-and-communication"],
    },
    "vault_roamings": {
        "display_name": "Built-in Vault Roamings Verifier",
        "signal_types": ["document_activity"],
        "suggested_subtrees": ["mental", "mental/writing-and-communication"],
    },
    "daily_note_reading": {
        "display_name": "Built-in Daily Note Reading Verifier",
        "signal_types": ["document_activity"],
        "suggested_subtrees": ["mental", "mental/reading-and-research"],
    },
    "git_ship": {
        "display_name": "Built-in Git Commit Verifier",
        "signal_types": ["git_commit"],
        "suggested_subtrees": ["mental"],
    },
}


def ensure_utc(value: Any) -> datetime:
    """Coerce a datetime or ISO-8601 string into an aware UTC datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.astimezone().astimezone(timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    raise ValueError(f"Expected datetime or ISO-8601 string, got {value!r}")


def _parse_optional_utc(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    try:
        return ensure_utc(value)
    except ValueError:
        return None


def _to_naive_local(dt: datetime) -> datetime:
    """Convert an aware or naive datetime into naive local time (what verifiers.py expects)."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone().replace(tzinfo=None)


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compute_zone3_plus_minutes(metrics: Mapping[str, Any]) -> Optional[float]:
    """Compute total minutes in HR zones 3, 4, and 5 from ``zone_duration_ms`` when present."""
    explicit = _as_float(metrics.get("zone3_plus_minutes"))
    if explicit is not None:
        return round(explicit, 2)
    zones = metrics.get("zone_duration_ms")
    if not isinstance(zones, Mapping) or not zones:
        return None
    total_ms = 0.0
    for short_key, milli_key in (
        ("zone_3", "zone_three_milli"),
        ("zone_4", "zone_four_milli"),
        ("zone_5", "zone_five_milli"),
    ):
        val = _as_float(zones.get(short_key))
        if val is None:
            val = _as_float(zones.get(milli_key))
        if val is not None and val > 0:
            total_ms += val
    return round(total_ms / 60000.0, 2)


@dataclass
class SignalRecord:
    """Normalized telemetry observation evaluated by Dokim rules."""

    provider_id: str
    signal_type: str
    external_id: Optional[str]
    observed_at: datetime
    ended_at: Optional[datetime] = None
    metrics: Dict[str, Any] = field(default_factory=dict)
    source_table: str = "plugin_records"
    content_hash: Optional[str] = None
    stream: Optional[str] = None
    plugin_record_id: Optional[int] = None
    evidence_id: Optional[str] = None
    summary: Optional[str] = None
    entity_group_key: Optional[str] = None

    def format_summary(self) -> str:
        if self.summary:
            return self.summary
        m = self.metrics
        if self.signal_type == "workout":
            sport = m.get("sport") or verifiers.SPORT_NAMES.get(m.get("sport_id"), "workout")
            dur = _as_float(m.get("duration_min"))
            strain = _as_float(m.get("strain"))
            parts = [str(sport)]
            if dur is not None:
                parts.append(f"{dur:.0f} min")
            if strain is not None:
                parts.append(f"strain {strain:.1f}")
            return f"{self.provider_id} " + ", ".join(parts)
        if self.signal_type == "daily_hr":
            parts = []
            hr_delta = _as_float(m.get("hr_delta_bpm"))
            strain = _as_float(m.get("strain"))
            elev = _as_float(m.get("elevated_minutes"))
            if hr_delta is not None:
                parts.append(f"HR delta +{hr_delta:.0f} bpm")
            if strain is not None:
                parts.append(f"strain {strain:.1f}")
            if elev is not None:
                parts.append(f"{elev:.0f} elevated min")
            detail = ", ".join(parts) if parts else "daily_hr"
            return f"{self.provider_id} daily HR ({detail})"
        return f"{self.provider_id} {self.signal_type}"

    def to_evidence_dict(self) -> Dict[str, Any]:
        """Build the dict expected by ``utils.evidence.record`` / ``CompletionEvidence``."""
        meta = dict(self.metrics)
        meta.setdefault("signal_type", self.signal_type)
        meta.setdefault("observed_at", self.observed_at.isoformat())
        if self.ended_at is not None:
            meta.setdefault("ended_at", self.ended_at.isoformat())
        if self.stream is not None:
            meta.setdefault("stream", self.stream)
        if self.plugin_record_id is not None:
            meta.setdefault("plugin_record_id", self.plugin_record_id)
        if self.entity_group_key is not None:
            meta.setdefault("entity_group_key", self.entity_group_key)
        meta.setdefault("instrument", self.provider_id)
        return {
            "kind": "telemetry",
            "source": self.provider_id,
            "external_id": self.external_id,
            "content_hash": self.content_hash,
            "summary": self.format_summary(),
            "meta": meta,
        }


def _enrich_daily_hr_signals(
    signals: List[SignalRecord],
    recovery_signals: Sequence[SignalRecord],
) -> None:
    """Populate ``hr_delta_bpm = max_hr_bpm - resting_hr_bpm`` on ``daily_hr`` signals when absent."""
    by_provider_cycle: Dict[Tuple[str, str], float] = {}
    by_provider_day: Dict[Tuple[str, str], float] = {}

    for rec in recovery_signals:
        if rec.signal_type != "recovery":
            continue
        rhr = _as_float(rec.metrics.get("resting_hr_bpm"))
        if rhr is None:
            continue
        cid = rec.metrics.get("cycle_id")
        if cid is not None:
            by_provider_cycle[(rec.provider_id, str(cid))] = rhr
        day_key = rec.observed_at.astimezone(timezone.utc).date().isoformat()
        by_provider_day[(rec.provider_id, day_key)] = rhr

    for sig in signals:
        if sig.signal_type != "daily_hr":
            continue
        if _as_float(sig.metrics.get("hr_delta_bpm")) is not None:
            continue
        max_hr = _as_float(sig.metrics.get("max_hr_bpm"))
        if max_hr is None:
            continue
        rhr = _as_float(sig.metrics.get("resting_hr_bpm"))
        if rhr is None:
            cid = sig.metrics.get("cycle_id")
            if cid is not None:
                rhr = by_provider_cycle.get((sig.provider_id, str(cid)))
        if rhr is None:
            day_key = sig.observed_at.astimezone(timezone.utc).date().isoformat()
            rhr = by_provider_day.get((sig.provider_id, day_key))
        if rhr is not None:
            sig.metrics["resting_hr_bpm"] = rhr
            sig.metrics["hr_delta_bpm"] = round(max_hr - rhr, 2)


def _query_rows(sql_text: str, params: Tuple[Any, ...], *, database: Optional[Database], cursor=None) -> List[Dict[str, Any]]:
    if cursor is not None:
        cursor.execute(sql_text, params)
        return [dict(r) for r in cursor.fetchall()]
    conn = default_db if database is None else database
    return conn.query(sql_text, params)


def _infer_evidence_signal_type(row: Mapping[str, Any], meta: Mapping[str, Any]) -> str:
    for key in ("signal_type", "record_type"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    if any(k in meta for k in ("duration_min", "duration_minutes", "sport_id", "sport")):
        return "workout"
    if any(k in meta for k in ("hr_delta_bpm", "max_hr_bpm", "elevated_minutes")):
        return "daily_hr"
    if "recovery_score" in meta or "hrv_rmssd_milli" in meta:
        return "recovery"
    return "telemetry"


def fetch_signals(
    owner_id: int,
    window_start: Any,
    window_end: Any,
    *,
    provider_id: Optional[str] = None,
    provider_ids: Optional[Sequence[str]] = None,
    signal_types: Optional[Sequence[str]] = None,
    database: Optional[Database] = None,
    cursor=None,
) -> List[SignalRecord]:
    """Fetch canonical signals in ``[window_start, window_end]`` from plugin records and evidence.

    Only reads ``public.plugin_records`` whose provider is enabled AND ``dokim_registered`` in
    ``public.plugin_configs`` for ``owner_id``. Joins same-day ``recovery`` records to compute
    ``hr_delta_bpm`` on ``daily_hr`` signals when not already pre-populated.
    """
    ws = ensure_utc(window_start)
    we = ensure_utc(window_end)

    wanted_providers: Optional[List[str]] = None
    if provider_ids is not None:
        wanted_providers = [p.strip() for p in provider_ids if p and p.strip() and p.strip() != "*"]
        if not wanted_providers:
            wanted_providers = None
    elif provider_id is not None and provider_id.strip() and provider_id.strip() != "*":
        wanted_providers = [provider_id.strip()]

    wanted_types: Optional[List[str]] = None
    if signal_types is not None:
        wanted_types = [t.strip() for t in signal_types if t and t.strip()]
        if not wanted_types:
            wanted_types = None

    # 1. Read from public.plugin_records for enabled + dokim_registered plugins.
    clauses = [
        "r.owner_id = %s",
        "c.enabled = TRUE",
        "c.dokim_registered = TRUE",
        "r.observed_at >= %s",
        "r.observed_at <= %s",
    ]
    params: List[Any] = [int(owner_id), ws, we]
    if wanted_providers is not None:
        clauses.append("r.plugin_id = ANY(%s)")
        params.append(wanted_providers)
    if wanted_types is not None:
        clauses.append("r.record_type = ANY(%s)")
        params.append(wanted_types)

    plugin_rows = _query_rows(
        "SELECT r.id, r.owner_id, r.plugin_id, r.stream, r.external_id, r.record_type, "
        "r.observed_at, r.ended_at, r.normalized, r.content_hash, r.entity_group_key "
        "FROM public.plugin_records r "
        "JOIN public.plugin_configs c "
        "  ON c.owner_id = r.owner_id AND c.plugin_id = r.plugin_id "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY r.observed_at ASC, r.id ASC",
        tuple(params),
        database=database,
        cursor=cursor,
    )

    signals: List[SignalRecord] = []
    seen_external: set[Tuple[str, str]] = set()
    need_recovery_join = False

    for row in plugin_rows:
        obs = ensure_utc(row["observed_at"])
        ended = _parse_optional_utc(row.get("ended_at"))
        metrics = dict(row.get("normalized") or {})
        from .trusted_grade import apply_trusted_metrics
        metrics = apply_trusted_metrics(row["plugin_id"], row["record_type"], metrics)
        if row["record_type"] == "workout":
            if metrics.get("duration_min") is None and ended is not None:
                metrics["duration_min"] = round((ended - obs).total_seconds() / 60.0, 2)
            if metrics.get("zone3_plus_minutes") is None:
                z3p = compute_zone3_plus_minutes(metrics)
                if z3p is not None:
                    metrics["zone3_plus_minutes"] = z3p
        if row["record_type"] == "daily_hr" and _as_float(metrics.get("hr_delta_bpm")) is None:
            need_recovery_join = True
        sig = SignalRecord(
            provider_id=row["plugin_id"],
            signal_type=row["record_type"],
            external_id=row.get("external_id"),
            observed_at=obs,
            ended_at=ended,
            metrics=metrics,
            source_table="plugin_records",
            content_hash=row.get("content_hash"),
            stream=row.get("stream"),
            plugin_record_id=int(row["id"]),
            entity_group_key=row.get("entity_group_key"),
        )
        signals.append(sig)
        if sig.external_id:
            seen_external.add((sig.provider_id, sig.external_id))

    # 2. Read already-pushed telemetry rows from public.evidence (deduped against plugin_records).
    ev_clauses = ["owner_id = %s", "kind = 'telemetry'", "state = 'active'"]
    ev_params: List[Any] = [int(owner_id)]
    if wanted_providers is not None:
        ev_clauses.append("source = ANY(%s)")
        ev_params.append(wanted_providers)

    ev_rows = _query_rows(
        "SELECT id::text AS id, source, external_id, content_hash, meta, created_at "
        f"FROM public.evidence WHERE {' AND '.join(ev_clauses)} "
        "ORDER BY created_at ASC",
        tuple(ev_params),
        database=database,
        cursor=cursor,
    )

    for row in ev_rows:
        provider = row.get("source") or ""
        ext_id = row.get("external_id")
        if ext_id and (provider, ext_id) in seen_external:
            continue
        meta = dict(row.get("meta") or {})
        obs = (
            _parse_optional_utc(meta.get("observed_at"))
            or _parse_optional_utc(meta.get("started_at"))
            or ensure_utc(row["created_at"])
        )
        if not (ws <= obs <= we):
            continue
        sig_type = _infer_evidence_signal_type(row, meta)
        from .trusted_grade import apply_trusted_metrics
        meta = apply_trusted_metrics(provider, sig_type, meta)
        if wanted_types is not None and sig_type not in wanted_types:
            continue
        if sig_type == "workout":
            if meta.get("duration_min") is None and meta.get("duration_minutes") is not None:
                meta["duration_min"] = meta["duration_minutes"]
            if meta.get("zone3_plus_minutes") is None:
                z3p = compute_zone3_plus_minutes(meta)
                if z3p is not None:
                    meta["zone3_plus_minutes"] = z3p
        if sig_type == "daily_hr" and _as_float(meta.get("hr_delta_bpm")) is None:
            need_recovery_join = True
        ended = _parse_optional_utc(meta.get("ended_at"))
        sig = SignalRecord(
            provider_id=provider,
            signal_type=sig_type,
            external_id=ext_id,
            observed_at=obs,
            ended_at=ended,
            metrics=meta,
            source_table="evidence",
            content_hash=row.get("content_hash"),
            evidence_id=row["id"],
            summary=meta.get("summary"),
            entity_group_key=meta.get("entity_group_key"),
        )
        signals.append(sig)
        if ext_id:
            seen_external.add((provider, ext_id))

    # 3. Enrich daily_hr signals with hr_delta_bpm by joining same-day/same-cycle recovery records.
    if need_recovery_join:
        recovery_signals: List[SignalRecord] = [s for s in signals if s.signal_type == "recovery"]
        rec_clauses = [
            "r.owner_id = %s",
            "c.enabled = TRUE",
            "c.dokim_registered = TRUE",
            "r.record_type = 'recovery'",
            "r.observed_at >= %s",
            "r.observed_at <= %s",
        ]
        rec_params: List[Any] = [int(owner_id), ws - timedelta(hours=24), we + timedelta(hours=24)]
        if wanted_providers is not None:
            rec_clauses.append("r.plugin_id = ANY(%s)")
            rec_params.append(wanted_providers)
        rec_rows = _query_rows(
            "SELECT r.id, r.plugin_id, r.stream, r.external_id, r.record_type, "
            "r.observed_at, r.ended_at, r.normalized, r.content_hash "
            "FROM public.plugin_records r "
            "JOIN public.plugin_configs c "
            "  ON c.owner_id = r.owner_id AND c.plugin_id = r.plugin_id "
            f"WHERE {' AND '.join(rec_clauses)} "
            "ORDER BY r.observed_at ASC, r.id ASC",
            tuple(rec_params),
            database=database,
            cursor=cursor,
        )
        for row in rec_rows:
            recovery_signals.append(
                SignalRecord(
                    provider_id=row["plugin_id"],
                    signal_type="recovery",
                    external_id=row.get("external_id"),
                    observed_at=ensure_utc(row["observed_at"]),
                    ended_at=_parse_optional_utc(row.get("ended_at")),
                    metrics=dict(row.get("normalized") or {}),
                    source_table="plugin_records",
                    content_hash=row.get("content_hash"),
                    stream=row.get("stream"),
                    plugin_record_id=int(row["id"]),
                )
            )
        _enrich_daily_hr_signals(signals, recovery_signals)

    return signals


def evaluate_legacy_verifier(
    verifier_name: str,
    task_row: Mapping[str, Any],
    window_start: Any,
    window_end: Any,
) -> Tuple[bool, Optional[int], str, Optional[Dict[str, Any]]]:
    """Run a legacy ``utils.verifiers.VERIFIERS`` entry in UTC-to-local normalized coordinates."""
    fn = verifiers.VERIFIERS.get(verifier_name)
    if fn is None:
        return (False, None, f"unknown verifier '{verifier_name}'", None)
    ws_local = _to_naive_local(ensure_utc(window_start))
    we_local = _to_naive_local(ensure_utc(window_end))
    found = fn(dict(task_row), ws_local, we_local)
    done, quality, summary = found[:3]
    evidence = found[3] if len(found) > 3 else None
    return (bool(done), quality, str(summary), evidence)


def list_dokim_providers(
    owner_id: int = 1,
    *,
    include_builtins: bool = True,
    database: Optional[Database] = None,
    cursor=None,
) -> List[Dict[str, Any]]:
    """Discover available Dokim providers from ``public.plugin_configs`` + built-in verifiers.

    Reads directly from ``public.plugin_configs WHERE owner_id = %s AND enabled AND dokim_registered``
    (no duplicate ``dokim_providers`` table).
    """
    rows = _query_rows(
        "SELECT plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams, "
        "poll_schedule, last_health_status, last_health_detail, last_health_at, "
        "last_sync_status, last_sync_at "
        "FROM public.plugin_configs "
        "WHERE owner_id = %s AND enabled = TRUE AND dokim_registered = TRUE "
        "ORDER BY plugin_id",
        (int(owner_id),),
        database=database,
        cursor=cursor,
    )

    from . import dokim_precedence

    precedence_summary = dokim_precedence.get_provider_precedence_summary(
        owner_id=owner_id,
        database=database,
        cursor=cursor,
    )

    providers: List[Dict[str, Any]] = []
    for row in rows:
        compat = dict(row.get("atma_compat") or {})
        pid = row["plugin_id"]
        h_status = row.get("last_health_status")
        h_state = classify_health_state(h_status)
        providers.append({
            "provider_id": pid,
            "kind": "plugin",
            "display_name": pid.replace("_", " ").title(),
            "enabled": True,
            "dokim_registered": True,
            "managed_by": row.get("managed_by") or "atma",
            "streams": list(row.get("streams") or []),
            "signal_types": list(compat.get("signal_types") or []),
            "dokim_sources": list(compat.get("dokim_sources") or [pid]),
            "suggested_subtrees": list(compat.get("suggested_subtrees") or []),
            "last_health_status": h_status,
            "last_health_detail": row.get("last_health_detail"),
            "last_health_at": row.get("last_health_at"),
            "health_state": h_state,
            "healthy": h_state == "healthy",
            "last_sync_status": row.get("last_sync_status"),
            "last_sync_at": row.get("last_sync_at"),
            "precedence": precedence_summary.get(pid, {"best_rank": None, "rules": []}),
        })

    if include_builtins:
        for name in sorted(BUILTIN_VERIFIER_METADATA):
            if name not in verifiers.VERIFIERS:
                continue
            meta = BUILTIN_VERIFIER_METADATA[name]
            providers.append({
                "provider_id": name,
                "kind": "builtin_verifier",
                "display_name": meta["display_name"],
                "enabled": True,
                "dokim_registered": True,
                "managed_by": "builtin",
                "streams": [],
                "signal_types": list(meta["signal_types"]),
                "dokim_sources": [name],
                "suggested_subtrees": list(meta["suggested_subtrees"]),
                "last_health_status": "ok",
                "last_health_detail": None,
                "last_health_at": None,
                "health_state": "healthy",
                "healthy": True,
                "last_sync_status": None,
                "last_sync_at": None,
                "precedence": precedence_summary.get(name, {"best_rank": None, "rules": []}),
            })

    return providers


# ---------------------------------------------------------------------------
# Provider health classification & lookup (OMNI-147)
# ---------------------------------------------------------------------------

NON_FUNCTIONAL_HEALTH_STATUSES = frozenset({
    "auth_missing",
    "auth_expired",
    "config_error",
    "non_functional",
    # Sync records this when a plugin has no credentials, instead of "failed".
    "not_configured",
})
HEALTHY_STATUSES = frozenset({"ok", "healthy"})


def classify_health_state(status: Optional[str]) -> str:
    """Classify a raw plugin health status into ``'healthy'``, ``'degraded'``, or ``'non_functional'``."""
    if status is None:
        return "healthy"
    clean = str(status).strip().lower()
    if not clean or clean in HEALTHY_STATUSES:
        return "healthy"
    if clean in NON_FUNCTIONAL_HEALTH_STATUSES:
        return "non_functional"
    return "degraded"


def fetch_provider_health(
    owner_id: int = 1,
    *,
    provider_ids: Optional[Sequence[str]] = None,
    database: Optional[Database] = None,
    cursor=None,
) -> Dict[str, Dict[str, Any]]:
    """Return health classification map keyed by ``provider_id`` from ``public.plugin_configs``."""
    clauses = ["owner_id = %s", "enabled = TRUE"]
    params: List[Any] = [int(owner_id)]
    if provider_ids:
        clean = [p.strip() for p in provider_ids if p and p.strip() and p.strip() != "*"]
        if clean:
            clauses.append("plugin_id = ANY(%s)")
            params.append(clean)

    rows = _query_rows(
        "SELECT plugin_id, last_health_status, last_health_detail, last_health_at, last_sync_status "
        "FROM public.plugin_configs "
        f"WHERE {' AND '.join(clauses)}",
        tuple(params),
        database=database,
        cursor=cursor,
    )
    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        pid = row["plugin_id"]
        h_status = row.get("last_health_status")
        h_state = classify_health_state(h_status)
        out[pid] = {
            "provider_id": pid,
            "health_state": h_state,
            "healthy": h_state == "healthy",
            "last_health_status": h_status,
            "last_health_detail": row.get("last_health_detail"),
            "last_health_at": row.get("last_health_at"),
            "last_sync_status": row.get("last_sync_status"),
        }
    return out


# ---------------------------------------------------------------------------
# Cross-provider entity resolution & precedence filtering (OMNI-143)
# ---------------------------------------------------------------------------

_SPORT_ALIASES: Dict[str, str] = {
    "run": "running",
    "running": "running",
    "treadmill_running": "running",
    "trail_running": "running",
    "cycle": "cycling",
    "cycling": "cycling",
    "biking": "cycling",
    "indoor_cycling": "cycling",
    "spin": "cycling",
    "weightlifting": "strength",
    "strength_training": "strength",
    "functional_fitness": "strength",
    "strength": "strength",
    "traditional_strength_training": "strength",
    "walk": "walking",
    "walking": "walking",
    "hike": "hiking",
    "hiking": "hiking",
    "swim": "swimming",
    "swimming": "swimming",
    "hiit": "hiit",
    "high_intensity_interval_training": "hiit",
    "yoga": "yoga",
    "rowing": "rowing",
}
_GENERIC_SPORTS = frozenset({"", "workout", "other", "unknown", "generic", "activity"})


def normalize_sport(metrics: Mapping[str, Any]) -> Optional[str]:
    """Normalize sport/sport_id across providers into a canonical lowercase sport name."""
    raw = metrics.get("sport")
    if isinstance(raw, str) and raw.strip():
        cleaned = raw.strip().lower().replace(" ", "_").replace("-", "_")
        if cleaned in _GENERIC_SPORTS:
            return None
        return _SPORT_ALIASES.get(cleaned, cleaned)
    sport_id = metrics.get("sport_id")
    if sport_id is not None and not isinstance(sport_id, bool):
        try:
            mapped = verifiers.SPORT_NAMES.get(int(sport_id))
        except (TypeError, ValueError):
            mapped = None
        if isinstance(mapped, str) and mapped.strip():
            cleaned = mapped.strip().lower().replace(" ", "_").replace("-", "_")
            if cleaned not in _GENERIC_SPORTS:
                return _SPORT_ALIASES.get(cleaned, cleaned)
    return None


def signal_duration_min(sig: SignalRecord) -> Optional[float]:
    """Extract duration in minutes from metrics or ``ended_at - observed_at``."""
    for key in ("duration_min", "duration_minutes"):
        val = _as_float(sig.metrics.get(key))
        if val is not None:
            return val
    if sig.ended_at is not None:
        return round((sig.ended_at - sig.observed_at).total_seconds() / 60.0, 2)
    return None


def signals_match_same_event(
    a: SignalRecord,
    b: SignalRecord,
    *,
    start_tolerance_sec: float = 900.0,
) -> bool:
    """Return True if two signals represent the same physical event across providers."""
    if a.signal_type != b.signal_type:
        return False

    if a.entity_group_key and b.entity_group_key:
        return a.entity_group_key == b.entity_group_key

    if a.provider_id == b.provider_id:
        return False

    if a.signal_type == "workout":
        if abs((a.observed_at - b.observed_at).total_seconds()) > start_tolerance_sec:
            return False
        dur_a = signal_duration_min(a)
        dur_b = signal_duration_min(b)
        if dur_a is not None and dur_b is not None:
            tol = max(5.0, 0.25 * max(dur_a, dur_b))
            if abs(dur_a - dur_b) > tol:
                return False
        sport_a = normalize_sport(a.metrics)
        sport_b = normalize_sport(b.metrics)
        if sport_a is not None and sport_b is not None and sport_a != sport_b:
            return False
        return True

    if a.signal_type in ("daily_hr", "recovery"):
        return a.observed_at.astimezone(timezone.utc).date() == b.observed_at.astimezone(timezone.utc).date()

    return False


def resolve_signal_groups(
    signals: Sequence[SignalRecord],
    *,
    start_tolerance_sec: float = 900.0,
) -> List[List[SignalRecord]]:
    """Cluster signals into logical physical-event groups across providers."""
    n = len(signals)
    if n == 0:
        return []

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    for i in range(n):
        for j in range(i + 1, n):
            if find(i) == find(j):
                continue
            if signals_match_same_event(signals[i], signals[j], start_tolerance_sec=start_tolerance_sec):
                union(i, j)

    buckets: Dict[int, List[SignalRecord]] = {}
    for idx, sig in enumerate(signals):
        buckets.setdefault(find(idx), []).append(sig)

    groups = list(buckets.values())
    for grp in groups:
        if len(grp) > 1:
            existing_key = next((s.entity_group_key for s in grp if s.entity_group_key), None)
            if existing_key is None:
                earliest = min(s.observed_at for s in grp).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                existing_key = f"{grp[0].signal_type}:{earliest}"
            for s in grp:
                if not s.entity_group_key:
                    s.entity_group_key = existing_key
    return groups


def apply_provider_precedence(
    signals: Sequence[SignalRecord],
    precedence: Any,
    *,
    start_tolerance_sec: float = 900.0,
) -> Tuple[List[SignalRecord], Dict[str, Any]]:
    """Resolve cross-provider entity groups and filter to the precedence winner.

    ``precedence`` may be a ``ResolvedPrecedence`` instance, a mapping of
    ``record_type -> ResolvedPrecedence`` (with optional ``'*'`` fallback), or ``None``.
    """
    groups = resolve_signal_groups(signals, start_tolerance_sec=start_tolerance_sec)
    if not precedence:
        return list(signals), {
            "total_signals": len(signals),
            "groups_count": len(groups),
            "deduped_count": 0,
            "kept_count": len(signals),
        }

    kept: List[SignalRecord] = []
    deduped = 0

    for grp in groups:
        sig_type = grp[0].signal_type
        if isinstance(precedence, Mapping):
            prec = precedence.get(sig_type) or precedence.get("*")
        else:
            prec = precedence

        if prec is None or not getattr(prec, "providers", None):
            kept.extend(grp)
            continue

        if prec.mode == "strict":
            winner_provider = prec.providers[0]
            winners = [s for s in grp if s.provider_id == winner_provider]
            kept.extend(winners)
            deduped += len(grp) - len(winners)
        else:
            best_rank = min(prec.rank_of(s.provider_id) for s in grp)
            winners = [s for s in grp if prec.rank_of(s.provider_id) == best_rank]
            kept.extend(winners)
            deduped += len(grp) - len(winners)

    return kept, {
        "total_signals": len(signals),
        "groups_count": len(groups),
        "deduped_count": deduped,
        "kept_count": len(kept),
    }

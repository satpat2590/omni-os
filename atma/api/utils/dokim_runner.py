"""Dokim automated zero-agentic check queue runner & proactive sweep (OMNI-126).

``run_dokim_checks(conn, owner_id, ...)`` executes two deterministic passes:
1. **Corroboration pass** over due ``pending`` rows in ``public.dokim_checks``:
   - Resolves the rule (snapshot or live task/subtree resolution).
   - Evaluates candidate signals in ``[window_start, window_end]`` (excluding telemetry evidence
     already claimed by another completion of the same task).
   - On match: calls ``dokim.corroborate(...)`` to link proof, append a ``dynamic`` assessment,
     upgrade ``task_completions.credit_state = 'verified'`` without modifying ``points``, and mark
     the check ``verified``.
   - On miss: increments ``attempts`` and schedules exponential backoff ``next_run_at``, or marks
     the check ``expired`` once past ``window_end + grace_hours`` or ``attempts >= max_attempts``.
2. **Proactive pass** (when ``proactive=True``):
   - Scans active recurring/routine tasks whose resolved rule has ``auto_complete=True`` (or legacy
     ``{"verifier": ...}``).
   - A routine is credited one local day at a time across its current period (Monday–Sunday for a
     weekly routine, the creation-anchored block for an interval), from the period start through
     ``now``. Qualifying records earlier in that period count even when they were observed before
     the task was created. The period quota still applies, and a second workout on a day that
     already has a completion is not a second credit.
   - A non-routine recurring task or one-off keeps a single window.
   - ``checked`` counts due ``dokim_checks`` rows only. A proactive miss is not a checked row.
   - If matching telemetry exists, creates a verified completion via the single writer
     ``main.complete_task_record(..., source="verifier")`` plus a ``dynamic`` assessment.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import zoneinfo

from psycopg2.extras import Json

from . import dokim, dokim_precedence, dokim_rules, dokim_signals, evidence as evidence_store, routines
from .data import CompletionData, CompletionEvidence
from .db import Database, db as default_db


VALID_RUNNER_TIERS = frozenset({"deterministic", "agentic", "all"})


def preflight_dokim_eligibility(
    conn: Database,
    owner_id: int,
    *,
    task_id: Optional[int] = None,
    now_utc: Optional[datetime] = None,
    proactive: bool = True,
    force_due: bool = False,
) -> Dict[str, Any]:
    """Run a single cheap SQL scan to determine whether any Dokim work is eligible.

    Checks without fetching telemetry signals or invoking verifiers:
    1. Any due ``pending`` row in ``public.dokim_checks``.
    2. (When ``proactive=True``) Any active task (recurring, routine, or uncompleted one-off)
       for ``owner_id`` that has ``tasks.verification`` set or could inherit an enabled
       ``public.dokim_subtree_rules`` entry.
    """
    now = now_utc or datetime.now(timezone.utc)
    rows = conn.query(
        """
        SELECT
            EXISTS(
                SELECT 1
                FROM public.dokim_checks c
                WHERE c.owner_id = %s
                  AND c.status = 'pending'
                  AND (%s OR c.next_run_at <= %s)
                  AND (%s IS NULL OR c.task_id = %s)
            ) AS has_pending_checks,
            (
                %s AND EXISTS(
                    SELECT 1
                    FROM public.tasks t
                    WHERE t.is_active = TRUE
                      AND (t.assigned_to = %s OR t.assigned_to IS NULL)
                      AND (%s IS NULL OR t.id = %s)
                      AND (
                          t.is_recurring = TRUE
                          OR t.routine IS NOT NULL
                          OR NOT EXISTS(
                              SELECT 1
                              FROM public.task_completions tc
                              WHERE tc.task_id = t.id
                          )
                      )
                      AND (
                          t.verification IS NOT NULL
                          OR EXISTS(
                              SELECT 1
                              FROM public.dokim_subtree_rules sr
                              WHERE sr.owner_id = %s AND sr.enabled = TRUE
                          )
                      )
                )
            ) AS has_proactive_candidates
        """,
        (
            int(owner_id),
            bool(force_due),
            now,
            task_id,
            task_id,
            bool(proactive),
            int(owner_id),
            task_id,
            task_id,
            int(owner_id),
        ),
    )
    row = rows[0] if rows else None
    has_pending = bool(row and row.get("has_pending_checks"))
    has_proactive = bool(row and row.get("has_proactive_candidates"))
    return {
        "eligible": has_pending or has_proactive,
        "has_pending_checks": has_pending,
        "has_proactive_candidates": has_proactive,
    }


def _rule_tier(resolved: dokim_rules.ResolvedRule) -> str:
    raw = str(resolved.rule.get("tier") or "deterministic").strip().lower()
    return raw if raw in ("deterministic", "agentic") else "deterministic"


def _tier_allows_rule(requested_tier: str, resolved: dokim_rules.ResolvedRule) -> bool:
    if requested_tier == "all":
        return True
    return _rule_tier(resolved) == requested_tier


def _task_timezone(task: Mapping[str, Any]):
    routine = task.get("routine")
    if isinstance(routine, Mapping) and routine.get("timezone"):
        try:
            return zoneinfo.ZoneInfo(str(routine["timezone"]))
        except Exception:  # noqa: BLE001
            pass
    return timezone.utc


def check_window_for_completion(
    task: Mapping[str, Any],
    completed_at: datetime,
    resolved: dokim_rules.ResolvedRule,
) -> Tuple[datetime, datetime]:
    """Compute UTC ``[window_start, window_end]`` for corroborating a check-in at ``completed_at``."""
    at_utc = dokim_signals.ensure_utc(completed_at)
    tz = _task_timezone(task)
    local_at = at_utc.astimezone(tz)
    day_start = local_at.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(hours=24)

    hours = resolved.window_hours
    if hours == 24:
        return day_start.astimezone(timezone.utc), day_end.astimezone(timezone.utc)
    if hours > 24:
        start = day_end - timedelta(hours=hours)
        return start.astimezone(timezone.utc), day_end.astimezone(timezone.utc)
    half = timedelta(hours=hours)
    return (at_utc - half), (at_utc + half)


def proactive_window_for_task(
    task: Mapping[str, Any],
    now_utc: datetime,
) -> Tuple[datetime, datetime, bool]:
    """Return ``(window_start_utc, window_end_utc, use_grace)`` for one proactive window.

    Routines still report the current local day here. The proactive sweep does not use that
    single day: ``routine_period_day_windows`` walks every local day of the current period.
    """
    tz = _task_timezone(task)
    local_now = now_utc.astimezone(tz)
    on_day = local_now.date()

    if task.get("routine"):
        start = datetime.combine(on_day, time.min, tzinfo=tz)
        end = datetime.combine(on_day, time.max, tzinfo=tz)
        return start.astimezone(timezone.utc), end.astimezone(timezone.utc), False

    pattern = (task.get("recurrence_pattern") or "").strip().lower()
    anchor = on_day
    due_raw = task.get("due_date")
    due_dt = dokim_signals._parse_optional_utc(due_raw)
    due_day = due_dt.astimezone(tz).date() if due_dt else None
    if due_day and due_day < on_day:
        anchor = due_day

    if pattern == "weekly":
        monday = anchor - timedelta(days=anchor.weekday())
        start = datetime.combine(monday, time.min, tzinfo=tz)
        end = datetime.combine(monday + timedelta(days=6), time.max, tzinfo=tz)
    else:
        start = datetime.combine(anchor, time.min, tzinfo=tz)
        end = datetime.combine(anchor, time.max, tzinfo=tz)

    if due_day:
        due_end = datetime.combine(due_day, time.max, tzinfo=tz)
        if due_end < end:
            end = due_end
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc), True


def routine_period_day_windows(
    task: Mapping[str, Any],
    now_utc: datetime,
) -> List[Tuple[datetime, datetime]]:
    """UTC windows for each local day of a routine's current period, through ``now``.

    The period is the same one ``routines.window`` uses for progress: Monday–Sunday for a weekly
    routine, or the creation-anchored block for an interval. Days after ``now`` are omitted.
    Records from before ``tasks.created_at`` stay inside the window when they fall in this period.
    """
    routine = task.get("routine")
    if not isinstance(routine, Mapping):
        return []
    tz = _task_timezone(task)
    created = dokim_signals._parse_optional_utc(task.get("created_at")) or now_utc
    period_start, period_end, _target = routines.window(routine, created, now_utc)
    first = period_start.astimezone(tz).date()
    last = (period_end.astimezone(tz) - timedelta(microseconds=1)).date()
    today = now_utc.astimezone(tz).date()
    if today < last:
        last = today
    windows: List[Tuple[datetime, datetime]] = []
    day = first
    while day <= last:
        start = datetime.combine(day, time.min, tzinfo=tz)
        end = datetime.combine(day, time.max, tzinfo=tz)
        if routines.in_range(routine, start):
            windows.append((start.astimezone(timezone.utc), end.astimezone(timezone.utc)))
        day += timedelta(days=1)
    return windows


def _routine_period_done(cur, task: Mapping[str, Any], now_utc: datetime) -> Tuple[int, int]:
    """Return ``(distinct local days already completed, period target)``."""
    routine = task.get("routine") or {}
    created = dokim_signals._parse_optional_utc(task.get("created_at")) or now_utc
    start, end, target = routines.window(routine, created, now_utc)
    cur.execute(
        """SELECT completed_at FROM public.task_completions
           WHERE task_id = %s AND completed_at >= %s AND completed_at < %s""",
        (int(task["id"]), start, end),
    )
    stamps = [row["completed_at"] for row in cur.fetchall()]
    state = routines.progress(routine, created, now_utc, stamps)
    return int(state["done"]), int(target)


def _claimed_external_keys(
    cur,
    *,
    owner_id: int,
    task_id: int,
    exclude_completion_id: Optional[int] = None,
) -> set[Tuple[str, str]]:
    """Return ``(source, external_id)`` pairs already backing another completion of ``task_id``."""
    if exclude_completion_id is None:
        cur.execute(
            """SELECT e.source, e.external_id
               FROM public.evidence e
               JOIN public.completion_evidence ce ON ce.evidence_id = e.id
               JOIN public.task_completions c ON c.id = ce.completion_id
               WHERE e.owner_id = %s AND c.task_id = %s AND e.external_id IS NOT NULL""",
            (int(owner_id), int(task_id)),
        )
    else:
        cur.execute(
            """SELECT e.source, e.external_id
               FROM public.evidence e
               JOIN public.completion_evidence ce ON ce.evidence_id = e.id
               JOIN public.task_completions c ON c.id = ce.completion_id
               WHERE e.owner_id = %s AND c.task_id = %s AND c.id <> %s AND e.external_id IS NOT NULL""",
            (int(owner_id), int(task_id), int(exclude_completion_id)),
        )
    return {(r["source"], r["external_id"]) for r in cur.fetchall()}


def _backoff_minutes(attempts_before: int) -> int:
    # 5, 10, 20, 40, 60, 60, ...
    return min(60, 5 * (2 ** min(max(0, int(attempts_before)), 4)))


def _collect_degraded_providers(
    provider_health: Mapping[str, Mapping[str, Any]],
    target_providers: Optional[Sequence[str]],
    precedence_map: Optional[Mapping[str, dokim_precedence.ResolvedPrecedence]] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Inspect health of target/primary providers and return ``(health_state, degraded_list)``."""
    check_ids: List[str] = []
    if target_providers is not None:
        for pid in target_providers:
            if pid and pid != "*" and pid not in check_ids:
                check_ids.append(pid)
    if precedence_map:
        for prec in precedence_map.values():
            if prec.providers and prec.providers[0] not in check_ids:
                check_ids.append(prec.providers[0])

    degraded: List[Dict[str, Any]] = []
    for pid in check_ids:
        info = provider_health.get(pid)
        if info and not info.get("healthy", True):
            degraded.append({
                "provider_id": pid,
                "health_state": info["health_state"],
                "last_health_status": info.get("last_health_status"),
                "last_health_detail": info.get("last_health_detail"),
            })

    if not degraded:
        return "healthy", []
    if any(d["health_state"] == "non_functional" for d in degraded):
        return "non_functional", degraded
    return "degraded", degraded


def _evaluate_declarative_rule(
    cur,
    *,
    owner_id: int,
    task: Mapping[str, Any],
    rule: Mapping[str, Any],
    window_start: datetime,
    window_end: datetime,
    claimed: set[Tuple[str, str]],
    precedence_map: Optional[Mapping[str, dokim_precedence.ResolvedPrecedence]],
) -> dokim_rules.EvaluationResult:
    providers_filter = dokim_rules.rule_providers(rule)
    signals = dokim_signals.fetch_signals(
        owner_id=owner_id,
        window_start=window_start,
        window_end=window_end,
        provider_ids=sorted(providers_filter) if providers_filter is not None else None,
        cursor=cur,
    )
    if claimed:
        signals = [
            s for s in signals
            if not (s.external_id and (s.provider_id, s.external_id) in claimed)
        ]
    return dokim_rules.evaluate_rule(
        rule,
        signals,
        precedence=precedence_map or None,
    )


def _evaluate_resolved_with_health(
    cur,
    *,
    owner_id: int,
    task: Mapping[str, Any],
    resolved: dokim_rules.ResolvedRule,
    window_start: datetime,
    window_end: datetime,
    exclude_completion_id: Optional[int] = None,
) -> Tuple[bool, int, str, List[Dict[str, Any]], Optional[str], str, Dict[str, Any]]:
    """Evaluate a resolved rule with provider health awareness and automatic fallback.

    Returns ``(matched, quality, rationale, evidence_items, matched_provider_id, skill_name, health_meta)``.
    """
    provider_health = dokim_signals.fetch_provider_health(owner_id, cursor=cur)

    if resolved.legacy_verifier:
        done, quality, summary, ev = dokim_signals.evaluate_legacy_verifier(
            resolved.legacy_verifier,
            task,
            window_start,
            window_end,
        )
        legacy_prov = "whoop" if resolved.legacy_verifier.startswith("whoop_") else resolved.legacy_verifier
        health_state, degraded = _collect_degraded_providers(provider_health, [legacy_prov])
        if done:
            items = [ev] if ev else []
            matched_provider = (ev.get("source") if isinstance(ev, Mapping) else None) or resolved.legacy_verifier
            return (
                True,
                (quality if quality is not None else 3),
                summary,
                items,
                matched_provider,
                resolved.legacy_verifier,
                {"health_state": health_state, "degraded_providers": degraded, "used_fallback": False},
            )
        if degraded:
            summary = f"{health_state}: missing source data from {degraded[0]['provider_id']} ({degraded[0]['last_health_status']}); {summary}"
        return (
            False,
            3,
            summary,
            [],
            None,
            resolved.legacy_verifier,
            {"health_state": health_state, "degraded_providers": degraded, "used_fallback": False},
        )

    claimed = _claimed_external_keys(
        cur,
        owner_id=owner_id,
        task_id=int(task["id"]),
        exclude_completion_id=exclude_completion_id,
    )
    sig_types = [str(c["signal"]) for c in (resolved.rule.get("clauses") or []) if c.get("signal")]
    precedence_map = dokim_precedence.resolve_precedence_map_for_task(
        cur,
        task,
        owner_id,
        sig_types or ["*"],
    )
    providers_filter = dokim_rules.rule_providers(resolved.rule)
    health_state, degraded = _collect_degraded_providers(
        provider_health,
        sorted(providers_filter) if providers_filter is not None else None,
        precedence_map,
    )

    res = _evaluate_declarative_rule(
        cur,
        owner_id=owner_id,
        task=task,
        rule=resolved.rule,
        window_start=window_start,
        window_end=window_end,
        claimed=claimed,
        precedence_map=precedence_map,
    )
    if res.matched:
        evidence_items = [s.to_evidence_dict() for s in res.matched_signals]
        used_fallback = bool(degraded and res.provider_id and all(d["provider_id"] != res.provider_id for d in degraded))
        rationale = res.rationale
        if used_fallback:
            degraded_desc = ", ".join(f"{d['provider_id']} ({d['last_health_status']})" for d in degraded)
            rationale = f"{rationale} [fallback: {degraded_desc} -> used {res.provider_id}]"
        return (
            True,
            res.quality,
            rationale,
            evidence_items,
            res.provider_id,
            resolved.rule_name,
            {
                "health_state": health_state,
                "degraded_providers": degraded,
                "used_fallback": used_fallback,
                "fallback_provider": res.provider_id if used_fallback else None,
            },
        )

    # Primary rule did not match; if a primary provider is unhealthy, try configured fallback rule/provider.
    if degraded:
        fallback_candidates: List[Dict[str, Any]] = []
        if isinstance(resolved.rule.get("fallback"), Mapping):
            fallback_candidates.append(dict(resolved.rule["fallback"]))
        if resolved.rule.get("fallback_provider") is not None:
            fp = resolved.rule["fallback_provider"]
            fp_list = [fp] if isinstance(fp, str) else list(fp)
            fallback_candidates.append(dokim_rules.rule_with_fallback_providers(resolved.rule, fp_list))
        for prec in precedence_map.values():
            if prec.mode == "fallback" and len(prec.providers) > 1:
                healthy_backups = [
                    p for p in prec.providers[1:]
                    if provider_health.get(p, {}).get("healthy", True)
                ]
                if healthy_backups:
                    fallback_candidates.append(dokim_rules.rule_with_fallback_providers(resolved.rule, healthy_backups))
                    break

        for fb_rule in fallback_candidates:
            fb_res = _evaluate_declarative_rule(
                cur,
                owner_id=owner_id,
                task=task,
                rule=fb_rule,
                window_start=window_start,
                window_end=window_end,
                claimed=claimed,
                precedence_map=precedence_map,
            )
            if fb_res.matched:
                evidence_items = [s.to_evidence_dict() for s in fb_res.matched_signals]
                degraded_desc = ", ".join(f"{d['provider_id']} ({d['last_health_status']})" for d in degraded)
                rationale = f"{fb_res.rationale} [fallback: {degraded_desc} -> used {fb_res.provider_id}]"
                return (
                    True,
                    fb_res.quality,
                    rationale,
                    evidence_items,
                    fb_res.provider_id,
                    resolved.rule_name,
                    {
                        "health_state": health_state,
                        "degraded_providers": degraded,
                        "used_fallback": True,
                        "fallback_provider": fb_res.provider_id,
                    },
                )

    rationale = res.rationale
    if degraded:
        degraded_desc = ", ".join(f"{d['provider_id']} ({d['last_health_status']})" for d in degraded)
        rationale = f"{health_state}: missing source data from {degraded_desc}; {rationale}"
    return (
        False,
        res.quality,
        rationale,
        [],
        None,
        resolved.rule_name,
        {"health_state": health_state, "degraded_providers": degraded, "used_fallback": False},
    )


def _evaluate_resolved(
    cur,
    *,
    owner_id: int,
    task: Mapping[str, Any],
    resolved: dokim_rules.ResolvedRule,
    window_start: datetime,
    window_end: datetime,
    exclude_completion_id: Optional[int] = None,
) -> Tuple[bool, int, str, List[Dict[str, Any]], Optional[str], str]:
    """Evaluate a resolved rule (declarative or legacy).

    Returns ``(matched, quality, rationale, evidence_items, matched_provider_id, skill_name)``.
    """
    matched, quality, rationale, items, prov, skill, _ = _evaluate_resolved_with_health(
        cur,
        owner_id=owner_id,
        task=task,
        resolved=resolved,
        window_start=window_start,
        window_end=window_end,
        exclude_completion_id=exclude_completion_id,
    )
    return matched, quality, rationale, items, prov, skill


def _has_completion_in_window(
    cur,
    task_id: int,
    window_start: datetime,
    window_end: datetime,
    *,
    grace: bool,
    is_one_off: bool = False,
) -> bool:
    if is_one_off:
        cur.execute(
            "SELECT 1 FROM public.task_completions WHERE task_id = %s LIMIT 1",
            (int(task_id),),
        )
        return cur.fetchone() is not None
    grace_end = window_end + (window_end - window_start) if grace else window_end
    cur.execute(
        """SELECT 1 FROM public.task_completions
           WHERE task_id = %s AND completed_at >= %s AND completed_at <= %s
           LIMIT 1""",
        (int(task_id), window_start, grace_end),
    )
    return cur.fetchone() is not None


def _proactive_completion_time(window_start: datetime, window_end: datetime, now_utc: datetime) -> datetime:
    if window_start <= now_utc <= window_end:
        return now_utc
    return min(now_utc, window_end)


def _record_proactive_completion(
    cur,
    *,
    task: Mapping[str, Any],
    owner_id: int,
    resolved: dokim_rules.ResolvedRule,
    quality: int,
    rationale: str,
    evidence_items: Sequence[Mapping[str, Any]],
    matched_provider: str,
    skill_name: str,
    at: datetime,
) -> Dict[str, Any]:
    from utils import dharma

    primary_ev = evidence_items[0] if evidence_items else None
    ev_model = CompletionEvidence.model_validate(primary_ev) if primary_ev else None
    data = CompletionData(notes=f"auto: {rationale}", quality=quality, evidence=ev_model)
    result = dharma.complete_task_record(
        int(task["id"]),
        data,
        cursor=cur,
        owner=int(owner_id),
        source=dharma.VERIFIER,
        at=at,
        actor={"kind": "verifier", "verifier": skill_name, "provider_id": matched_provider},
    )
    if result.get("completion_id") and not str(result.get("message", "")).startswith("Already recorded"):
        evidence_ids = [str(result["evidence_id"])] if result.get("evidence_id") else []
        # Link any additional matched signals (e.g. match='all' rules)
        for extra_item in evidence_items[1:]:
            proof = evidence_store.record(cur, int(owner_id), int(task["id"]), extra_item)
            evidence_store.link(cur, int(result["completion_id"]), proof["id"])
            if str(proof["id"]) not in evidence_ids:
                evidence_ids.append(str(proof["id"]))
        dokim.assess(
            cur,
            completion_id=int(result["completion_id"]),
            task_id=int(task["id"]),
            tier="dynamic",
            policy=resolved.snapshot(),
            actor=f"verifier:{skill_name}",
            skill=skill_name,
            skill_version="1.0",
            verdict="accepted",
            credit_state="verified",
            rationale=rationale,
            confidence=1.0,
            inputs={
                "evidence": evidence_ids,
                "provider_id": matched_provider,
                "window_end": at.isoformat(),
            },
        )
        result["credit_state"] = "verified"
    return result


def run_dokim_checks(
    conn: Optional[Database] = None,
    owner_id: int = 1,
    *,
    provider_id: Optional[str] = None,
    task_id: Optional[int] = None,
    now: Optional[Any] = None,
    proactive: bool = True,
    dry_run: bool = False,
    force_due: bool = False,
    tier: str = "deterministic",
) -> Dict[str, Any]:
    """Process due ``public.dokim_checks`` rows and optionally run a proactive auto-complete sweep.

    Executes a single cheap SQL pre-flight eligibility scan before fetching telemetry signals or
    invoking verifiers, short-circuiting cleanly as a no-op when no eligible work exists.
    """
    from utils import dharma, exams, guide_exams  # these import this module

    clean_tier = str(tier or "deterministic").strip().lower()
    if clean_tier not in VALID_RUNNER_TIERS:
        raise ValueError(f"Invalid Dokim runner tier {tier!r}; expected one of {sorted(VALID_RUNNER_TIERS)}")

    database = default_db if conn is None else conn
    now_utc = dokim_signals.ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    clean_provider = provider_id.strip() if isinstance(provider_id, str) and provider_id.strip() else None

    if not dry_run and clean_tier != "agentic" and clean_provider in (None, exams.PROVIDER):
        # Exams a guide wrote leave no signal to match, so they have their own pass.
        try:
            guide_exams.settle(int(owner_id), task_id=task_id, now=now_utc, database=database)
        except Exception as exc:  # noqa: BLE001 - never hold up the checks
            print(f"[WARN] guide exams not settled: {type(exc).__name__}")

    results: List[Dict[str, Any]] = []
    counts = {
        "checked": 0,
        "verified": 0,
        "pending": 0,
        "expired": 0,
        "skipped": 0,
        "failed": 0,
        "degraded": 0,
        "proactive_completed": 0,
    }

    preflight = preflight_dokim_eligibility(
        database,
        int(owner_id),
        task_id=task_id,
        now_utc=now_utc,
        proactive=bool(proactive),
        force_due=bool(force_due),
    )
    if not preflight["eligible"]:
        return {
            "ok": True,
            "owner_id": int(owner_id),
            "provider_id": clean_provider,
            "task_id": int(task_id) if task_id is not None else None,
            "proactive": bool(proactive),
            "dry_run": bool(dry_run),
            "tier": clean_tier,
            "eligible": False,
            "short_circuited": True,
            "preflight": preflight,
            **counts,
            "results": results,
        }

    # ------------------------------------------------------------------
    # Pass 1: Process due pending checks in public.dokim_checks
    # ------------------------------------------------------------------
    pending_ids: List[int] = []
    if preflight["has_pending_checks"]:
        clauses = ["owner_id = %s", "status = 'pending'"]
        params: List[Any] = [int(owner_id)]
        if not force_due:
            clauses.append("next_run_at <= %s")
            params.append(now_utc)
        if task_id is not None:
            clauses.append("task_id = %s")
            params.append(int(task_id))

        pending_ids = [
            int(r["id"])
            for r in database.query(
                f"SELECT id FROM public.dokim_checks WHERE {' AND '.join(clauses)} "
                "ORDER BY next_run_at ASC, id ASC",
                tuple(params),
            )
        ]

    for check_id in pending_ids:
        with database.cursor() as cur:
            # Read the check without locking so its locks are taken in the same
            # order as a hard delete's FK cascade: task_completions before
            # dokim_checks. Locking the check row first inverts with a concurrent
            # completion delete, which holds the completion while its cascade
            # deletes the check (OMNI-172).
            cur.execute("SELECT * FROM public.dokim_checks WHERE id = %s", (check_id,))
            check = cur.fetchone()
            if not check or check["status"] != "pending":
                continue

            comp = None
            if check["completion_id"] is not None:
                # Lock the completion before the check, matching the cascade order.
                cur.execute(
                    "SELECT id, task_id, credit_state, points, completed_at "
                    "FROM public.task_completions WHERE id = %s FOR UPDATE",
                    (check["completion_id"],),
                )
                comp = cur.fetchone()
                if not comp:
                    # The completion is gone; its cascade removed this check too.
                    continue

            # Now claim the check row and re-read it under the lock. A concurrent
            # delete may have removed it while we were locking the completion.
            cur.execute("SELECT * FROM public.dokim_checks WHERE id = %s FOR UPDATE", (check_id,))
            check = cur.fetchone()
            if not check or check["status"] != "pending":
                continue

            cur.execute("SELECT * FROM public.tasks WHERE id = %s", (check["task_id"],))
            task = cur.fetchone()
            if not task:
                if not dry_run:
                    cur.execute(
                        "UPDATE public.dokim_checks SET status='skipped', last_error='task deleted', updated_at=NOW() WHERE id=%s",
                        (check_id,),
                    )
                counts["skipped"] += 1
                results.append({"kind": "check", "check_id": check_id, "status": "skipped", "detail": "task deleted"})
                continue

            if comp is not None and comp["credit_state"] == "verified":
                if not dry_run:
                    cur.execute(
                        "UPDATE public.dokim_checks SET status='skipped', last_error='completion already verified', updated_at=NOW() WHERE id=%s",
                        (check_id,),
                    )
                counts["skipped"] += 1
                results.append({
                    "kind": "check",
                    "check_id": check_id,
                    "task_id": int(task["id"]),
                    "completion_id": int(comp["id"]),
                    "status": "skipped",
                    "detail": "completion already verified",
                })
                continue

            resolved = dokim_rules.ResolvedRule.from_snapshot(check.get("rule_snapshot") or {})
            if resolved is None:
                resolved = dokim_rules.resolve_task_rule(cur, task, int(owner_id))
            if resolved is None:
                if not dry_run:
                    cur.execute(
                        "UPDATE public.dokim_checks SET status='skipped', last_error='no verification rule', updated_at=NOW() WHERE id=%s",
                        (check_id,),
                    )
                counts["skipped"] += 1
                results.append({
                    "kind": "check",
                    "check_id": check_id,
                    "task_id": int(task["id"]),
                    "status": "skipped",
                    "detail": "no verification rule",
                })
                continue

            if not _tier_allows_rule(clean_tier, resolved):
                continue

            # If filtering to one provider, leave unrelated pending checks untouched.
            if clean_provider is not None:
                check_prov = check.get("provider_id")
                matches_check_prov = (check_prov is not None and check_prov == clean_provider)
                matches_rule_prov = dokim_rules.rule_matches_provider(
                    resolved.rule, clean_provider, legacy_verifier=resolved.legacy_verifier
                )
                if not (matches_check_prov or matches_rule_prov):
                    continue

            counts["checked"] += 1
            ws = dokim_signals.ensure_utc(check["window_start"])
            we = dokim_signals.ensure_utc(check["window_end"])

            try:
                matched, quality, rationale, evidence_items, matched_provider, skill_name, health_meta = _evaluate_resolved_with_health(
                    cur,
                    owner_id=int(owner_id),
                    task=task,
                    resolved=resolved,
                    window_start=ws,
                    window_end=we,
                    exclude_completion_id=int(comp["id"]) if comp is not None else None,
                )
            except Exception as exc:  # noqa: BLE001
                next_attempts = int(check["attempts"]) + 1
                err_msg = f"evaluation error: {exc}"
                new_status = "failed" if next_attempts >= int(check["max_attempts"]) else "pending"
                next_run = now_utc + timedelta(minutes=_backoff_minutes(check["attempts"]))
                if not dry_run:
                    cur.execute(
                        "UPDATE public.dokim_checks SET status=%s, attempts=%s, next_run_at=%s, last_error=%s, updated_at=NOW() WHERE id=%s",
                        (new_status, next_attempts, next_run, err_msg, check_id),
                    )
                counts["failed" if new_status == "failed" else "pending"] += 1
                results.append({
                    "kind": "check",
                    "check_id": check_id,
                    "task_id": int(task["id"]),
                    "completion_id": int(comp["id"]) if comp else None,
                    "status": new_status,
                    "detail": err_msg,
                })
                continue

            if health_meta.get("health_state") != "healthy":
                counts["degraded"] += 1

            updated_snap = dict(check.get("rule_snapshot") or {})
            updated_snap["health_state"] = health_meta.get("health_state", "healthy")
            updated_snap["degraded_providers"] = list(health_meta.get("degraded_providers") or [])
            updated_snap["used_fallback"] = bool(health_meta.get("used_fallback"))

            if matched and comp is not None:
                if dry_run:
                    counts["verified"] += 1
                    results.append({
                        "kind": "check",
                        "check_id": check_id,
                        "task_id": int(task["id"]),
                        "completion_id": int(comp["id"]),
                        "provider_id": matched_provider,
                        "status": "would_verify",
                        "quality": quality,
                        "detail": rationale,
                        "health_state": health_meta.get("health_state", "healthy"),
                        "used_fallback": bool(health_meta.get("used_fallback")),
                    })
                    continue

                try:
                    corr = dokim.corroborate(
                        cur,
                        int(comp["id"]),
                        owner_id=int(owner_id),
                        provider_id=matched_provider or clean_provider or skill_name,
                        evidence_items=evidence_items,
                        policy=resolved.snapshot(),
                        rationale=rationale,
                        skill=skill_name,
                        inputs={
                            "check_id": check_id,
                            "window_start": ws.isoformat(),
                            "window_end": we.isoformat(),
                            "quality": quality,
                            "health_state": health_meta.get("health_state", "healthy"),
                            "degraded_providers": list(health_meta.get("degraded_providers") or []),
                            "used_fallback": bool(health_meta.get("used_fallback")),
                        },
                    )
                except dokim.EvidenceAlreadyClaimed as exc:
                    next_attempts = int(check["attempts"]) + 1
                    deadline = we + timedelta(hours=resolved.grace_hours)
                    expired = now_utc > deadline or next_attempts >= int(check["max_attempts"])
                    new_status = "expired" if expired else "pending"
                    next_run = now_utc + timedelta(minutes=_backoff_minutes(check["attempts"]))
                    cur.execute(
                        "UPDATE public.dokim_checks SET status=%s, attempts=%s, next_run_at=%s, last_error=%s, updated_at=NOW() WHERE id=%s",
                        (new_status, next_attempts, next_run, str(exc), check_id),
                    )
                    counts[new_status] += 1
                    results.append({
                        "kind": "check",
                        "check_id": check_id,
                        "task_id": int(task["id"]),
                        "completion_id": int(comp["id"]),
                        "status": new_status,
                        "detail": str(exc),
                    })
                    continue

                cur.execute(
                    """UPDATE public.dokim_checks
                       SET status = 'verified',
                           provider_id = %s,
                           attempts = attempts + 1,
                           assessment_id = %s,
                           rule_snapshot = %s,
                           last_error = NULL,
                           updated_at = NOW()
                       WHERE id = %s""",
                    (matched_provider or check.get("provider_id"), corr["assessment_id"], Json(updated_snap), check_id),
                )
                counts["verified"] += 1
                results.append({
                    "kind": "check",
                    "check_id": check_id,
                    "task_id": int(task["id"]),
                    "completion_id": int(comp["id"]),
                    "assessment_id": corr["assessment_id"],
                    "evidence_id": corr["evidence_id"],
                    "provider_id": matched_provider,
                    "status": "verified",
                    "credit_state": "verified",
                    "points": corr["points"],
                    "quality": quality,
                    "detail": rationale,
                    "health_state": health_meta.get("health_state", "healthy"),
                    "degraded_providers": list(health_meta.get("degraded_providers") or []),
                    "used_fallback": bool(health_meta.get("used_fallback")),
                })
            else:
                next_attempts = int(check["attempts"]) + 1
                deadline = we + timedelta(hours=resolved.grace_hours)
                expired = now_utc > deadline or next_attempts >= int(check["max_attempts"])
                new_status = "expired" if expired else "pending"
                next_run = min(deadline, now_utc + timedelta(minutes=_backoff_minutes(check["attempts"])))
                if not dry_run:
                    cur.execute(
                        """UPDATE public.dokim_checks
                           SET status = %s,
                               attempts = %s,
                               next_run_at = %s,
                               rule_snapshot = %s,
                               last_error = %s,
                               updated_at = NOW()
                           WHERE id = %s""",
                        (new_status, next_attempts, next_run, Json(updated_snap), rationale, check_id),
                    )
                counts[new_status] += 1
                results.append({
                    "kind": "check",
                    "check_id": check_id,
                    "task_id": int(task["id"]),
                    "completion_id": int(comp["id"]) if comp else None,
                    "status": new_status,
                    "attempts": next_attempts,
                    "detail": rationale,
                    "health_state": health_meta.get("health_state", "healthy"),
                    "degraded_providers": list(health_meta.get("degraded_providers") or []),
                    "used_fallback": False,
                })

    # ------------------------------------------------------------------
    # Pass 2: Proactive sweep for active tasks (recurring, routine, or one-off)
    # ------------------------------------------------------------------
    if proactive and preflight["has_proactive_candidates"]:
        t_clauses = [
            "is_active = TRUE",
            "(assigned_to = %s OR assigned_to IS NULL)",
        ]
        t_params: List[Any] = [int(owner_id)]
        if task_id is not None:
            t_clauses.append("id = %s")
            t_params.append(int(task_id))

        candidate_tasks = database.query(
            f"SELECT * FROM public.tasks WHERE {' AND '.join(t_clauses)} ORDER BY id ASC",
            tuple(t_params),
        )

        for task in candidate_tasks:
            with database.cursor() as cur:
                resolved = dokim_rules.resolve_task_rule(cur, task, int(owner_id))
                if resolved is None or not resolved.auto_complete:
                    continue
                if not _tier_allows_rule(clean_tier, resolved):
                    continue
                if clean_provider is not None and not dokim_rules.rule_matches_provider(
                    resolved.rule, clean_provider, legacy_verifier=resolved.legacy_verifier
                ):
                    continue

                is_one_off = not bool(task.get("is_recurring")) and task.get("routine") is None
                if task.get("routine"):
                    windows = routine_period_day_windows(task, now_utc)
                    done, quota = _routine_period_done(cur, task, now_utc)
                    use_grace = False
                else:
                    window_start, window_end, use_grace = proactive_window_for_task(task, now_utc)
                    windows = [(window_start, window_end)]
                    done, quota = 0, None
                projected = done
                reported_degraded = False

                for ws, we in windows:
                    if quota is not None and projected >= quota:
                        break
                    if _has_completion_in_window(
                        cur, int(task["id"]), ws, we, grace=use_grace, is_one_off=is_one_off
                    ):
                        continue

                    matched, quality, rationale, evidence_items, matched_provider, skill_name, health_meta = _evaluate_resolved_with_health(
                        cur,
                        owner_id=int(owner_id),
                        task=task,
                        resolved=resolved,
                        window_start=ws,
                        window_end=we,
                        exclude_completion_id=None,
                    )
                    if health_meta.get("health_state") != "healthy" and not reported_degraded:
                        counts["degraded"] += 1
                        reported_degraded = True
                    if not matched:
                        continue

                    from utils.session_claims import SessionAlreadyClaimed, participation_blocked
                    blocked = participation_blocked(cur, int(owner_id), int(task["id"]), evidence_items)
                    if blocked:
                        counts["skipped"] += 1
                        results.append({
                            "kind": "proactive",
                            "task_id": int(task["id"]),
                            "task_title": task["title"],
                            "status": "skipped",
                            "detail": blocked,
                        })
                        continue

                    if dry_run:
                        counts["proactive_completed"] += 1
                        projected += 1
                        results.append({
                            "kind": "proactive",
                            "task_id": int(task["id"]),
                            "task_title": task["title"],
                            "provider_id": matched_provider,
                            "status": "would_complete",
                            "quality": quality,
                            "detail": rationale,
                        })
                        continue

                    try:
                        outcome = _record_proactive_completion(
                            cur,
                            task=task,
                            owner_id=int(owner_id),
                            resolved=resolved,
                            quality=quality,
                            rationale=rationale,
                            evidence_items=evidence_items,
                            matched_provider=matched_provider or clean_provider or skill_name,
                            skill_name=skill_name,
                            at=_proactive_completion_time(ws, we, now_utc),
                        )
                    except dharma.DharmaError as exc:
                        counts["skipped"] += 1
                        results.append({
                            "kind": "proactive",
                            "task_id": int(task["id"]),
                            "task_title": task["title"],
                            "status": "skipped",
                            "detail": str(exc.detail),
                        })
                        continue
                    except SessionAlreadyClaimed as exc:
                        counts["skipped"] += 1
                        results.append({
                            "kind": "proactive",
                            "task_id": int(task["id"]),
                            "task_title": task["title"],
                            "status": "skipped",
                            "detail": str(exc),
                        })
                        continue

                    if str(outcome.get("message", "")).startswith("Already recorded"):
                        counts["skipped"] += 1
                        results.append({
                            "kind": "proactive",
                            "task_id": int(task["id"]),
                            "task_title": task["title"],
                            "status": "skipped",
                            "detail": outcome["message"],
                        })
                        if outcome.get("message") == "Already recorded":
                            break
                        continue

                    from utils.session_claims import claim_participation
                    claim_participation(
                        cur, int(owner_id), int(task["id"]), evidence_items,
                        completion_id=outcome.get("completion_id"),
                    )
                    counts["proactive_completed"] += 1
                    projected += 1
                    results.append({
                        "kind": "proactive",
                        "task_id": int(task["id"]),
                        "task_title": task["title"],
                        "completion_id": outcome.get("completion_id"),
                        "evidence_id": str(outcome["evidence_id"]) if outcome.get("evidence_id") else None,
                        "provider_id": matched_provider,
                        "status": "completed",
                        "credit_state": "verified",
                        "points": outcome.get("points_earned", 0),
                        "quality": quality,
                        "detail": rationale,
                    })

    return {
        "ok": True,
        "owner_id": int(owner_id),
        "provider_id": clean_provider,
        "task_id": int(task_id) if task_id is not None else None,
        "proactive": bool(proactive),
        "dry_run": bool(dry_run),
        "tier": clean_tier,
        "eligible": True,
        "short_circuited": False,
        "preflight": preflight,
        **counts,
        "results": results,
    }

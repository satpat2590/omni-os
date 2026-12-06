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
   - Never duplicates a completion if one already exists in the current window.
   - If matching telemetry exists, creates a verified completion via the single writer
     ``main.complete_task_record(..., source="verifier")`` plus a ``dynamic`` assessment.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import zoneinfo

from fastapi import HTTPException

from . import dokim, dokim_precedence, dokim_rules, dokim_signals, evidence as evidence_store
from .data import CompletionData, CompletionEvidence
from .db import Database, db as default_db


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
    """Return ``(window_start_utc, window_end_utc, use_grace)`` for a proactive task sweep."""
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
    if resolved.legacy_verifier:
        done, quality, summary, ev = dokim_signals.evaluate_legacy_verifier(
            resolved.legacy_verifier,
            task,
            window_start,
            window_end,
        )
        if not done:
            return False, 3, summary, [], None, resolved.legacy_verifier
        items = [ev] if ev else []
        matched_provider = (ev.get("source") if isinstance(ev, Mapping) else None) or resolved.legacy_verifier
        return True, (quality if quality is not None else 3), summary, items, matched_provider, resolved.legacy_verifier

    providers_filter = dokim_rules.rule_providers(resolved.rule)
    signals = dokim_signals.fetch_signals(
        owner_id=owner_id,
        window_start=window_start,
        window_end=window_end,
        provider_ids=sorted(providers_filter) if providers_filter is not None else None,
        cursor=cur,
    )

    claimed = _claimed_external_keys(
        cur,
        owner_id=owner_id,
        task_id=int(task["id"]),
        exclude_completion_id=exclude_completion_id,
    )
    if claimed:
        signals = [
            s for s in signals
            if not (s.external_id and (s.provider_id, s.external_id) in claimed)
        ]

    sig_types = [str(c["signal"]) for c in (resolved.rule.get("clauses") or []) if c.get("signal")]
    precedence_map = dokim_precedence.resolve_precedence_map_for_task(
        cur,
        task,
        owner_id,
        sig_types or ["*"],
    )
    res = dokim_rules.evaluate_rule(
        resolved.rule,
        signals,
        precedence=precedence_map or None,
    )
    if not res.matched:
        return False, res.quality, res.rationale, [], None, resolved.rule_name
    evidence_items = [s.to_evidence_dict() for s in res.matched_signals]
    return True, res.quality, res.rationale, evidence_items, res.provider_id, resolved.rule_name


def _has_completion_in_window(
    cur,
    task_id: int,
    window_start: datetime,
    window_end: datetime,
    *,
    grace: bool,
) -> bool:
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
    import main as main_module

    primary_ev = evidence_items[0] if evidence_items else None
    ev_model = CompletionEvidence.model_validate(primary_ev) if primary_ev else None
    data = CompletionData(notes=f"auto: {rationale}", quality=quality, evidence=ev_model)
    result = main_module.complete_task_record(
        int(task["id"]),
        data,
        cursor=cur,
        owner=int(owner_id),
        source=main_module.VERIFIER,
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
) -> Dict[str, Any]:
    """Process due ``public.dokim_checks`` rows and optionally run a proactive auto-complete sweep."""
    database = default_db if conn is None else conn
    now_utc = dokim_signals.ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    clean_provider = provider_id.strip() if isinstance(provider_id, str) and provider_id.strip() else None

    results: List[Dict[str, Any]] = []
    counts = {
        "checked": 0,
        "verified": 0,
        "pending": 0,
        "expired": 0,
        "skipped": 0,
        "failed": 0,
        "proactive_completed": 0,
    }

    # ------------------------------------------------------------------
    # Pass 1: Process due pending checks in public.dokim_checks
    # ------------------------------------------------------------------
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

            comp = None
            if check["completion_id"] is not None:
                cur.execute(
                    "SELECT id, task_id, credit_state, points, completed_at FROM public.task_completions WHERE id = %s",
                    (check["completion_id"],),
                )
                comp = cur.fetchone()
                if not comp:
                    if not dry_run:
                        cur.execute(
                            "UPDATE public.dokim_checks SET status='skipped', last_error='completion deleted', updated_at=NOW() WHERE id=%s",
                            (check_id,),
                        )
                    counts["skipped"] += 1
                    results.append({"kind": "check", "check_id": check_id, "status": "skipped", "detail": "completion deleted"})
                    continue
                if comp["credit_state"] == "verified":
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
                matched, quality, rationale, evidence_items, matched_provider, skill_name = _evaluate_resolved(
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
                           last_error = NULL,
                           updated_at = NOW()
                       WHERE id = %s""",
                    (matched_provider or check.get("provider_id"), corr["assessment_id"], check_id),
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
                               last_error = %s,
                               updated_at = NOW()
                           WHERE id = %s""",
                        (new_status, next_attempts, next_run, rationale, check_id),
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
                })

    # ------------------------------------------------------------------
    # Pass 2: Proactive sweep for active recurring/routine tasks
    # ------------------------------------------------------------------
    if proactive:
        t_clauses = [
            "is_active = TRUE",
            "(is_recurring = TRUE OR routine IS NOT NULL)",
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
                if clean_provider is not None and not dokim_rules.rule_matches_provider(
                    resolved.rule, clean_provider, legacy_verifier=resolved.legacy_verifier
                ):
                    continue

                ws, we, use_grace = proactive_window_for_task(task, now_utc)
                if _has_completion_in_window(cur, int(task["id"]), ws, we, grace=use_grace):
                    continue

                matched, quality, rationale, evidence_items, matched_provider, skill_name = _evaluate_resolved(
                    cur,
                    owner_id=int(owner_id),
                    task=task,
                    resolved=resolved,
                    window_start=ws,
                    window_end=we,
                    exclude_completion_id=None,
                )
                if not matched:
                    continue

                if dry_run:
                    counts["proactive_completed"] += 1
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
                except HTTPException as exc:
                    counts["skipped"] += 1
                    results.append({
                        "kind": "proactive",
                        "task_id": int(task["id"]),
                        "task_title": task["title"],
                        "status": "skipped",
                        "detail": str(exc.detail),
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
                    continue

                counts["proactive_completed"] += 1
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
        **counts,
        "results": results,
    }

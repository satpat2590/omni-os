"""Dokim's completion ledger, corroboration, check queue, and subtree rule CRUD (OMNI-126).

Assessments are append-only (migration 011). The latest one for a completion, by created_at and
then id, supersedes every earlier one; nothing is edited. ``assess`` appends a row and sets the
completion's ``credit_state`` to match it in the same transaction.

A task's trust policy lives in ``tasks.verification`` beside automated Dokim rules or the legacy
nightly verifier's name:

    {"verifier": "whoop_workout",                  # legacy device check (scripts/auto_verify.py)
     "accept": ["owner", "verifier", "agent"],     # who may complete it (default: everyone)
     "agent": {"sources": ["whoop", "apple_health"], "min_duration": 20},
     "confirm_above_quality": 4,                   # an agent's claim above this waits for the owner
     "automated": {"match": "any", "clauses": [...]}}

``judge`` is the static tier: it reads only the record (who checked in, the policy, the evidence
offered) and decides. ``corroborate`` is the dynamic tier: it attaches deduped telemetry proof to
an existing completion, enforces single-claim per (evidence_id, task_id), appends a ``dynamic``
assessment, and upgrades ``task_completions.credit_state`` to ``verified`` WITHOUT modifying or
double-awarding ``task_completions.points``.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence

from psycopg2.extras import Json

from . import dokim_rules, dokim_signals, evidence as evidence_store, rule_versions
from .db import Database, db

# The channel a completion came through (task_completions.source), as a policy names it.
ACTORS = {"self_report": "owner", "mcp": "agent", "rest": "agent", "verifier": "verifier"}
POLICY_KEYS = {"accept", "agent", "confirm_above_quality"}
VALID_CHECK_STATUSES = frozenset({"pending", "verified", "failed", "expired", "skipped"})


class Refused(PermissionError):
    """The task's policy does not let this channel complete it."""


class NotPending(ValueError):
    """The completion is not waiting for the owner, so there is nothing to confirm."""


class EvidenceAlreadyClaimed(ValueError):
    """The evidence record already backs a different completion of the same task."""


def latest_assessment(completion_id: int, *, cursor=None) -> Optional[Dict]:
    """The assessment that decides this completion's credit now, or None if it was never assessed."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(
            """SELECT * FROM public.dokim_assessments WHERE completion_id = %s
               ORDER BY created_at DESC, id DESC LIMIT 1""",
            (completion_id,),
        )
        return cur.fetchone()


def list_assessments(completion_id: int, *, owner_id: Optional[int] = None, cursor=None, database: Optional[Database] = None) -> List[Dict[str, Any]]:
    """Return every Dokim assessment for ``completion_id``, newest first.

    When ``owner_id`` is provided, verifies the completion exists and belongs to ``owner_id``
    (raising ``LookupError`` otherwise).
    """
    conn = db if database is None else database
    with (nullcontext(cursor) if cursor is not None else conn.cursor()) as cur:
        if owner_id is not None:
            cur.execute(
                """SELECT c.id FROM public.task_completions c
                   JOIN public.tasks t ON t.id = c.task_id
                   WHERE c.id = %s AND (t.assigned_to = %s OR t.assigned_to IS NULL)""",
                (int(completion_id), int(owner_id)),
            )
            if not cur.fetchone():
                raise LookupError("Unknown completion")
        cur.execute(
            """SELECT id, task_id, completion_id, tier, policy, actor, skill, skill_version,
                      inputs, verdict, confidence, rationale, transcript, idempotency_key, created_at
               FROM public.dokim_assessments
               WHERE completion_id = %s
               ORDER BY created_at DESC, id DESC""",
            (int(completion_id),),
        )
        rows = []
        for r in cur.fetchall():
            item = dict(r)
            if item.get("confidence") is not None:
                item["confidence"] = float(item["confidence"])
            rows.append(item)
        return rows


def policy_of(task) -> Optional[Dict]:
    """The task's trust policy, or None when its verification spec sets no policy keys."""
    spec = task.get("verification")
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            return None
    if isinstance(spec, dict) and POLICY_KEYS & spec.keys():
        return spec
    return None


def actor_kind(source: str) -> str:
    return ACTORS.get(source, "agent")


def admit(policy: Optional[Dict], source: str) -> None:
    """Refuse a check-in through a channel the policy does not accept."""
    accept = (policy or {}).get("accept")
    if accept is not None and actor_kind(source) not in accept:
        raise Refused(
            f"This task accepts check-ins from {', '.join(accept) or 'no one'}, "
            f"not from {actor_kind(source)}"
        )


def _duration(evidence: Optional[Dict]) -> Optional[float]:
    meta = (evidence or {}).get("meta")
    if not isinstance(meta, Mapping):
        return None
    for key in ("duration_min", "duration_minutes"):
        if isinstance(meta.get(key), (int, float)):
            return float(meta[key])
    return None


def judge(policy: Dict, *, source: str, quality: int, evidence: Optional[Dict]) -> Dict:
    """Static tier: decide a completion's credit from the record alone. Returns the verdict."""
    kind = actor_kind(source)
    if kind == "owner":
        return dict(verdict="accepted", credit_state="self_verified", rationale="the owner attested it")
    if kind == "verifier":
        return dict(verdict="accepted", credit_state="verified", rationale="a device verifier found evidence")
    rules, problems = policy.get("agent") or {}, []
    if not rules:
        problems.append("the policy names no evidence that verifies an agent's check-in")
    elif not evidence:
        problems.append("no evidence was offered")
    else:
        sources = rules.get("sources")
        if sources and evidence.get("source") not in sources:
            problems.append(f"evidence source {evidence.get('source')!r} is not one of {sources}")
        minimum, duration = rules.get("min_duration"), _duration(evidence)
        if minimum is not None and (duration is None or duration < minimum):
            problems.append(f"duration {duration if duration is not None else 'unknown'} is under {minimum} min")
    ceiling = policy.get("confirm_above_quality")
    if ceiling is not None and quality > ceiling:
        problems.append(f"quality {quality} is above {ceiling}, which the owner confirms")
    if problems:
        return dict(verdict="needs_owner", credit_state="unverified", rationale="; ".join(problems))
    return dict(verdict="accepted", credit_state="verified", rationale="evidence meets the task's agent policy")


def confirm(cur, completion_id: int, *, owner: int, actor: str) -> Dict:
    """The owner confirms a completion whose latest verdict is ``needs_owner``: append an accepted
    assessment that supersedes it, and the credit becomes ``self_verified`` (the owner attested it).
    Confirming again changes nothing; a completion that never waited for the owner is refused."""
    cur.execute(
        """SELECT c.id, c.task_id, t.verification FROM public.task_completions c
           JOIN public.tasks t ON t.id = c.task_id
           WHERE c.id = %s AND (t.assigned_to = %s OR t.assigned_to IS NULL) FOR UPDATE OF c""",
        (completion_id, owner),
    )
    row = cur.fetchone()
    if not row:
        raise LookupError("Unknown completion")
    latest = latest_assessment(completion_id, cursor=cur)
    key = f"static:owner_confirm:completion:{completion_id}"
    if latest and latest["idempotency_key"] == key:
        return dict(completion_id=completion_id, verdict="accepted", credit_state="self_verified")
    if not latest or latest["verdict"] != "needs_owner":
        raise NotPending("This completion is not waiting for the owner")
    assess(
        cur,
        completion_id=completion_id,
        task_id=row["task_id"],
        tier="static",
        policy=policy_of(row) or {},
        actor=actor,
        verdict="accepted",
        credit_state="self_verified",
        rationale="the owner confirmed it",
        inputs={"supersedes": latest["id"]},
        skill="owner_confirm",
        idempotency_key=key,
    )
    return dict(completion_id=completion_id, verdict="accepted", credit_state="self_verified")


def assess(
    cur,
    *,
    completion_id: int,
    task_id: int,
    tier: str,
    policy: Dict,
    actor: str,
    verdict: str,
    credit_state: str,
    rationale: str,
    inputs=None,
    skill=None,
    skill_version=None,
    confidence=None,
    idempotency_key=None,
) -> Optional[Dict]:
    """Append an assessment and make the completion's credit_state agree with it.

    The stored inputs cite the rule version this verdict was evaluated against. A replay with the
    same idempotency key leaves that citation untouched.
    """
    key = idempotency_key or f"{tier}:{skill or 'policy'}:completion:{completion_id}"
    payload = None if inputs is None else dict(inputs)
    if not (isinstance(payload, Mapping) and isinstance(payload.get("rule_version"), Mapping)):
        ref = rule_versions.cite(cur, task_id, policy if isinstance(policy, Mapping) else {})
        if ref:
            payload = dict(payload or {})
            payload["rule_version"] = ref
    stored_policy = dict(policy) if isinstance(policy, Mapping) else {}
    stored_policy.pop("rule_version", None)
    cur.execute(
        """INSERT INTO public.dokim_assessments(task_id, completion_id, tier, policy, actor, skill, skill_version,
                                                inputs, verdict, confidence, rationale, idempotency_key)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (idempotency_key) DO NOTHING RETURNING *""",
        (
            task_id,
            completion_id,
            tier,
            Json(stored_policy),
            actor,
            skill,
            skill_version,
            Json(payload) if payload is not None else None,
            verdict,
            confidence,
            rationale,
            key,
        ),
    )
    row = cur.fetchone()
    if row:
        cur.execute(
            "UPDATE public.task_completions SET credit_state=%s WHERE id=%s",
            (credit_state, completion_id),
        )
    return row


def corroborate(
    cur,
    completion_id: int,
    *,
    owner_id: int,
    provider_id: str,
    evidence_items: Sequence[Mapping[str, Any]] = (),
    evidence_item: Optional[Mapping[str, Any]] = None,
    policy: Mapping[str, Any],
    rationale: str,
    skill: str = "dokim_rule",
    skill_version: str = "1.0",
    confidence: Optional[float] = 1.0,
    inputs: Optional[Mapping[str, Any]] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Corroborate an existing completion with dynamic telemetry proof.

    - Locks the ``task_completions`` row ``FOR UPDATE``.
    - Records deduped proof version(s) in ``public.evidence`` via ``utils.evidence.record``.
    - Guards against double-claiming the same ``(source, external_id)`` across different completions
      of the same ``task_id`` (raises ``EvidenceAlreadyClaimed``), whatever version is recorded.
    - Links ``public.completion_evidence``.
    - Appends an idempotent ``dynamic`` row to ``public.dokim_assessments``.
    - Updates ``task_completions.credit_state = 'verified'`` WITHOUT changing ``points`` (the
      existing ``invalidate_atma`` trigger notifies live clients automatically).
    """
    cur.execute(
        """SELECT c.id, c.task_id, c.credit_state, c.points, c.completed_at
           FROM public.task_completions c
           JOIN public.tasks t ON t.id = c.task_id
           WHERE c.id = %s AND (t.assigned_to = %s OR t.assigned_to IS NULL)
           FOR UPDATE OF c""",
        (int(completion_id), int(owner_id)),
    )
    comp = cur.fetchone()
    if not comp:
        raise LookupError("Unknown completion")
    task_id = int(comp["task_id"])

    items: List[Mapping[str, Any]] = list(evidence_items)
    if evidence_item is not None:
        items.insert(0, evidence_item)

    proof_rows: List[Dict[str, Any]] = []
    for item in items:
        source, external_id = item.get("source"), item.get("external_id")
        # The same observed thing may not corroborate two different completions of the same task,
        # whatever version of its evidence is recorded.
        backed = evidence_store.completion_backed_by_external(
            cur, int(owner_id), source, external_id, task_id
        )
        if backed is not None and int(backed["id"]) != int(completion_id):
            raise EvidenceAlreadyClaimed(
                f"Evidence {source}:{external_id} already backs completion #{backed['id']} "
                f"for task #{task_id}"
            )
        proof = evidence_store.record(cur, int(owner_id), task_id, item, reporter=provider_id)
        # Re-check after insert in case of a race or a version we just appended.
        backed = evidence_store.completion_backed_by_external(
            cur, int(owner_id), source, external_id, task_id
        )
        if backed is not None and int(backed["id"]) != int(completion_id):
            raise EvidenceAlreadyClaimed(
                f"Evidence {proof['id']} already backs completion #{backed['id']} for task #{task_id}"
            )
        evidence_store.link(cur, int(completion_id), proof["id"])
        proof_rows.append(dict(proof))

    evidence_ids = [str(p["id"]) for p in proof_rows]
    proof_token = evidence_ids[0] if evidence_ids else provider_id
    key = idempotency_key or f"dynamic:{skill}:completion:{completion_id}:{proof_token}"

    merged_inputs = dict(inputs or {})
    if evidence_ids:
        merged_inputs["evidence"] = evidence_ids
        merged_inputs["evidence_versions"] = [evidence_store.version_ref(p) for p in proof_rows]
    merged_inputs.setdefault("provider_id", provider_id)

    row = assess(
        cur,
        completion_id=int(completion_id),
        task_id=task_id,
        tier="dynamic",
        policy=dict(policy),
        actor=f"dokim:{provider_id}",
        skill=skill,
        skill_version=skill_version,
        verdict="accepted",
        credit_state="verified",
        rationale=rationale,
        confidence=confidence,
        inputs=merged_inputs,
        idempotency_key=key,
    )

    already_recorded = row is None
    if row is None:
        cur.execute("SELECT * FROM public.dokim_assessments WHERE idempotency_key = %s", (key,))
        row = cur.fetchone()
        # Ensure credit_state agrees if an earlier run wrote the same assessment.
        if comp["credit_state"] != "verified":
            cur.execute(
                "UPDATE public.task_completions SET credit_state = 'verified' WHERE id = %s",
                (int(completion_id),),
            )

    return {
        "completion_id": int(completion_id),
        "task_id": task_id,
        "assessment_id": int(row["id"]) if row else None,
        "evidence_id": evidence_ids[0] if evidence_ids else None,
        "evidence_ids": evidence_ids,
        "credit_state": "verified",
        "points": int(comp["points"] or 0),
        "verdict": "accepted",
        "rationale": rationale,
        "already_recorded": already_recorded,
    }


def enqueue_check(
    cur,
    *,
    owner_id: int,
    task_id: int,
    completion_id: Optional[int],
    window_start: datetime,
    window_end: datetime,
    provider_id: Optional[str] = None,
    rule_snapshot: Optional[Mapping[str, Any]] = None,
    max_attempts: int = 12,
    next_run_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Enqueue a pending Dokim corroboration check (deduped per pending completion)."""
    ws = dokim_signals.ensure_utc(window_start)
    we = dokim_signals.ensure_utc(window_end)
    run_at = dokim_signals.ensure_utc(next_run_at) if next_run_at is not None else datetime.now(timezone.utc)
    snap = dict(rule_snapshot or {})
    if snap and not isinstance(snap.get("rule_version"), Mapping):
        ref = rule_versions.cite(cur, int(task_id), snap)
        if ref:
            snap["rule_version"] = ref

    cur.execute(
        """INSERT INTO public.dokim_checks (
               owner_id, task_id, completion_id, provider_id,
               window_start, window_end, status, attempts, max_attempts,
               next_run_at, rule_snapshot
           ) VALUES (%s, %s, %s, %s, %s, %s, 'pending', 0, %s, %s, %s)
           ON CONFLICT (owner_id, completion_id)
               WHERE completion_id IS NOT NULL AND status = 'pending'
           DO NOTHING
           RETURNING *""",
        (
            int(owner_id),
            int(task_id),
            int(completion_id) if completion_id is not None else None,
            provider_id,
            ws,
            we,
            int(max_attempts),
            run_at,
            Json(snap),
        ),
    )
    row = cur.fetchone()
    if row is not None:
        return dict(row)
    cur.execute(
        """SELECT * FROM public.dokim_checks
           WHERE owner_id = %s AND completion_id = %s AND status = 'pending'
           LIMIT 1""",
        (int(owner_id), int(completion_id)),
    )
    return dict(cur.fetchone())


def list_providers(
    owner_id: int = 1,
    *,
    include_builtins: bool = True,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    return dokim_signals.list_dokim_providers(
        owner_id=owner_id,
        include_builtins=include_builtins,
        database=database,
    )


def _check_precedence_for_row(cur, row: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    from . import dokim_precedence

    snap = row.get("rule_snapshot") or {}
    if isinstance(snap, Mapping) and isinstance(snap.get("precedence"), Mapping):
        return dict(snap["precedence"])
    task_id = row.get("task_id")
    owner_id = int(row.get("owner_id") or 1)
    if task_id is None:
        return None
    cur.execute("SELECT id, category, verification FROM public.tasks WHERE id = %s", (int(task_id),))
    task = cur.fetchone()
    if not task:
        return None
    sig_types: List[str] = []
    if isinstance(snap, Mapping):
        rule = snap.get("rule") or {}
        if isinstance(rule, Mapping):
            sig_types = [str(c["signal"]) for c in (rule.get("clauses") or []) if isinstance(c, Mapping) and c.get("signal")]
    if not sig_types:
        resolved_rule = dokim_rules.resolve_task_rule(cur, dict(task), owner_id)
        if resolved_rule is not None and isinstance(resolved_rule.rule, Mapping):
            sig_types = [
                str(c["signal"])
                for c in (resolved_rule.rule.get("clauses") or [])
                if isinstance(c, Mapping) and c.get("signal")
            ]
    prec_map = dokim_precedence.resolve_precedence_map_for_task(
        cur,
        dict(task),
        owner_id,
        sig_types or ["*"],
    )
    if not prec_map:
        return None
    return {k: v.to_dict() for k, v in prec_map.items()}


def list_checks(
    owner_id: int = 1,
    *,
    status: Optional[str] = None,
    task_id: Optional[int] = None,
    provider_id: Optional[str] = None,
    limit: int = 50,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    if status is not None and status not in VALID_CHECK_STATUSES:
        raise ValueError(f"status must be one of {sorted(VALID_CHECK_STATUSES)}, got {status!r}")
    if limit < 1 or limit > 500:
        raise ValueError("limit must be between 1 and 500")
    conn = db if database is None else database
    clauses = ["c.owner_id = %s"]
    params: List[Any] = [int(owner_id)]
    if status is not None:
        clauses.append("c.status = %s")
        params.append(status)
    if task_id is not None:
        clauses.append("c.task_id = %s")
        params.append(int(task_id))
    if provider_id is not None:
        clauses.append("c.provider_id = %s")
        params.append(provider_id.strip())
    params.append(int(limit))
    with conn.cursor() as cur:
        cur.execute(
            """SELECT c.id, c.owner_id, c.task_id, t.title AS task_title, c.completion_id,
                      c.provider_id, c.window_start, c.window_end, c.status, c.attempts,
                      c.max_attempts, c.next_run_at, c.last_error, c.assessment_id,
                      c.rule_snapshot, c.created_at, c.updated_at
               FROM public.dokim_checks c
               LEFT JOIN public.tasks t ON t.id = c.task_id
               WHERE """ + " AND ".join(clauses) + """
               ORDER BY c.created_at DESC, c.id DESC
               LIMIT %s""",
            tuple(params),
        )
        rows = [dict(r) for r in cur.fetchall()]
        provider_health = dokim_signals.fetch_provider_health(owner_id, cursor=cur)
        for row in rows:
            row["precedence"] = _check_precedence_for_row(cur, row)
            snap = row.get("rule_snapshot") or {}
            if isinstance(snap, Mapping) and "health_state" in snap:
                row["health_state"] = snap["health_state"]
                row["degraded_providers"] = list(snap.get("degraded_providers") or [])
                row["used_fallback"] = bool(snap.get("used_fallback"))
            else:
                prov_id = row.get("provider_id")
                pinfo = provider_health.get(prov_id) if prov_id else None
                if pinfo and not pinfo.get("healthy", True):
                    row["health_state"] = pinfo["health_state"]
                    row["degraded_providers"] = [{
                        "provider_id": prov_id,
                        "health_state": pinfo["health_state"],
                        "last_health_status": pinfo.get("last_health_status"),
                        "last_health_detail": pinfo.get("last_health_detail"),
                    }]
                else:
                    row["health_state"] = "healthy"
                    row["degraded_providers"] = []
                row["used_fallback"] = False
        return rows


def list_subtree_rules(
    owner_id: int = 1,
    *,
    subtree_slug: Optional[str] = None,
    enabled_only: bool = False,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    conn = db if database is None else database
    clauses = ["owner_id = %s"]
    params: List[Any] = [int(owner_id)]
    if subtree_slug is not None and subtree_slug.strip():
        clauses.append("subtree_slug = %s")
        params.append(dokim_rules.normalize_subtree_slug(subtree_slug))
    if enabled_only:
        clauses.append("enabled = TRUE")
    return conn.query(
        """SELECT id, owner_id, subtree_slug, name, enabled, priority, rule, version, created_at, updated_at
           FROM public.dokim_subtree_rules
           WHERE """ + " AND ".join(clauses) + """
           ORDER BY subtree_slug ASC, priority ASC, id ASC""",
        tuple(params),
    )


def upsert_subtree_rule(
    owner_id: int,
    *,
    subtree_slug: str,
    name: str,
    rule: Mapping[str, Any],
    enabled: bool = True,
    priority: int = 100,
    database: Optional[Database] = None,
    cursor=None,
    reporter: Optional[str] = None,
) -> Dict[str, Any]:
    slug = dokim_rules.normalize_subtree_slug(subtree_slug)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("name must be a non-empty string")
    validated_rule = dokim_rules.validate_verification_rule(rule)

    sql_text = """
        INSERT INTO public.dokim_subtree_rules (owner_id, subtree_slug, name, enabled, priority, rule, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, NOW())
        ON CONFLICT (owner_id, subtree_slug, name) DO UPDATE SET
            enabled = EXCLUDED.enabled,
            priority = EXCLUDED.priority,
            rule = EXCLUDED.rule,
            updated_at = NOW()
        RETURNING id, owner_id, subtree_slug, name, enabled, priority, rule, version, created_at, updated_at
    """
    params = (int(owner_id), slug, clean_name, bool(enabled), int(priority), Json(validated_rule))

    def _write(cur) -> Dict[str, Any]:
        cur.execute(sql_text, params)
        row = dict(cur.fetchone())
        recorded = rule_versions.record_subtree(cur, row, reporter=reporter)
        if recorded is not None:
            row["version"] = int(recorded["version"])
        return row

    if cursor is not None:
        return _write(cursor)
    conn = db if database is None else database
    with conn.cursor() as cur:
        return _write(cur)


def delete_subtree_rule(
    owner_id: int,
    rule_id: int,
    *,
    database: Optional[Database] = None,
    cursor=None,
) -> bool:
    sql_text = "DELETE FROM public.dokim_subtree_rules WHERE owner_id = %s AND id = %s RETURNING id"
    params = (int(owner_id), int(rule_id))
    if cursor is not None:
        cursor.execute(sql_text, params)
        return cursor.fetchone() is not None
    conn = db if database is None else database
    return bool(conn.query(sql_text, params))


def status_summary(owner_id: int = 1, *, database: Optional[Database] = None) -> Dict[str, Any]:
    """Compact operational status for ``atma dokim status``."""
    conn = db if database is None else database
    providers = list_providers(owner_id=owner_id, database=conn)
    rules = list_subtree_rules(owner_id=owner_id, database=conn)
    check_counts_rows = conn.query(
        "SELECT status, COUNT(*)::int AS count FROM public.dokim_checks WHERE owner_id = %s GROUP BY status",
        (int(owner_id),),
    )
    checks_by_status = {r["status"]: int(r["count"]) for r in check_counts_rows}
    recent_assessments = conn.query(
        """SELECT a.id, a.task_id, a.completion_id, a.tier, a.actor, a.skill, a.verdict,
                  a.rationale, a.created_at
           FROM public.dokim_assessments a
           JOIN public.tasks t ON t.id = a.task_id
           WHERE t.assigned_to = %s OR t.assigned_to IS NULL
           ORDER BY a.created_at DESC, a.id DESC
           LIMIT 10""",
        (int(owner_id),),
    )
    return {
        "owner_id": int(owner_id),
        "providers_count": len(providers),
        "plugin_providers": [p["provider_id"] for p in providers if p["kind"] == "plugin"],
        "builtin_providers": [p["provider_id"] for p in providers if p["kind"] == "builtin_verifier"],
        "subtree_rules_count": len(rules),
        "enabled_subtree_rules": sum(1 for r in rules if r["enabled"]),
        "checks_by_status": checks_by_status,
        "pending_checks": checks_by_status.get("pending", 0),
        "recent_assessments": recent_assessments,
    }

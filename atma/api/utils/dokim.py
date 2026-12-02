"""Dokim's completion ledger: decide and record how far a completion's credit can be trusted.

Assessments are append-only (migration 011). The latest one for a completion, by created_at and
then id, supersedes every earlier one; nothing is edited. ``assess`` appends a row and sets the
completion's ``credit_state`` to match it in the same transaction.

A task's trust policy lives in ``tasks.verification`` beside the nightly verifier's name:

    {"verifier": "whoop_workout",                  # nightly device check (scripts/auto_verify.py)
     "accept": ["owner", "verifier", "agent"],     # who may complete it (default: everyone)
     "agent": {"sources": ["whoop", "apple_health"], "min_duration": 20},
     "confirm_above_quality": 4}                   # an agent's claim above this waits for the owner

``judge`` is the static tier: it reads only the record (who checked in, the policy, the evidence
offered) and decides. A task without policy keys keeps the old behaviour: the completion stays
``unverified`` and no assessment is written, except a device verifier's, which is always recorded.
"""
from contextlib import nullcontext
import json
from typing import Dict, Optional

from psycopg2.extras import Json

from .db import db

# The channel a completion came through (task_completions.source), as a policy names it.
ACTORS = {"self_report": "owner", "mcp": "agent", "rest": "agent", "verifier": "verifier"}
POLICY_KEYS = {"accept", "agent", "confirm_above_quality"}


class Refused(PermissionError):
    """The task's policy does not let this channel complete it."""


def latest_assessment(completion_id: int, *, cursor=None) -> Optional[Dict]:
    """The assessment that decides this completion's credit now, or None if it was never assessed."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("""SELECT * FROM public.dokim_assessments WHERE completion_id = %s
                       ORDER BY created_at DESC, id DESC LIMIT 1""", (completion_id,))
        return cur.fetchone()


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
        raise Refused(f"This task accepts check-ins from {', '.join(accept) or 'no one'}, "
                      f"not from {actor_kind(source)}")


def _duration(evidence: Optional[Dict]) -> Optional[float]:
    meta = (evidence or {}).get("meta") or {}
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


class NotPending(ValueError):
    """The completion is not waiting for the owner, so there is nothing to confirm."""


def confirm(cur, completion_id: int, *, owner: int, actor: str) -> Dict:
    """The owner confirms a completion whose latest verdict is ``needs_owner``: append an accepted
    assessment that supersedes it, and the credit becomes ``self_verified`` (the owner attested it).
    Confirming again changes nothing; a completion that never waited for the owner is refused."""
    cur.execute("""SELECT c.id, c.task_id, t.verification FROM task_completions c JOIN tasks t ON t.id = c.task_id
                   WHERE c.id = %s AND (t.assigned_to = %s OR t.assigned_to IS NULL) FOR UPDATE OF c""",
                (completion_id, owner))
    row = cur.fetchone()
    if not row:
        raise LookupError("Unknown completion")
    latest = latest_assessment(completion_id, cursor=cur)
    key = f"static:owner_confirm:completion:{completion_id}"
    if latest and latest["idempotency_key"] == key:
        return dict(completion_id=completion_id, verdict="accepted", credit_state="self_verified")
    if not latest or latest["verdict"] != "needs_owner":
        raise NotPending("This completion is not waiting for the owner")
    assess(cur, completion_id=completion_id, task_id=row["task_id"], tier="static", policy=policy_of(row) or {},
           actor=actor, verdict="accepted", credit_state="self_verified", rationale="the owner confirmed it",
           inputs={"supersedes": latest["id"]}, skill="owner_confirm", idempotency_key=key)
    return dict(completion_id=completion_id, verdict="accepted", credit_state="self_verified")


def assess(cur, *, completion_id: int, task_id: int, tier: str, policy: Dict, actor: str, verdict: str,
           credit_state: str, rationale: str, inputs=None, skill=None, skill_version=None,
           confidence=None, idempotency_key=None) -> Dict:
    """Append an assessment and make the completion's credit_state agree with it."""
    key = idempotency_key or f"{tier}:{skill or 'policy'}:completion:{completion_id}"
    cur.execute("""INSERT INTO dokim_assessments(task_id, completion_id, tier, policy, actor, skill, skill_version,
                                                 inputs, verdict, confidence, rationale, idempotency_key)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (idempotency_key) DO NOTHING RETURNING *""",
                (task_id, completion_id, tier, Json(policy), actor, skill, skill_version,
                 Json(inputs) if inputs is not None else None, verdict, confidence, rationale, key))
    row = cur.fetchone()
    if row:
        cur.execute("UPDATE task_completions SET credit_state=%s WHERE id=%s", (credit_state, completion_id))
    return row

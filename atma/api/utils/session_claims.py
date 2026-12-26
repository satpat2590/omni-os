"""Global curriculum session credit claims (OMNI-176 / OMNI-210).

One study-session evidence record can award participation to at most one task.
Corroborating an existing check-in does not award points again, so several existing
check-ins may still be confirmed by one exam. A second *new* completion from the same
session is refused.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence


STUDY_SIGNALS = frozenset({"study_session", "quiz_session"})


class SessionAlreadyClaimed(ValueError):
    """This study session already awarded participation to a different task."""


def _study_keys(evidence_items: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    keys = []
    for item in evidence_items:
        meta = item.get("meta") if isinstance(item.get("meta"), Mapping) else {}
        signal = (meta or {}).get("signal_type") or item.get("signal_type")
        source = item.get("source") or item.get("provider_id")
        external_id = item.get("external_id")
        if signal in STUDY_SIGNALS and source and external_id:
            keys.append((str(source), str(external_id)))
    return keys


def existing_claim(cur, owner_id: int, provider_id: str, external_id: str) -> Optional[dict]:
    cur.execute(
        """SELECT owner_id, provider_id, external_id, task_id, completion_id, claimed_at
             FROM public.curriculum_session_claims
            WHERE owner_id = %s AND provider_id = %s AND external_id = %s""",
        (int(owner_id), provider_id, external_id),
    )
    row = cur.fetchone()
    return dict(row) if row else None


def claim_participation(cur, owner_id: int, task_id: int, evidence_items: Sequence[Mapping[str, Any]],
                        completion_id: Optional[int] = None) -> Optional[dict]:
    """Claim each study session for ``task_id``. Same-task retries are idempotent."""
    claimed = None
    for provider_id, external_id in _study_keys(evidence_items):
        current = existing_claim(cur, owner_id, provider_id, external_id)
        if current is not None:
            if int(current["task_id"]) != int(task_id):
                raise SessionAlreadyClaimed(
                    f"Study session {provider_id}:{external_id} already credited task #{current['task_id']}"
                )
            claimed = current
            continue
        cur.execute(
            """INSERT INTO public.curriculum_session_claims
                   (owner_id, provider_id, external_id, task_id, completion_id)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (owner_id, provider_id, external_id) DO NOTHING
               RETURNING *""",
            (int(owner_id), provider_id, external_id, int(task_id), completion_id),
        )
        row = cur.fetchone()
        if row is None:
            current = existing_claim(cur, owner_id, provider_id, external_id)
            if current is None or int(current["task_id"]) != int(task_id):
                other = current["task_id"] if current else "?"
                raise SessionAlreadyClaimed(
                    f"Study session {provider_id}:{external_id} already credited task #{other}"
                )
            claimed = current
        else:
            claimed = dict(row)
    return claimed


def participation_blocked(cur, owner_id: int, task_id: int,
                          evidence_items: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Return a reason when a new completion would double-credit a study session."""
    for provider_id, external_id in _study_keys(evidence_items):
        current = existing_claim(cur, owner_id, provider_id, external_id)
        if current is not None and int(current["task_id"]) != int(task_id):
            return (f"Study session {provider_id}:{external_id} already credited "
                    f"task #{current['task_id']}")
    return None

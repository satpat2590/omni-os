"""Timed local mastery quizzes. The server draws prompts, hides the key, and grades first responses."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from psycopg2.extras import Json

from . import curriculum as curricula
from . import mastery
from .trusted_grade import grade_response

PROVIDER = "atma_quiz"
SIGNAL = "study_session"


class Unknown(LookupError):
    """No such quiz session for this owner."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def start(cur, owner_id: int, objective_id: str, *, curriculum_id: Optional[str] = None,
          modality: Optional[str] = None) -> Dict[str, Any]:
    resolved_cid = curriculum_id or curricula.for_objective(objective_id) or "ja"
    pack, obj = mastery.load_objective(objective_id, resolved_cid)
    unlocked = mastery.objective_unlocked(cur, owner_id, objective_id, curriculum_id=resolved_cid)
    if not unlocked["unlocked"] and obj.get("prerequisites"):
        # Recommendations stay available; milestone gates are rechecked at grading.
        if obj.get("milestone"):
            raise ValueError("Milestone prerequisites are not fresh and complete")
    mods = list(obj.get("modalities") or ["recognition"])
    chosen_mod = modality or mods[0]
    if chosen_mod not in mods:
        raise ValueError(f"{objective_id} has no modality {chosen_mod!r}")
    # Two starts at once would both find no open session. The second waits here, then joins the first.
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"quiz:{int(owner_id)}:{objective_id}",))
    cur.execute(
        """SELECT * FROM public.mastery_quiz_sessions
            WHERE owner_id = %s AND objective_id = %s AND status = 'open'""",
        (int(owner_id), objective_id),
    )
    existing = cur.fetchone()
    if existing:
        return view(cur, existing)
    items = list(obj.get("items") or [])
    if not items:
        raise ValueError(f"{objective_id} has no items")
    session_id = str(uuid.uuid4())
    cur.execute(
        """INSERT INTO public.mastery_quiz_sessions
               (id, owner_id, objective_id, node_id, modality, curriculum_id, curriculum_version)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (session_id, int(owner_id), objective_id, obj["node"], chosen_mod,
         pack["curriculum_id"], str(pack["version"])),
    )
    session = dict(cur.fetchone())
    # Due / failed first, then remaining, stable item ids. Cap at qualify_responses or item count.
    policy = curricula.policy(pack)
    limit = max(int(obj.get("qualify_distinct_items") or policy["qualify_distinct_items"]),
                min(len(items), int(policy["qualify_responses"])))
    chosen = items[:limit] if len(items) <= limit else items[:limit]
    for position, item in enumerate(chosen, start=1):
        cur.execute(
            """INSERT INTO public.mastery_quiz_items (session_id, position, item_id, prompt, accepted)
               VALUES (%s,%s,%s,%s,%s)""",
            (session_id, position, item["id"], item["prompt"], Json(item.get("accepted") or [])),
        )
    _register_provider(cur, int(owner_id))
    return view(cur, session)


def _register_provider(cur, owner_id: int) -> None:
    compat = {"compatible": True, "local": True, "signal_types": [SIGNAL], "dokim_sources": [PROVIDER]}
    cur.execute(
        """INSERT INTO public.plugin_configs
               (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
           VALUES (%s, %s, TRUE, 'atma', TRUE, %s, ARRAY['sessions'])
           ON CONFLICT (owner_id, plugin_id) DO NOTHING""",
        (owner_id, PROVIDER, Json(compat)),
    )


def _load(cur, owner_id: int, session_id: str, lock: bool = False):
    cur.execute(
        "SELECT * FROM public.mastery_quiz_sessions WHERE id = %s AND owner_id = %s"
        + (" FOR UPDATE" if lock else ""),
        (session_id, int(owner_id)),
    )
    row = cur.fetchone()
    if row is None:
        raise Unknown("Unknown quiz session")
    return dict(row)


def view(cur, session: Mapping[str, Any]) -> Dict[str, Any]:
    cur.execute(
        """SELECT position, item_id, prompt, response, correct, hinted, answered_at, accepted
             FROM public.mastery_quiz_items WHERE session_id = %s ORDER BY position""",
        (str(session["id"]),),
    )
    questions = []
    over = session["status"] != "open"
    for row in cur.fetchall():
        item = {
            "position": row["position"], "item_id": row["item_id"], "prompt": row["prompt"],
            "answered": row["answered_at"] is not None, "hinted": row["hinted"],
        }
        if row["answered_at"] is not None:
            item["response"] = row["response"]
            item["correct"] = row["correct"]
        if over:
            item["answer"] = (row["accepted"] or [None])[0]
        questions.append(item)
    return {
        "id": str(session["id"]), "objective_id": session["objective_id"], "node_id": session["node_id"],
        "modality": session["modality"], "status": session["status"],
        "started_at": session["started_at"], "finished_at": session["finished_at"],
        "result": session["result"], "questions": questions,
    }


def answer(cur, owner_id: int, session_id: str, position: int, response: Optional[str], *,
           hinted: bool = False, now: Optional[datetime] = None) -> Dict[str, Any]:
    session = _load(cur, owner_id, session_id, lock=True)
    if session["status"] != "open":
        raise ValueError("This session is over")
    cur.execute(
        "SELECT * FROM public.mastery_quiz_items WHERE session_id = %s AND position = %s",
        (session_id, int(position)),
    )
    row = cur.fetchone()
    if row is None:
        raise ValueError("This session has no such question")
    if row["answered_at"] is not None:
        return view(cur, session)
    now = now or _now()
    text = (response or "").strip() or None
    accepted = list(row["accepted"] or [])
    correct = False if hinted else grade_response(accepted, text)
    cur.execute(
        """UPDATE public.mastery_quiz_items
              SET response=%s, correct=%s, hinted=%s, answered_at=%s
            WHERE session_id=%s AND position=%s""",
        (text, correct, bool(hinted), now, session_id, int(position)),
    )
    mastery.record_attempt(cur, owner_id, {
        "curriculum_id": session["curriculum_id"], "curriculum_version": session["curriculum_version"],
        "objective_id": session["objective_id"], "node_id": session["node_id"],
        "item_id": row["item_id"], "modality": session["modality"], "session_id": session_id,
        "provider_id": PROVIDER, "external_id": f"session:{session_id}",
        "attempt_id": f"{session_id}:{position}", "prompt": row["prompt"], "response": text,
        "accepted": accepted, "correct": correct, "hinted": hinted, "marking_tier": "pack",
        "event_at": now,
    })
    cur.execute("SELECT * FROM public.mastery_quiz_items WHERE session_id = %s", (session_id,))
    rows = cur.fetchall()
    if all(r["answered_at"] is not None for r in rows):
        return finish(cur, owner_id, session_id, now=now)
    mastery.replay_objective(cur, owner_id, session["objective_id"], now=now)
    return view(cur, _load(cur, owner_id, session_id))


def finish(cur, owner_id: int, session_id: str, *, now: Optional[datetime] = None,
           status: str = "finished") -> Dict[str, Any]:
    session = _load(cur, owner_id, session_id, lock=True)
    if session["status"] != "open":
        return view(cur, session)
    now = now or _now()
    cur.execute("SELECT * FROM public.mastery_quiz_items WHERE session_id = %s ORDER BY position", (session_id,))
    rows = [dict(r) for r in cur.fetchall()]
    tried = [r for r in rows if r["answered_at"] is not None]
    pack = curricula.load(session["curriculum_id"] if session["curriculum_id"] != "ja" else "ja")
    policy = curricula.policy(pack)
    obj = curricula.objective(pack, session["objective_id"])
    distinct = {r["item_id"] for r in tried}
    need_distinct = int(obj.get("qualify_distinct_items") or policy["qualify_distinct_items"])
    if len(obj.get("items") or []) < need_distinct:
        need_distinct = len(obj.get("items") or [])
    qualified = len(tried) >= min(policy["qualify_responses"], max(need_distinct, 1)) and len(distinct) >= need_distinct
    graded = [{
        "item_id": r["item_id"], "response": r["response"], "accepted": r["accepted"],
        "correct": r["correct"], "skill": session["objective_id"],
    } for r in tried]
    correct = sum(bool(r["correct"]) for r in tried)
    result = {
        "attempted": len(tried), "correct": correct, "distinct_items": len(distinct),
        "qualified": qualified, "grading": "server",
        "score": round(100.0 * correct / len(tried), 2) if tried else 0.0,
    }
    cur.execute(
        """UPDATE public.mastery_quiz_sessions SET status=%s, finished_at=%s, result=%s
            WHERE id=%s RETURNING *""",
        (status, now, Json(result), session_id),
    )
    closed = dict(cur.fetchone())
    metrics = {
        "language": "ja", "curriculum_id": session["curriculum_id"],
        "objective_id": session["objective_id"], "attempted": len(tried), "correct": correct,
        "passed": bool(qualified and result["score"] >= 80), "grading": "server",
        "graded_responses": graded, "qualified": qualified,
        "summary": f"{session['objective_id']}: {correct} of {len(tried)} correct",
    }
    digest = hashlib.sha256(json.dumps(metrics, sort_keys=True, default=str).encode()).hexdigest()
    cur.execute(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized,
                content_hash)
           VALUES (%s,%s,'sessions',%s,%s,%s,%s,%s,%s)
           ON CONFLICT (owner_id, plugin_id, external_id) DO NOTHING""",
        (int(owner_id), PROVIDER, f"session:{session_id}", SIGNAL, now, now, Json(metrics), f"sha256:{digest}"),
    )
    mastery.replay_objective(cur, owner_id, session["objective_id"], now=now)
    return view(cur, closed)


def stop(cur, owner_id: int, session_id: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    return finish(cur, owner_id, session_id, now=now, status="stopped")

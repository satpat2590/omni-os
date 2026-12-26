"""Agent-asked quizzes as a fallback when a node has no fixed exam pack (OMNI-326).

A node covered by a shipping exam pack always uses that pack. Agent-asked results use the
weaker ``agent_asked`` marking tier, need explicit recorder authorization, and can graduate
into a fixed pack after review.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

from psycopg2.extras import Json

from . import exams
from . import soul_governance as governance
from . import mastery
from .trusted_grade import grade_response

MARKING_TIER = "agent_asked"


class Forbidden(PermissionError):
    """The recorder is not authorized, or the node already has a fixed pack."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def fixed_pack_for_node(node_id: str, cur=None, owner_id: Optional[int] = None) -> Optional[str]:
    for pack in exams.packs().values():
        if pack.node == node_id or node_id.startswith(pack.node + "/"):
            return pack.id
        if any(skill.node == node_id for skill in pack.skills):
            return pack.id
    if cur is not None and owner_id is not None:
        cur.execute(
            """SELECT pack_id FROM public.agent_quiz_promotions
                WHERE owner_id = %s AND node_id = %s AND status = 'promoted' AND pack_id IS NOT NULL
                ORDER BY id DESC LIMIT 1""",
            (int(owner_id), node_id),
        )
        row = cur.fetchone()
        if row:
            return row["pack_id"]
    return None


def start(cur, owner_id: int, node_id: str, questions: Sequence[Mapping[str, Any]], *,
          recorder: str, authorized: bool) -> Dict[str, Any]:
    if not authorized:
        raise Forbidden("Agent-asked quizzes need explicit recorder authorization")
    pack_id = fixed_pack_for_node(node_id, cur, owner_id)
    if pack_id:
        raise Forbidden(f"{node_id} has fixed exam pack {pack_id}; agent-asked quizzes are fallback only")
    if not questions:
        raise ValueError("An agent-asked quiz needs at least one question")
    cleaned = []
    for idx, raw in enumerate(questions, start=1):
        prompt = str(raw.get("prompt") or "").strip()
        accepted = raw.get("accepted") or raw.get("answers") or []
        if isinstance(accepted, str):
            accepted = [accepted]
        if not prompt or not accepted:
            raise ValueError("Each question needs a prompt and an answer key")
        cleaned.append({"position": idx, "prompt": prompt, "accepted": list(accepted),
                        "item_id": str(raw.get("item_id") or f"agent.{idx}")})
    session_id = str(uuid.uuid4())
    cur.execute(
        """INSERT INTO public.agent_quiz_sessions
               (id, owner_id, node_id, recorder, authorized, questions)
           VALUES (%s,%s,%s,%s,TRUE,%s) RETURNING *""",
        (session_id, int(owner_id), node_id, recorder, Json(cleaned)),
    )
    return view(dict(cur.fetchone()), reveal=False)


def view(session: Mapping[str, Any], *, reveal: bool = False) -> Dict[str, Any]:
    questions = []
    stored = list(session.get("questions") or [])
    answers = {(a.get("position")): a for a in ((session.get("result") or {}).get("answers") or [])}
    for row in stored:
        item = {"position": row["position"], "prompt": row["prompt"], "item_id": row["item_id"]}
        got = answers.get(row["position"])
        if got:
            item["response"] = got.get("response")
            item["correct"] = got.get("correct")
        if reveal or session.get("status") != "open":
            item["answer"] = (row.get("accepted") or [None])[0]
        questions.append(item)
    return {
        "id": str(session["id"]), "node_id": session["node_id"], "recorder": session["recorder"],
        "authorized": session["authorized"], "marking_tier": MARKING_TIER,
        "status": session["status"], "questions": questions, "result": session.get("result"),
        "weaker_than_pack": True,
    }


def _load(cur, owner_id: int, session_id: str):
    cur.execute(
        "SELECT * FROM public.agent_quiz_sessions WHERE id = %s AND owner_id = %s FOR UPDATE",
        (session_id, int(owner_id)),
    )
    row = cur.fetchone()
    if row is None:
        raise LookupError("Unknown agent quiz session")
    return dict(row)


def answer_all(cur, owner_id: int, session_id: str, responses: Sequence[Mapping[str, Any]], *,
               now: Optional[datetime] = None) -> Dict[str, Any]:
    session = _load(cur, owner_id, session_id)
    if session["status"] != "open":
        return view(session, reveal=True)
    if not session["authorized"]:
        raise Forbidden("Agent-asked quizzes need explicit recorder authorization")
    now = now or _now()
    by_pos = {int(r["position"]): r for r in responses}
    graded = []
    questions = list(session["questions"] or [])
    for row in questions:
        got = by_pos.get(int(row["position"])) or {}
        response = got.get("response")
        correct = grade_response(row.get("accepted") or [], response)
        graded.append({"position": row["position"], "item_id": row["item_id"], "response": response,
                       "correct": correct, "accepted": row.get("accepted")})
        mastery.record_attempt(cur, owner_id, {
            "curriculum_id": "agent", "curriculum_version": "1",
            "objective_id": f"agent.{session['node_id']}", "node_id": session["node_id"],
            "item_id": row["item_id"], "modality": (governance.modalities(session["node_id"]) or ["recognition"])[0],
            "session_id": session_id, "provider_id": "atma_agent_quiz",
            "external_id": f"session:{session_id}",
            "attempt_id": f"agent:{session_id}:{row['position']}",
            "prompt": row["prompt"], "response": response, "accepted": row.get("accepted") or [],
            "correct": correct, "hinted": False, "marking_tier": MARKING_TIER, "event_at": now,
        })
    correct_n = sum(bool(g["correct"]) for g in graded)
    result = {
        "attempted": len(graded), "correct": correct_n, "marking_tier": MARKING_TIER,
        "score": round(100.0 * correct_n / len(graded), 2) if graded else 0.0,
        "answers": graded, "grading": "server", "weaker_than_pack": True,
    }
    cur.execute(
        """UPDATE public.agent_quiz_sessions
              SET status='finished', finished_at=%s, result=%s WHERE id=%s RETURNING *""",
        (now, Json(result), session_id),
    )
    closed = dict(cur.fetchone())
    # Weaker tier: record practice, do not treat as pack mastery for nodes that require assessment.
    if governance.is_mastery_node(session["node_id"]) and governance.mastery_requires_assessment(session["node_id"]):
        proj = mastery.projection(cur, owner_id, session["node_id"])
        # Replay would mix agent items with curriculum items; keep a participation-style bump only.
        cur.execute(
            """INSERT INTO public.mastery_projections
                   (owner_id, node_id, modality, progress_mode, accumulating_practice, rank, freshness)
               VALUES (%s,%s,'',%s,%s,'unassessed','unassessed')
               ON CONFLICT (owner_id, node_id, modality) DO UPDATE SET
                   accumulating_practice = public.mastery_projections.accumulating_practice + EXCLUDED.accumulating_practice,
                   updated_at = NOW()""",
            (int(owner_id), session["node_id"], governance.progress_mode(session["node_id"]), len(graded)),
        )
        del proj
    return view(closed, reveal=True)


def submit_for_review(cur, owner_id: int, session_id: str, reviewer: str) -> Dict[str, Any]:
    session = _load(cur, owner_id, session_id)
    if session["status"] == "open":
        raise ValueError("Finish the agent quiz before review")
    cur.execute(
        """INSERT INTO public.agent_quiz_promotions (owner_id, session_id, node_id, reviewer, document)
           VALUES (%s,%s,%s,%s,%s) RETURNING *""",
        (int(owner_id), session_id, session["node_id"], reviewer, Json({"questions": session["questions"]})),
    )
    return dict(cur.fetchone())


def promote(cur, owner_id: int, promotion_id: int, *, reviewer: str, approve: bool) -> Dict[str, Any]:
    cur.execute(
        "SELECT * FROM public.agent_quiz_promotions WHERE id = %s AND owner_id = %s FOR UPDATE",
        (int(promotion_id), int(owner_id)),
    )
    row = cur.fetchone()
    if row is None:
        raise LookupError("Unknown promotion")
    if not approve:
        cur.execute(
            "UPDATE public.agent_quiz_promotions SET status='rejected', reviewer=%s WHERE id=%s RETURNING *",
            (reviewer, int(promotion_id)),
        )
        return dict(cur.fetchone())
    pack_id = f"promoted-{row['node_id'].replace('/', '-')}"
    cur.execute(
        """UPDATE public.agent_quiz_promotions
              SET status='promoted', reviewer=%s, pack_id=%s WHERE id=%s RETURNING *""",
        (reviewer, pack_id, int(promotion_id)),
    )
    return dict(cur.fetchone())

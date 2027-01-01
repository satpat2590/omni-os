"""Opt-out placement exam (OMNI-41).

A learner who already knows a subtree can sit a placement exam or opt out. Placement
allocates mastery across subjects by question-to-tag mapping and never invents practice
completions.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from . import exams
from . import soul_governance as governance
from . import mastery

DEFAULT_SUBTREE = "mental/languages/japanese"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def status(cur, owner_id: int, subtree: str = DEFAULT_SUBTREE) -> Dict[str, Any]:
    cur.execute(
        "SELECT opted_out_at FROM public.placement_opt_outs WHERE owner_id = %s AND subtree = %s",
        (int(owner_id), subtree),
    )
    row = cur.fetchone()
    pack = None
    try:
        pack = exams.packs().get("japanese" if subtree.endswith("japanese") else "")
    except Exception:  # noqa: BLE001
        pack = None
    exam_id = None
    for candidate in exams.packs().values():
        if subtree == candidate.node or subtree.startswith(candidate.node + "/"):
            exam_id = candidate.id
            pack = candidate
            break
    return {
        "subtree": subtree,
        "opted_out": row is not None,
        "opted_out_at": row["opted_out_at"] if row else None,
        "exam": exam_id,
        "progress_mode": governance.progress_mode(subtree),
        "nodes": [
            {"node_id": nid, "progress_mode": governance.progress_mode(nid),
             "projection": mastery.projection(cur, owner_id, nid)}
            for nid in governance.subtree_ids(subtree)
        ],
    }


def opt_out(cur, owner_id: int, subtree: str = DEFAULT_SUBTREE) -> Dict[str, Any]:
    cur.execute(
        """INSERT INTO public.placement_opt_outs (owner_id, subtree)
           VALUES (%s, %s) ON CONFLICT (owner_id, subtree) DO NOTHING""",
        (int(owner_id), subtree),
    )
    return status(cur, owner_id, subtree)


def clear_opt_out(cur, owner_id: int, subtree: str = DEFAULT_SUBTREE) -> Dict[str, Any]:
    cur.execute(
        "DELETE FROM public.placement_opt_outs WHERE owner_id = %s AND subtree = %s",
        (int(owner_id), subtree),
    )
    return status(cur, owner_id, subtree)


def _skill_nodes(pack: exams.Pack) -> Dict[str, str]:
    return {skill.id: skill.node for skill in pack.skills}


def placement_objective(node_id: str, pack_id: str, skill: str) -> str:
    """Bind a placement skill to the curriculum objective that unlocks later work."""
    refs = governance.curriculum_refs(node_id)
    for ref in refs:
        if ref.endswith(".basic"):
            return ref
    if refs:
        return refs[-1]
    return f"{pack_id}.{skill}"


def allocate_from_session(cur, owner_id: int, session_id: str, *,
                          now: Optional[datetime] = None) -> Dict[str, Any]:
    """Map a finished placement exam onto mastery projections by skill node."""
    now = now or _now()
    session = exams._load(cur, owner_id, session_id)
    if session["kind"] != "placement":
        raise ValueError("Only a placement exam can be allocated")
    if session["status"] == "open":
        raise ValueError("Finish the placement exam first")
    pack = exams.pack_for(cur, session)
    nodes = _skill_nodes(pack)
    rows = exams._rows(cur, session["id"])
    allocated: List[Dict[str, Any]] = []
    by_skill: Dict[str, List[Mapping[str, Any]]] = {}
    for row in rows:
        by_skill.setdefault(row["skill"], []).append(row)
    curriculum_id = "ja" if pack.id == "japanese" else pack.id
    for skill, group in by_skill.items():
        node_id = nodes.get(skill)
        if not node_id or not governance.is_mastery_node(node_id):
            continue
        answered = [r for r in group if r.get("answered_at") is not None]
        if not answered:
            continue
        objective_id = placement_objective(node_id, pack.id, skill)
        modality = (governance.modalities(node_id) or ["recognition"])[0]
        for row in answered:
            mastery.record_attempt(cur, owner_id, {
                "curriculum_id": curriculum_id if pack.id == "japanese" else pack.id,
                "curriculum_version": str(session["revision"]),
                "objective_id": objective_id, "node_id": node_id,
                "item_id": row["item_id"], "modality": modality,
                "session_id": str(session["id"]), "provider_id": "atma_exams",
                "external_id": f"session:{session['id']}",
                "attempt_id": f"placement:{session['id']}:{row['position']}",
                "prompt": (row.get("question") or {}).get("prompt"),
                "response": row.get("response"), "accepted": row.get("accepted") or [],
                "correct": row.get("correct"), "hinted": False, "marking_tier": "placement",
                "event_at": row.get("answered_at") or now,
            })
        correct = sum(bool(r.get("correct")) for r in answered)
        allocated.append({"skill": skill, "node_id": node_id, "objective_id": objective_id,
                          "questions": len(answered),
                          "demonstrated_score": round(100.0 * correct / len(answered), 2)})
    # Placement items come from the exam pack, not the daily curriculum item set.
    replayed = mastery.replay_objectives(cur, owner_id, [a["objective_id"] for a in allocated],
                                         curriculum_id="ja" if pack.id == "japanese" else pack.id, now=now)
    for entry in allocated:
        reduced = replayed[entry["objective_id"]]
        entry.update(demonstrated_score=reduced.get("demonstrated_score", entry["demonstrated_score"]),
                     coverage=reduced.get("coverage", 1.0), rank=reduced.get("rank"))
    return {"session_id": str(session["id"]), "exam": pack.id, "allocated": allocated,
            "practice_completions": 0}


def apply_exam_close(cur, session: Mapping[str, Any], rows: List[Mapping[str, Any]]) -> None:
    """Called when an exam session ends. Placement allocates mastery; other kinds update recall."""
    if session.get("kind") == "placement":
        allocate_from_session(cur, int(session["owner_id"]), str(session["id"]))
        return
    pack = exams.pack_for(cur, session)
    if pack.author:
        return
    nodes = _skill_nodes(pack)
    now = session.get("finished_at") or _now()
    touched = set()
    for row in rows:
        if row.get("answered_at") is None:
            continue
        node_id = nodes.get(row["skill"])
        if not node_id or not governance.is_mastery_node(node_id):
            continue
        refs = governance.curriculum_refs(node_id)
        if not refs:
            continue
        objective_id = placement_objective(node_id, pack.id, row["skill"])
        modality = (governance.modalities(node_id) or ["recognition"])[0]
        mastery.record_attempt(cur, int(session["owner_id"]), {
            "curriculum_id": "ja" if pack.id == "japanese" else pack.id,
            "curriculum_version": str(session["revision"]),
            "objective_id": objective_id, "node_id": node_id,
            "item_id": row["item_id"], "modality": modality,
            "session_id": str(session["id"]), "provider_id": "atma_exams",
            "external_id": f"session:{session['id']}",
            "attempt_id": f"exam:{session['id']}:{row['position']}",
            "response": row.get("response"), "accepted": row.get("accepted") or [],
            "correct": row.get("correct"), "hinted": False, "marking_tier": "pack",
            "event_at": row.get("answered_at") or now,
        })
        touched.add(objective_id)
    curriculum_id = "ja" if pack.id == "japanese" else pack.id
    known = []
    for objective_id in touched:
        try:
            mastery.load_objective(objective_id, curriculum_id)
        except Exception:
            continue
        known.append(objective_id)
    mastery.replay_objectives(cur, int(session["owner_id"]), known, curriculum_id=curriculum_id, now=now)

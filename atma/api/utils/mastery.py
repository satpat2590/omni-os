"""Durable mastery state: reducer, decay, replay, prerequisites and rank rollups (OMNI-176).

Mastery nodes keep a bounded 0..100 score per modality. Accumulating nodes keep a practice
count. Dual nodes keep both. Time spent, a self-report, or a client-supplied score never
establishes mastery.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from psycopg2.extras import Json

from . import curriculum as curricula
from . import soul_governance as governance
from .trusted_grade import grade_response

POLICY_VERSION = "1"
UNLOCK_SCORE = 80
REVIEW_DAYS = 14
STAGE2 = timedelta(hours=24)
STAGE3 = timedelta(days=7)
DECAY_HALF_LIFE_DAYS = 14
PRACTICE_TIERS = ("participation", "study_app", "pack", "placement", "agent_asked")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    raise ValueError(f"Expected datetime, got {value!r}")


def rank_for(score: float, coverage: float, assessed: bool) -> str:
    if not assessed:
        return "unassessed"
    if score >= 100 and coverage >= 1.0:
        return "mastered"
    if score >= 80:
        return "established"
    return "developing"


def decay_score(demonstrated: float, last_at: Optional[datetime], now: datetime,
                review_days: int = REVIEW_DAYS) -> Tuple[float, str]:
    """Keep the historical demonstrated score; label current mastery stale after the review window.

    After the due date, current_score decays with a 14-day half-life so the UI can show
    retention without rewriting earned history. Missing observations are stale, not forgotten.
    """
    if last_at is None:
        return 0.0, "unassessed"
    age = now - last_at
    if age <= timedelta(days=review_days):
        return float(demonstrated), "fresh"
    extra_days = max(0.0, (age - timedelta(days=review_days)).total_seconds() / 86400.0)
    factor = 0.5 ** (extra_days / DECAY_HALF_LIFE_DAYS)
    return round(max(0.0, min(100.0, demonstrated * factor)), 2), "stale"


def reduce_attempts(attempts: Sequence[Mapping[str, Any]], *, item_ids: Sequence[str],
                    modalities: Sequence[str], now: Optional[datetime] = None,
                    policy: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Replay eligible first responses in canonical event order.

    Canonical order is (event time, provider ID, session ID, attempt ID). Arrival order is
    never a grading input. Only unassisted first responses from distinct sessions advance a
    stage. Hints neither advance nor fail. An incorrect eligible response resets the pair.
    """
    now = now or utcnow()
    policy = dict(policy or {})
    stage2 = timedelta(hours=int(policy.get("stage2_hours") or 24))
    stage3 = timedelta(days=int(policy.get("stage3_days") or 7))
    review_days = int(policy.get("review_days") or REVIEW_DAYS)

    pairs = [(item_id, modality) for item_id in item_ids for modality in modalities]
    state = {pair: {"stage": 0, "stage_at": None, "due_at": None} for pair in pairs}
    seen_session_item: set[Tuple[str, str, str]] = set()
    used_ids: List[Any] = []
    assessed = False
    mastered = peak = 0

    ordered = sorted(
        attempts,
        key=lambda row: (
            _aware(row["event_at"]),
            str(row.get("provider_id") or ""),
            str(row.get("session_id") or ""),
            str(row.get("attempt_id") or ""),
        ),
    )
    for row in ordered:
        item_id = str(row["item_id"])
        modality = str(row["modality"])
        pair = (item_id, modality)
        if pair not in state:
            continue
        session_key = (str(row.get("session_id") or ""), item_id, modality)
        if session_key in seen_session_item:
            continue
        seen_session_item.add(session_key)
        if row.get("hinted"):
            continue
        if row.get("marking_tier") == "participation":
            continue
        if row.get("correct") is None and row.get("response") is None:
            continue
        accepted = row.get("accepted") or []
        if isinstance(accepted, str):
            accepted = [accepted]
        correct = row.get("correct")
        if accepted:
            correct = grade_response(accepted, row.get("response"))
        if correct is None:
            continue
        assessed = True
        if row.get("id") is not None:
            used_ids.append(row["id"])
        event_at = _aware(row["event_at"])
        current = state[pair]
        stage = int(current["stage"])
        stage_at = current["stage_at"]
        if not correct:
            if stage == 3:
                mastered -= 1
            current["stage"] = 1 if stage >= 1 else 0
            current["stage_at"] = event_at
            current["due_at"] = None
        elif stage <= 0:
            current["stage"] = 1
            current["stage_at"] = event_at
        elif stage == 1 and stage_at is not None and event_at - _aware(stage_at) >= stage2:
            current["stage"] = 2
            current["stage_at"] = event_at
        elif stage == 2 and stage_at is not None and event_at - _aware(stage_at) >= stage3:
            current["stage"] = 3
            current["stage_at"] = event_at
            current["due_at"] = event_at + timedelta(days=review_days)
            mastered += 1
            peak = max(peak, mastered)
        elif stage == 3:
            current["due_at"] = event_at + timedelta(days=review_days)
            current["stage_at"] = event_at

    n = len(pairs) or 1
    observed = sum(1 for pair in pairs if state[pair]["stage_at"] is not None)
    demonstrated = round(100.0 * mastered / n, 2) if pairs else 0.0
    # High-water mark over this replay, so revoked proof lowers it on the next one.
    learned = round(100.0 * peak / n, 2) if pairs else 0.0
    coverage = round(observed / n, 4) if pairs else 0.0
    last_at = None
    for pair in pairs:
        stamp = state[pair]["stage_at"]
        if stamp is not None and (last_at is None or _aware(stamp) > last_at):
            last_at = _aware(stamp)
    current_score, freshness = decay_score(demonstrated, last_at, now, review_days)
    if not assessed:
        freshness = "unassessed"
        current_score = 0.0
    return {
        "demonstrated_score": demonstrated,
        "learned_score": learned,
        "current_score": current_score,
        "coverage": coverage,
        "rank": rank_for(demonstrated, coverage, assessed),
        "freshness": freshness,
        "assessed": assessed,
        "item_state": {f"{i}|{m}": state[(i, m)] for i, m in pairs},
        "source_attempt_ids": used_ids,
        "last_assessed_at": last_at,
        "pairs": n,
        "mastered_pairs": mastered,
    }


def node_progress_mode(node_id: str) -> str:
    return governance.progress_mode(node_id)


def load_objective(objective_id: str, curriculum_id: str = "ja") -> Tuple[Dict[str, Any], Dict[str, Any]]:
    pack = curricula.load(curriculum_id)
    return pack, curricula.objective(pack, objective_id)


def _load_attempts(cur, owner_id: int, objective_id: str) -> List[Dict[str, Any]]:
    cur.execute(
        """SELECT id, item_id, modality, session_id, provider_id, attempt_id, response, accepted,
                  correct, hinted, marking_tier, event_at
             FROM public.mastery_attempts
            WHERE owner_id = %s AND objective_id = %s
            ORDER BY event_at, provider_id, session_id, attempt_id""",
        (int(owner_id), objective_id),
    )
    return [dict(r) for r in cur.fetchall()]


def _reduce_objective_attempts(attempts: Sequence[Mapping[str, Any]], obj: Mapping[str, Any], *,
                               now: datetime, policy: Mapping[str, Any],
                               modality: Optional[str] = None) -> Dict[str, Any]:
    node_id = str(obj["node"])
    mods = [modality] if modality else list(obj.get("modalities") or governance.modalities(node_id) or ["recognition"])
    items = [str(item["id"]) for item in obj.get("items") or []]
    curriculum_attempts = [row for row in attempts if row.get("marking_tier") != "placement"]
    if modality:
        curriculum_attempts = [row for row in curriculum_attempts if row.get("modality") == modality]
        placed_rows = [row for row in attempts if row.get("modality") == modality]
    else:
        placed_rows = list(attempts)
    reduced = reduce_attempts(curriculum_attempts, item_ids=items, modalities=mods, now=now, policy=policy)
    placed = reduce_placement(placed_rows, now=now, policy=policy)
    if placed is not None:
        reduced = combine_placement(reduced, placed)
    return reduced


def replay_objective(cur, owner_id: int, objective_id: str, *, curriculum_id: str = "ja",
                     now: Optional[datetime] = None) -> Dict[str, Any]:
    """Rebuild one objective's projection from its valid event stream."""
    now = now or utcnow()
    pack, obj = load_objective(objective_id, curriculum_id)
    policy = curricula.policy(pack)
    node_id = str(obj["node"])
    attempts = _load_attempts(cur, owner_id, objective_id)
    reduced = _reduce_objective_attempts(attempts, obj, now=now, policy=policy)
    mode = governance.progress_mode(node_id)
    _write_objective_projection(cur, owner_id, objective_id, node_id, reduced, now)
    refresh_node_projection(cur, owner_id, node_id, now=now, curriculum_id=curriculum_id)
    for key, st in reduced["item_state"].items():
        item_id, modality = key.split("|", 1)
        cur.execute(
            """INSERT INTO public.mastery_item_state
                   (owner_id, objective_id, item_id, modality, stage, stage_at, due_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (owner_id, objective_id, item_id, modality) DO UPDATE SET
                   stage = EXCLUDED.stage, stage_at = EXCLUDED.stage_at, due_at = EXCLUDED.due_at""",
            (int(owner_id), objective_id, item_id, modality, int(st["stage"]), st["stage_at"], st["due_at"]),
        )
    stored = objective_projection(cur, owner_id, objective_id) or reduced
    return {**reduced, "node_id": node_id, "objective_id": objective_id, "progress_mode": mode,
            "demonstrated_score": float(stored["demonstrated_score"]),
            "coverage": float(stored["coverage"]), "rank": stored["rank"],
            "freshness": stored["freshness"]}


def reduce_placement(attempts: Sequence[Mapping[str, Any]], *, now: Optional[datetime] = None,
                     policy: Optional[Mapping[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Score placement attempts even when exam item IDs are not curriculum item IDs."""
    now = now or utcnow()
    policy = dict(policy or {})
    review_days = int(policy.get("review_days") or REVIEW_DAYS)
    first: Dict[str, Mapping[str, Any]] = {}
    ordered = sorted(
        (row for row in attempts if row.get("marking_tier") == "placement"),
        key=lambda row: (_aware(row["event_at"]), str(row.get("attempt_id") or "")),
    )
    for row in ordered:
        item_id = str(row.get("item_id") or "")
        if not item_id or item_id in first or row.get("correct") is None:
            continue
        first[item_id] = row
    if not first:
        return None
    correct = sum(bool(row.get("correct")) for row in first.values())
    n = len(first)
    score = round(100.0 * correct / n, 2)
    last_at = max(_aware(row["event_at"]) for row in first.values())
    current, freshness = decay_score(score, last_at, now, review_days)
    return {
        "demonstrated_score": score,
        "learned_score": score,
        "current_score": current,
        "coverage": 1.0,
        "rank": rank_for(score, 1.0, True),
        "freshness": freshness,
        "assessed": True,
        "source_attempt_ids": [row["id"] for row in first.values() if row.get("id") is not None],
        "last_assessed_at": last_at,
        "item_state": {},
    }


def combine_placement(curriculum: Mapping[str, Any], placed: Mapping[str, Any]) -> Dict[str, Any]:
    """Placement can satisfy an objective; it never lowers a stronger curriculum result."""
    learned = max(float(curriculum["learned_score"]), float(placed["learned_score"]))
    if not curriculum.get("assessed"):
        merged = dict(placed)
        merged["item_state"] = dict(curriculum.get("item_state") or {})
        return merged
    if float(placed["demonstrated_score"]) > float(curriculum["demonstrated_score"]) or (
        float(placed["demonstrated_score"]) == float(curriculum["demonstrated_score"])
        and float(placed["coverage"]) > float(curriculum["coverage"])
    ):
        merged = dict(curriculum)
        merged.update({k: placed[k] for k in (
            "demonstrated_score", "current_score", "coverage", "rank",
            "freshness", "assessed", "last_assessed_at",
        )})
        merged["learned_score"] = learned
        merged["source_attempt_ids"] = list(curriculum.get("source_attempt_ids") or []) + list(
            placed.get("source_attempt_ids") or [])
        return merged
    return {**curriculum, "learned_score": learned}


def _write_objective_projection(cur, owner_id, objective_id, node_id, reduced, now):
    cur.execute(
        """INSERT INTO public.mastery_objective_projections
               (owner_id, objective_id, node_id, demonstrated_score, learned_score, current_score,
                coverage, rank, freshness, last_assessed_at, updated_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (owner_id, objective_id) DO UPDATE SET
               node_id = EXCLUDED.node_id,
               demonstrated_score = EXCLUDED.demonstrated_score,
               learned_score = EXCLUDED.learned_score,
               current_score = EXCLUDED.current_score,
               coverage = EXCLUDED.coverage,
               rank = EXCLUDED.rank,
               freshness = EXCLUDED.freshness,
               last_assessed_at = EXCLUDED.last_assessed_at,
               updated_at = EXCLUDED.updated_at""",
        (int(owner_id), objective_id, node_id, reduced["demonstrated_score"], reduced["learned_score"],
         reduced["current_score"], reduced["coverage"], reduced["rank"], reduced["freshness"],
         reduced.get("last_assessed_at"), now),
    )


def objective_projection(cur, owner_id: int, objective_id: str) -> Optional[Dict[str, Any]]:
    cur.execute(
        """SELECT * FROM public.mastery_objective_projections
            WHERE owner_id = %s AND objective_id = %s""",
        (int(owner_id), objective_id),
    )
    row = cur.fetchone()
    return dict(row) if row else None


def _practice_count(cur, owner_id: int, node_id: str) -> int:
    cur.execute(
        """SELECT count(*) AS n FROM public.mastery_attempts
            WHERE owner_id = %s AND node_id = %s AND marking_tier = ANY(%s)""",
        (int(owner_id), node_id, list(PRACTICE_TIERS)),
    )
    return int(cur.fetchone()["n"])


def _unassessed() -> Dict[str, Any]:
    return {
        "demonstrated_score": 0, "learned_score": 0, "current_score": 0, "coverage": 0,
        "rank": "unassessed", "freshness": "unassessed", "assessed": False,
        "source_attempt_ids": [], "last_assessed_at": None,
    }


def _choose_assessed(rows: Sequence[Mapping[str, Any]], node_id: str) -> Tuple[Dict[str, Any], str]:
    assessed = [r for r in rows if r.get("rank") and r["rank"] != "unassessed"]
    if not assessed:
        chosen_id = str(rows[0]["objective_id"]) if rows else node_id
        return _unassessed(), chosen_id
    refs = governance.curriculum_refs(node_id)
    order = {oid: idx for idx, oid in enumerate(refs)}
    chosen = max(assessed, key=lambda r: (order.get(r["objective_id"], -1), float(r["coverage"]),
                                          float(r["demonstrated_score"])))
    reduced = {
        "demonstrated_score": float(chosen["demonstrated_score"]),
        "learned_score": float(chosen["learned_score"]),
        "current_score": float(chosen["current_score"]),
        "coverage": float(chosen["coverage"]),
        "rank": chosen["rank"],
        "freshness": chosen["freshness"],
        "assessed": True,
        "source_attempt_ids": list(chosen.get("source_attempt_ids") or []),
        "last_assessed_at": chosen.get("last_assessed_at"),
    }
    return reduced, str(chosen["objective_id"])


def refresh_node_projection(cur, owner_id: int, node_id: str, *, now: Optional[datetime] = None,
                            practice: Optional[int] = None, curriculum_id: str = "ja") -> Optional[Dict[str, Any]]:
    """Aggregate assessed objectives that share ``node_id``. Unassessed siblings cannot wipe progress."""
    del practice  # Practice is always recomputed from stored attempts.
    now = now or utcnow()
    cur.execute(
        """SELECT * FROM public.mastery_objective_projections
            WHERE owner_id = %s AND node_id = %s""",
        (int(owner_id), node_id),
    )
    rows = [dict(r) for r in cur.fetchall()]
    mode = governance.progress_mode(node_id)
    reduced, chosen_id = _choose_assessed(rows, node_id)
    practice_n = _practice_count(cur, owner_id, node_id)
    _write_projection(cur, owner_id, node_id, "", mode, reduced, practice_n, now, chosen_id)

    pack = curricula.load(curriculum_id)
    policy = curricula.policy(pack)
    objectives = curricula.objectives_for_node(pack, node_id)
    modalities = list(governance.modalities(node_id))
    for obj in objectives:
        for modality in obj.get("modalities") or []:
            if modality not in modalities:
                modalities.append(str(modality))
    for modality in modalities:
        modality_rows = []
        for obj in objectives:
            attempts = _load_attempts(cur, owner_id, str(obj["id"]))
            part = _reduce_objective_attempts(attempts, obj, now=now, policy=policy, modality=str(modality))
            modality_rows.append({**part, "objective_id": str(obj["id"])})
        part, part_id = _choose_assessed(modality_rows, node_id)
        _write_projection(cur, owner_id, node_id, str(modality), mode, part, practice_n, now, part_id)
    return projection(cur, owner_id, node_id)


def _write_projection(cur, owner_id, node_id, modality, mode, reduced, practice, now, objective_id):
    cur.execute(
        """SELECT id FROM public.mastery_assessments
            WHERE owner_id = %s AND node_id = %s AND modality = %s
            ORDER BY created_at DESC, id DESC LIMIT 1""",
        (int(owner_id), node_id, modality),
    )
    prev = cur.fetchone()
    cur.execute(
        """INSERT INTO public.mastery_assessments
               (owner_id, node_id, objective_id, modality, policy_version, demonstrated_score,
                learned_score, current_score, coverage, rank, freshness, verdict, reason,
                source_attempt_ids, supersedes)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING id""",
        (int(owner_id), node_id, objective_id, modality, POLICY_VERSION,
         reduced["demonstrated_score"], reduced["learned_score"], reduced["current_score"],
         reduced["coverage"], reduced["rank"], reduced["freshness"],
         reduced["rank"], "replay", reduced["source_attempt_ids"],
         int(prev["id"]) if prev else None),
    )
    assessment_id = int(cur.fetchone()["id"])
    accumulating = practice if governance.is_accumulating_node(node_id) else 0
    demonstrated = reduced["demonstrated_score"] if governance.is_mastery_node(node_id) else 0
    cur.execute(
        """INSERT INTO public.mastery_projections
               (owner_id, node_id, modality, progress_mode, demonstrated_score, learned_score,
                current_score, coverage, rank, freshness, accumulating_practice, last_assessed_at,
                assessment_id, updated_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (owner_id, node_id, modality) DO UPDATE SET
               progress_mode = EXCLUDED.progress_mode,
               demonstrated_score = EXCLUDED.demonstrated_score,
               learned_score = EXCLUDED.learned_score,
               current_score = EXCLUDED.current_score,
               coverage = EXCLUDED.coverage,
               rank = EXCLUDED.rank,
               freshness = EXCLUDED.freshness,
               accumulating_practice = EXCLUDED.accumulating_practice,
               last_assessed_at = EXCLUDED.last_assessed_at,
               assessment_id = EXCLUDED.assessment_id,
               updated_at = EXCLUDED.updated_at""",
        (int(owner_id), node_id, modality, mode, demonstrated, reduced["learned_score"],
         reduced["current_score"] if governance.is_mastery_node(node_id) else 0,
         reduced["coverage"], reduced["rank"] if governance.is_mastery_node(node_id) else "unassessed",
         reduced["freshness"], accumulating, reduced["last_assessed_at"], assessment_id, now),
    )


def record_attempt(cur, owner_id: int, payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Append one attempt. Same (owner, provider, attempt_id) is idempotent."""
    cur.execute(
        """INSERT INTO public.mastery_attempts
               (owner_id, curriculum_id, curriculum_version, objective_id, node_id, item_id, modality,
                session_id, provider_id, external_id, attempt_id, prompt, response, accepted, correct,
                hinted, marking_tier, event_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (owner_id, provider_id, attempt_id) DO NOTHING
           RETURNING *""",
        (int(owner_id), payload["curriculum_id"], payload["curriculum_version"], payload["objective_id"],
         payload["node_id"], payload["item_id"], payload["modality"], payload["session_id"],
         payload["provider_id"], payload["external_id"], payload["attempt_id"], payload.get("prompt"),
         payload.get("response"), Json(payload.get("accepted") or []), payload.get("correct"),
         bool(payload.get("hinted")), payload.get("marking_tier") or "pack", payload["event_at"]),
    )
    row = cur.fetchone()
    if row is None:
        cur.execute(
            """SELECT * FROM public.mastery_attempts
                WHERE owner_id = %s AND provider_id = %s AND attempt_id = %s""",
            (int(owner_id), payload["provider_id"], payload["attempt_id"]),
        )
        row = cur.fetchone()
    return dict(row)


def projection(cur, owner_id: int, node_id: str, modality: str = "") -> Optional[Dict[str, Any]]:
    cur.execute(
        """SELECT * FROM public.mastery_projections
            WHERE owner_id = %s AND node_id = %s AND modality = %s""",
        (int(owner_id), node_id, modality),
    )
    row = cur.fetchone()
    return dict(row) if row else None


def list_projections(cur, owner_id: int, subtree: Optional[str] = None) -> List[Dict[str, Any]]:
    if subtree:
        ids = governance.subtree_ids(subtree)
        if not ids:
            return []
        cur.execute(
            """SELECT * FROM public.mastery_projections
                WHERE owner_id = %s AND node_id = ANY(%s)
                ORDER BY node_id, modality""",
            (int(owner_id), ids),
        )
    else:
        cur.execute(
            """SELECT * FROM public.mastery_projections WHERE owner_id = %s ORDER BY node_id, modality""",
            (int(owner_id),),
        )
    return [dict(r) for r in cur.fetchall()]


def objective_unlocked(cur, owner_id: int, objective_id: str, *, curriculum_id: str = "ja",
                       now: Optional[datetime] = None, for_milestone: bool = False) -> Dict[str, Any]:
    pack, obj = load_objective(objective_id, curriculum_id)
    missing = []
    for prereq in obj.get("prerequisites") or []:
        target = prereq["objective"]
        replay_objective(cur, owner_id, target, curriculum_id=curriculum_id, now=now)
        proj = objective_projection(cur, owner_id, target)
        score = float(proj["demonstrated_score"]) if proj else 0.0
        coverage = float(proj["coverage"]) if proj else 0.0
        freshness = proj["freshness"] if proj else "unassessed"
        need = float(prereq.get("min_score") or UNLOCK_SCORE)
        need_cov = float(prereq.get("coverage") or 1.0)
        need_fresh = bool(prereq.get("fresh") or for_milestone)
        ok = score >= need and coverage >= need_cov and (freshness == "fresh" or not need_fresh)
        if not ok:
            missing.append({"objective": target, "score": score, "coverage": coverage,
                            "freshness": freshness, "need": need})
    return {"objective_id": objective_id, "unlocked": not missing, "missing": missing}


def node_unlocks(cur, owner_id: int, node_id: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    missing = []
    for prereq in governance.prerequisites(node_id):
        proj = projection(cur, owner_id, prereq["node"])
        score = float(proj["demonstrated_score"]) if proj else 0.0
        coverage = float(proj["coverage"]) if proj else 0.0
        freshness = proj["freshness"] if proj else "unassessed"
        need_fresh = prereq["kind"] == "required_for_milestone"
        ok = score >= UNLOCK_SCORE and coverage >= 1.0 and (freshness == "fresh" or not need_fresh)
        if not ok:
            missing.append({**prereq, "score": score, "coverage": coverage, "freshness": freshness})
    return {"node_id": node_id, "unlocked": not missing, "missing": missing,
            "progress_mode": governance.progress_mode(node_id)}


def subtree_rollup(cur, owner_id: int, root_id: str, *, curriculum_id: Optional[str] = "ja",
                   now: Optional[datetime] = None) -> Dict[str, Any]:
    """Curriculum rank from declared required objectives. Never sums parent + children."""
    now = now or utcnow()
    pack = curricula.load(curriculum_id) if curriculum_id else {}
    required = list((pack.get("rank_policy") or {}).get("curriculum_required") or [])
    rows = []
    scores = []
    all_mastered = True
    for oid in required:
        reduced = replay_objective(cur, owner_id, oid, curriculum_id=curriculum_id, now=now)
        rows.append({"objective_id": oid, "node_id": reduced["node_id"], "rank": reduced["rank"],
                     "demonstrated_score": reduced["demonstrated_score"], "coverage": reduced["coverage"],
                     "freshness": reduced["freshness"]})
        scores.append(reduced["demonstrated_score"] if reduced["assessed"] else 0.0)
        if reduced["rank"] != "mastered" or reduced["freshness"] != "fresh":
            all_mastered = False
    coverage = (sum(1 for r in rows if r["rank"] != "unassessed") / len(rows)) if rows else 0.0
    mean = round(sum(scores) / len(scores), 2) if scores else 0.0
    rank = "mastered" if all_mastered and rows else rank_for(mean, coverage, any(r["rank"] != "unassessed" for r in rows))
    return {
        "root": root_id,
        "progress_mode": governance.progress_mode(root_id),
        "rank": rank,
        "coverage": round(coverage, 4),
        "score": mean,
        "objectives": rows,
        "note": "A repeated easy objective cannot offset an untested required one.",
    }


def milestone_ready(cur, owner_id: int, *, curriculum_id: str = "ja",
                    now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Unlock state of the curriculum's milestone objective, or None if it declares none."""
    pack = curricula.load(curriculum_id)
    for obj in pack.get("objectives") or []:
        if obj.get("milestone"):
            return objective_unlocked(cur, owner_id, str(obj["id"]),
                                      curriculum_id=curriculum_id, now=now, for_milestone=True)
    return None


def write_snapshot(cur, owner_id: int, node_id: str, *, score: float, coverage: float,
                   marking_tier: str, now: Optional[datetime] = None, modality: str = "") -> Dict[str, Any]:
    """Write a bounded mastery snapshot from a graded assessment (placement or pack exam)."""
    now = now or utcnow()
    score = max(0.0, min(100.0, float(score)))
    coverage = max(0.0, min(1.0, float(coverage)))
    assessed = coverage > 0
    rank = rank_for(score, coverage, assessed)
    current, freshness = decay_score(score, now if assessed else None, now)
    reduced = {
        "demonstrated_score": score, "learned_score": score, "current_score": current,
        "coverage": coverage, "rank": rank, "freshness": freshness, "assessed": assessed,
        "source_attempt_ids": [], "last_assessed_at": now if assessed else None,
    }
    _write_projection(cur, owner_id, node_id, modality, governance.progress_mode(node_id),
                      reduced, 0, now, marking_tier)
    return projection(cur, owner_id, node_id, modality) or reduced


def overview(cur, owner_id: int, subtree: str = "mental/languages/japanese") -> Dict[str, Any]:
    # Replay first so the response and the persisted node rows describe the same state.
    curriculum_id = curricula.for_subtree(subtree)
    rollup = subtree_rollup(cur, owner_id, subtree, curriculum_id=curriculum_id)
    milestone = milestone_ready(cur, owner_id, curriculum_id=curriculum_id) if curriculum_id else None
    nodes = []
    for nid in governance.subtree_ids(subtree):
        refresh_node_projection(cur, owner_id, nid, curriculum_id=curriculum_id or "ja")
        proj = projection(cur, owner_id, nid)
        nodes.append({
            "node_id": nid,
            "progress_mode": governance.progress_mode(nid),
            "mastery_requires_assessment": governance.mastery_requires_assessment(nid),
            "projection": proj,
            "unlocks": node_unlocks(cur, owner_id, nid),
        })
    return {
        "subtree": subtree,
        "nodes": nodes,
        "rollup": rollup,
        "milestone": milestone,
    }

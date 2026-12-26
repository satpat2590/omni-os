"""Trusted server-side grading for study evidence (OMNI-176 / OMNI-210).

Declarative Dokim rules read metrics derived from graded responses. A client-supplied
score, ``passed`` flag or ``correct`` count is ignored unless the provider is a trusted
grader or the record carries graded first responses the server can recompute.
"""
from __future__ import annotations

import unicodedata
from typing import Any, Dict, Mapping, MutableMapping, Optional, Sequence

TRUSTED_GRADERS = frozenset({"atma_exams", "atma_quiz", "atma_mastery"})
STUDY_SIGNALS = frozenset({"study_session", "quiz_session"})
SCORE_FIELDS = ("score", "passed", "correct", "accuracy", "eligible_correct", "eligible_items")


def normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", str(text)).casefold()
    return "".join(ch for ch in folded if not ch.isspace() and ch not in "-'’")


def grade_response(accepted: Sequence[str], response: Optional[str]) -> bool:
    if response is None or str(response).strip() == "":
        return False
    got = normalize(response)
    return got in {normalize(a) for a in accepted}


def _as_list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def derive_from_graded(responses: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Recompute attempted/correct/score/passed from first graded responses."""
    attempted = 0
    correct = 0
    first: Dict[str, tuple[bool, bool]] = {}
    skills: Dict[str, Dict[str, Any]] = {}
    for row in responses:
        if not isinstance(row, Mapping):
            continue
        attempted += 1
        accepted = row.get("accepted") or row.get("answers") or []
        if isinstance(accepted, str):
            accepted = [accepted]
        ok = row.get("correct")
        if ok is None:
            ok = grade_response(accepted, row.get("response"))
        else:
            # Still recompute when an answer key is present so a forged correct=true cannot stick.
            if accepted:
                ok = grade_response(accepted, row.get("response"))
        correct += bool(ok)
        item_id = str(row.get("item_id") or "")
        if item_id and item_id not in first:
            first[item_id] = (bool(ok), bool(row.get("hinted")))
        skill = str(row.get("skill") or row.get("objective_id") or "")
        if skill:
            tally = skills.setdefault(skill, {"attempted": 0, "correct": 0})
            tally["attempted"] += 1
            tally["correct"] += bool(ok)
    score = round(100.0 * correct / attempted, 2) if attempted else 0.0
    for tally in skills.values():
        tally["passed"] = tally["attempted"] > 0 and (100 * tally["correct"] >= 80 * tally["attempted"])
    eligible = {item: right for item, (right, hinted) in first.items() if not hinted}
    return {
        "attempted": attempted,
        "correct": correct,
        "responses": attempted,
        "distinct_items": len(first) or attempted,
        "eligible_items": len(eligible),
        "eligible_correct": sum(eligible.values()),
        "score": score,
        "passed": attempted > 0 and score >= 80,
        "skills": skills,
        "grading": "server",
    }


def apply_trusted_metrics(provider_id: str, signal_type: str, metrics: Mapping[str, Any]) -> Dict[str, Any]:
    """Return metrics with scores derived from graded responses when this is a study signal."""
    out: Dict[str, Any] = dict(metrics)
    if signal_type not in STUDY_SIGNALS:
        return out
    graded = _as_list(out.get("graded_responses") or out.get("responses"))
    # Trust comes only from the provider identity. A payload field such as
    # ``grading: "server"`` is caller-supplied and never authenticates a record.
    trusted = provider_id in TRUSTED_GRADERS
    if trusted:
        # The exam/quiz engine already graded first responses, including "I don't know".
        # Do not recompute ``passed`` from the subset of typed answers.
        out["grading"] = "server"
        out["untrusted_score"] = False
        return out
    if graded:
        derived = derive_from_graded(graded)
        skills = dict(out.get("skills") or {})
        skills.update(derived["skills"])
        out.update({k: derived[k] for k in (
            "attempted", "correct", "score", "passed", "grading",
            "responses", "distinct_items", "eligible_items", "eligible_correct",
        )})
        if skills:
            out["skills"] = skills
        out["untrusted_score"] = False
        return out
    # Untrusted client-supplied scores cannot satisfy pass/score predicates.
    for field in SCORE_FIELDS:
        if field in out:
            out[f"client_{field}"] = out[field]
            out.pop(field, None)
    skills = out.get("skills")
    if isinstance(skills, MutableMapping):
        cleaned = {}
        for name, tally in skills.items():
            if isinstance(tally, Mapping):
                row = dict(tally)
                if "passed" in row:
                    row["client_passed"] = row.pop("passed")
                if "correct" in row:
                    row["client_correct"] = row.pop("correct")
                cleaned[name] = row
            else:
                cleaned[name] = tally
        out["skills"] = cleaned
    out["passed"] = False
    out["grading"] = "untrusted"
    out["untrusted_score"] = True
    return out

"""Executable reference model for review samples, NOT a production verifier.

Only trusted synthetic sessions are supplied by tests. This does not implement
authentication, durable session issuance, a mastery ledger, or an evidence adapter.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import unicodedata


@dataclass(frozen=True)
class Objective:
    id: str
    version: str
    modality: str
    # (stable item id, visible prompt, accepted readings)
    items: tuple[tuple[str, str, tuple[str, ...]], ...]


VOWELS = Objective(
    "ja.hiragana.vowels", "1", "visual_reading",
    (("a", "あ", ("a",)), ("i", "い", ("i",)), ("u", "う", ("u",)),
     ("e", "え", ("e",)), ("o", "お", ("o",))),
)


@dataclass(frozen=True)
class Response:
    prompt_id: str
    item_id: str
    answer: str
    hinted: bool = False


@dataclass(frozen=True)
class Session:
    id: str
    owner_id: int
    objective_id: str
    version: str
    modality: str
    at: datetime
    responses: tuple[Response, ...]


def _aware(at):
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError("timezone-aware event time required")


def _normal(answer):
    return unicodedata.normalize("NFKC", answer).strip().casefold()


def grade(session, objective=VOWELS, *, owner_id=1):
    """Grade responses against the answer key; never consume a claimed score."""
    _aware(session.at)
    if session.owner_id != owner_id or not session.id:
        raise ValueError("owner/session mismatch")
    if (session.objective_id, session.version, session.modality) != (
        objective.id, objective.version, objective.modality
    ):
        raise ValueError("objective, content version or modality mismatch")
    key = {item: answers for item, _, answers in objective.items}
    if not key or len(key) != len(objective.items):
        raise ValueError("objective requires distinct items")
    prompts, first = set(), {}
    correct = 0
    for response in session.responses:
        if not response.prompt_id or response.prompt_id in prompts:
            raise ValueError("duplicate or empty prompt identity")
        if response.item_id not in key:
            raise ValueError("unknown item")
        if type(response.hinted) is not bool:
            raise ValueError("hint state must be explicit boolean")
        if not isinstance(response.answer, str) or not response.answer.strip():
            raise ValueError("skipped answers must be omitted")
        prompts.add(response.prompt_id)
        right = _normal(response.answer) in {_normal(a) for a in key[response.item_id]}
        correct += int(right)
        first.setdefault(response.item_id, (right, response.hinted))
    eligible = {item: right for item, (right, hinted) in first.items() if not hinted}
    return {
        "objective_id": objective.id, "content_version": objective.version,
        "modality": objective.modality,
        "responses": len(session.responses), "distinct_items": len(first),
        "correct_responses": correct,
        "eligible_items": len(eligible),
        "eligible_correct": sum(eligible.values()),
        "practice_qualifies": len(session.responses) >= 10 and len(first) >= 5,
        "quiz_passed": len(eligible) == len(key) and all(eligible.values()),
        "first": eligible,
    }


def replay(sessions, *, now, objective=VOWELS, owner_id=1):
    """Replay immutable synthetic events; arrival order does not change mastery."""
    _aware(now)
    now = now.astimezone(timezone.utc)
    unique = {}
    for session in sessions:
        grade(session, objective, owner_id=owner_id)
        session = replace(session, at=session.at.astimezone(timezone.utc))
        if session.at > now:
            raise ValueError("future session cannot establish mastery")
        old = unique.setdefault(session.id, session)
        if old != session:
            raise ValueError("conflicting session replay")
    states = {item: {"stage": 0, "anchor": None, "last_recall": None, "observed": False}
              for item, _, _ in objective.items}
    learned = 0.0
    for session in sorted(unique.values(), key=lambda s: (s.at, s.id)):
        for item, right in grade(session, objective, owner_id=owner_id)["first"].items():
            state = states[item]
            state["observed"] = True
            if not right:
                if state["stage"]:
                    state.update(stage=1, anchor=session.at, last_recall=None)
                continue
            stage = state["stage"]
            if stage == 0:
                state.update(stage=1, anchor=session.at)
            elif stage == 1 and session.at - state["anchor"] >= timedelta(days=1):
                state.update(stage=2, anchor=session.at)
            elif stage == 2 and session.at - state["anchor"] >= timedelta(days=7):
                state.update(stage=3, last_recall=session.at)
            elif stage == 3:
                state["last_recall"] = session.at
        score = 100 * sum(s["stage"] == 3 for s in states.values()) / len(states)
        learned = max(learned, score)
    score = 100 * sum(s["stage"] == 3 for s in states.values()) / len(states)
    coverage = sum(s["observed"] for s in states.values()) / len(states)
    due = sorted(item for item, s in states.items()
                 if s["stage"] == 3 and now - s["last_recall"] >= timedelta(days=14))
    rank = ("unassessed" if not coverage else "mastered" if score == 100
            else "established" if score >= 80 else "developing")
    return {
        "objective_id": objective.id, "modality": objective.modality,
        "stages": {item: state["stage"] for item, state in states.items()},
        "coverage": coverage, "demonstrated_score": score,
        "learned_score": learned, "rank": rank,
        "freshness": "stale" if due else "current" if score == 100 else "not_established",
        "due_items": due, "unique_sessions": len(unique),
        "handwriting": "unassessed", "speaking": "unassessed", "listening": "unassessed",
        "full_hiragana": "unassessed",
    }


def rule(*, quiz=False):
    """Existing Dokim JSON rule, for a trusted test-only study-session provider."""
    thresholds = (
        [("eligible_items", ">=", 5), ("eligible_correct", ">=", 5)]
        if quiz else [("responses", ">=", 10), ("distinct_items", ">=", 5)]
    )
    checks = [
        ("objective_id", "==", VOWELS.id), ("content_version", "==", VOWELS.version),
        ("modality", "==", VOWELS.modality), *thresholds,
    ]
    return {
        "match": "all", "auto_complete": True,
        "clauses": [{
            "provider": "review_quiz", "signal": "study_session",
            "predicates": [{"field": field, "op": op, "value": value}
                           for field, op, value in checks],
            "quality_from": {"field": "eligible_correct", "bands": [], "default": 3},
        }],
    }

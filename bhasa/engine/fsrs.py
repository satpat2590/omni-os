"""Pure deterministic FSRS-5 spaced-repetition scheduler and micro-goal queue selector."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence

AGAIN = 1
HARD = 2
GOOD = 3
EASY = 4

VALID_STATES = ("new", "learning", "review", "relearning")

DECAY = -0.5
FACTOR = 19.0 / 81.0

# Standard FSRS-5 default parameter vector (19 weights).
DEFAULT_W: tuple[float, ...] = (
    0.40255, 1.18385, 3.173, 15.69105,
    7.1949, 0.5345, 1.4604, 0.0046,
    1.54575, 0.1192, 1.01925, 1.9395,
    0.11, 0.29605, 2.2698, 0.2315,
    2.9898, 0.51655, 0.6621,
)


@dataclass(frozen=True)
class CardState:
    stability: float = 0.0
    difficulty: float = 5.0
    reps: int = 0
    lapses: int = 0
    state: str = "new"
    last_review_at: Optional[datetime] = None
    due_at: Optional[datetime] = None


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _initial_difficulty(rating: int, w: Sequence[float]) -> float:
    return _clamp(w[4] - math.exp(w[5] * (rating - 1)) + 1.0, 1.0, 10.0)


def retrievability(elapsed_days: float, stability: float) -> float:
    """Probability of recall after ``elapsed_days`` given ``stability`` (days)."""
    if elapsed_days <= 0.0:
        return 1.0
    if stability <= 0.0:
        return 0.0
    return (1.0 + FACTOR * elapsed_days / stability) ** DECAY


def next_interval(
    stability: float,
    desired_retention: float = 0.90,
    max_interval: float = 36500.0,
) -> float:
    """Interval in days at which retrievability drops to ``desired_retention``."""
    if stability <= 0.0:
        return 1.0
    r = _clamp(desired_retention, 0.50, 0.99)
    raw = (stability / FACTOR) * (r ** (1.0 / DECAY) - 1.0)
    return _clamp(raw, 1.0, max_interval)


def _recall_stability(
    difficulty: float,
    stability: float,
    r: float,
    rating: int,
    elapsed_days: float,
    w: Sequence[float],
) -> float:
    s_cur = max(0.1, stability)
    if elapsed_days < 1.0:
        s_next = s_cur * math.exp(w[17] * (rating - 3 + w[18]))
        return max(0.1, s_next)
    hard_penalty = w[15] if rating == HARD else 1.0
    easy_bonus = w[16] if rating == EASY else 1.0
    growth = (
        math.exp(w[8])
        * (11.0 - difficulty)
        * (s_cur ** -w[9])
        * (math.exp(w[10] * (1.0 - r)) - 1.0)
        * hard_penalty
        * easy_bonus
    )
    return max(0.1, s_cur * (growth + 1.0))


def _forget_stability(
    difficulty: float,
    stability: float,
    r: float,
    w: Sequence[float],
) -> float:
    s_cur = max(0.1, stability)
    s_forget = (
        w[11]
        * (difficulty ** -w[12])
        * (((s_cur + 1.0) ** w[13]) - 1.0)
        * math.exp(w[14] * (1.0 - r))
    )
    return _clamp(s_forget, 0.1, s_cur)


def schedule(
    card: CardState,
    rating: int,
    now: datetime,
    *,
    desired_retention: float = 0.90,
    w: Sequence[float] = DEFAULT_W,
) -> CardState:
    """Advance ``card`` deterministically by one review with ``rating`` in 1..4."""
    if rating not in (AGAIN, HARD, GOOD, EASY):
        raise ValueError(f"rating must be in 1..4, got {rating!r}")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if card.state not in VALID_STATES:
        raise ValueError(f"invalid card state {card.state!r}")

    if card.state == "new" or card.reps == 0:
        s0 = max(0.1, w[rating - 1])
        d0 = _initial_difficulty(rating, w)
        if rating == AGAIN:
            return CardState(
                stability=s0,
                difficulty=d0,
                reps=card.reps + 1,
                lapses=card.lapses,
                state="learning",
                last_review_at=now,
                due_at=now + timedelta(minutes=10),
            )
        if rating == HARD:
            return CardState(
                stability=s0,
                difficulty=d0,
                reps=card.reps + 1,
                lapses=card.lapses,
                state="learning",
                last_review_at=now,
                due_at=now + timedelta(hours=12),
            )
        if rating == GOOD:
            days = max(1, round(next_interval(s0, desired_retention)))
            return CardState(
                stability=s0,
                difficulty=d0,
                reps=card.reps + 1,
                lapses=card.lapses,
                state="review",
                last_review_at=now,
                due_at=now + timedelta(days=days),
            )
        # EASY
        good_days = max(1, round(next_interval(max(0.1, w[GOOD - 1]), desired_retention)))
        days = max(good_days + 1, 2, round(next_interval(s0, desired_retention)))
        return CardState(
            stability=s0,
            difficulty=d0,
            reps=card.reps + 1,
            lapses=card.lapses,
            state="review",
            last_review_at=now,
            due_at=now + timedelta(days=days),
        )

    elapsed_days = 0.0
    if card.last_review_at is not None:
        elapsed_days = max(0.0, (now - card.last_review_at).total_seconds() / 86400.0)
    r = retrievability(elapsed_days, card.stability) if card.stability > 0.0 else 0.9

    d_raw = card.difficulty - w[6] * (rating - 3)
    d_mean = _initial_difficulty(EASY, w)
    new_d = _clamp(w[7] * d_mean + (1.0 - w[7]) * d_raw, 1.0, 10.0)

    if rating == AGAIN:
        new_s = _forget_stability(new_d, card.stability, r, w)
        return CardState(
            stability=new_s,
            difficulty=new_d,
            reps=card.reps + 1,
            lapses=card.lapses + 1,
            state="relearning",
            last_review_at=now,
            due_at=now + timedelta(minutes=10),
        )

    s_hard = _recall_stability(new_d, card.stability, r, HARD, elapsed_days, w)
    s_good = max(s_hard, _recall_stability(new_d, card.stability, r, GOOD, elapsed_days, w))
    s_easy = max(s_good, _recall_stability(new_d, card.stability, r, EASY, elapsed_days, w))

    if rating == HARD:
        new_s = s_hard
        interval_days = max(1, round(next_interval(new_s, desired_retention)))
    elif rating == GOOD:
        new_s = s_good
        hard_days = max(1, round(next_interval(s_hard, desired_retention)))
        interval_days = max(hard_days, round(next_interval(new_s, desired_retention)))
    else:
        new_s = s_easy
        hard_days = max(1, round(next_interval(s_hard, desired_retention)))
        good_days = max(hard_days, round(next_interval(s_good, desired_retention)))
        interval_days = max(good_days + 1, round(next_interval(new_s, desired_retention)))

    return CardState(
        stability=new_s,
        difficulty=new_d,
        reps=card.reps + 1,
        lapses=card.lapses,
        state="review",
        last_review_at=now,
        due_at=now + timedelta(days=interval_days),
    )


def _item_matches_pin(item: Mapping[str, Any], modality: str, pin: Mapping[str, Any]) -> bool:
    kind = pin.get("target_kind")
    target_id = str(pin.get("target_id", ""))
    if kind == "item":
        return item.get("item_id") == target_id
    if kind == "level":
        return item.get("level") == target_id
    if kind == "modality":
        return modality == target_id
    if kind == "grammar":
        payload = item.get("payload") or {}
        return payload.get("paradigm") == target_id or item.get("kind") == "morphology" and payload.get("grammar_tag") == target_id
    if kind == "error_tag":
        payload = item.get("payload") or {}
        tags = payload.get("error_tags") or payload.get("tags") or []
        return target_id in tags
    return False


def _default_modality_for_kind(kind: str) -> str:
    return {
        "script": "writing",
        "radical": "recognition",
        "vocab": "recognition",
        "morphology": "production",
        "cloze": "recognition",
        "passage": "reading",
        "audio": "listening",
    }.get(kind, "recognition")


def select_due_queue(
    items: Sequence[Mapping[str, Any]],
    states_by_item: Mapping[str, CardState],
    *,
    levels: Sequence[str] = (),
    active_pins: Sequence[Mapping[str, Any]] = (),
    modality: Optional[str] = None,
    now: datetime,
    limit: int = 10,
    max_new: int = 5,
) -> List[Dict[str, Any]]:
    """Select a bounded, guilt-free micro-goal queue: pinned/due first, then capped new items."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if limit <= 0:
        return []

    level_rank = {lvl: idx for idx, lvl in enumerate(levels)}
    due_entries: List[tuple[tuple[Any, ...], Dict[str, Any]]] = []
    new_entries: List[tuple[tuple[Any, ...], Dict[str, Any]]] = []

    for pack_order, item in enumerate(items):
        item_id = str(item["item_id"])
        kind = str(item.get("kind", "vocab"))
        level = str(item.get("level", "beginner"))
        item_modality = modality or _default_modality_for_kind(kind)
        pinned = any(_item_matches_pin(item, item_modality, pin) for pin in active_pins)
        card = states_by_item.get(item_id)

        if card is None or card.state == "new":
            entry = {
                "item_id": item_id,
                "kind": kind,
                "level": level,
                "modality": item_modality,
                "reason": "pinned" if pinned else "new",
                "retrievability": None,
                "item": dict(item),
            }
            sort_key = (not pinned, level_rank.get(level, len(level_rank)), pack_order, item_id)
            new_entries.append((sort_key, entry))
        elif card.due_at is not None and card.due_at <= now:
            elapsed = 0.0
            if card.last_review_at is not None:
                elapsed = max(0.0, (now - card.last_review_at).total_seconds() / 86400.0)
            r = round(retrievability(elapsed, card.stability), 4)
            entry = {
                "item_id": item_id,
                "kind": kind,
                "level": level,
                "modality": item_modality,
                "reason": "pinned" if pinned else "due",
                "retrievability": r,
                "item": dict(item),
            }
            sort_key = (not pinned, r, item_id)
            due_entries.append((sort_key, entry))

    due_entries.sort(key=lambda pair: pair[0])
    new_entries.sort(key=lambda pair: pair[0])

    selected: List[Dict[str, Any]] = [e for _, e in due_entries[:limit]]
    remaining = limit - len(selected)
    if remaining > 0 and max_new > 0:
        selected.extend(e for _, e in new_entries[: min(remaining, max_new)])
    return selected

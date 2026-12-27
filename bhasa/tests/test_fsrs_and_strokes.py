"""Offline tests for Bhasa FSRS-5 scheduler, stroke evaluator, and graded reader annotator."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bhasa.engine import diagnostics, fsrs, packs, strokes

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def test_fsrs_retrievability_and_new_card_monotonicity():
    assert fsrs.retrievability(0.0, 5.0) == 1.0
    assert fsrs.retrievability(5.0, 0.0) == 0.0
    r1 = fsrs.retrievability(1.0, 5.0)
    r10 = fsrs.retrievability(10.0, 5.0)
    assert 0.0 < r10 < r1 < 1.0

    new_card = fsrs.CardState()
    again = fsrs.schedule(new_card, fsrs.AGAIN, T0)
    hard = fsrs.schedule(new_card, fsrs.HARD, T0)
    good = fsrs.schedule(new_card, fsrs.GOOD, T0)
    easy = fsrs.schedule(new_card, fsrs.EASY, T0)

    assert again.state == "learning"
    assert hard.state == "learning"
    assert good.state == "review"
    assert easy.state == "review"
    assert again.due_at < hard.due_at < good.due_at < easy.due_at
    assert again.reps == hard.reps == good.reps == easy.reps == 1


def test_fsrs_review_progression_and_lapse():
    card = fsrs.schedule(fsrs.CardState(), fsrs.GOOD, T0)
    prev_stability = card.stability
    now = card.due_at
    assert now is not None

    hard = fsrs.schedule(card, fsrs.HARD, now)
    good = fsrs.schedule(card, fsrs.GOOD, now)
    easy = fsrs.schedule(card, fsrs.EASY, now)
    assert hard.due_at <= good.due_at < easy.due_at
    assert good.stability > prev_stability

    lapsed = fsrs.schedule(good, fsrs.AGAIN, good.due_at)
    assert lapsed.state == "relearning"
    assert lapsed.lapses == 1
    assert lapsed.stability <= good.stability
    assert lapsed.due_at == good.due_at + timedelta(minutes=10)

    with pytest.raises(ValueError):
        fsrs.schedule(card, 5, now)
    with pytest.raises(ValueError):
        fsrs.schedule(card, fsrs.GOOD, datetime(2026, 12, 1, 9, 0))


def test_select_due_queue_prioritizes_pins_then_due_then_capped_new():
    items = [
        {"item_id": "a.new1", "kind": "vocab", "level": "n5", "payload": {}},
        {"item_id": "b.new2", "kind": "vocab", "level": "n5", "payload": {}},
        {"item_id": "c.new3", "kind": "vocab", "level": "n5", "payload": {}},
        {"item_id": "d.due_low", "kind": "script", "level": "n5", "payload": {}},
        {"item_id": "e.due_high", "kind": "script", "level": "n5", "payload": {}},
        {"item_id": "f.future", "kind": "script", "level": "n5", "payload": {}},
        {"item_id": "g.pinned_new", "kind": "script", "level": "n4", "payload": {}},
    ]
    states = {
        "d.due_low": fsrs.CardState(
            stability=1.0, difficulty=5.0, reps=2, state="review",
            last_review_at=T0 - timedelta(days=10), due_at=T0 - timedelta(days=2),
        ),
        "e.due_high": fsrs.CardState(
            stability=5.0, difficulty=5.0, reps=2, state="review",
            last_review_at=T0 - timedelta(days=2), due_at=T0 - timedelta(hours=1),
        ),
        "f.future": fsrs.CardState(
            stability=10.0, difficulty=4.0, reps=3, state="review",
            last_review_at=T0 - timedelta(days=1), due_at=T0 + timedelta(days=9),
        ),
    }
    pins = [{"target_kind": "item", "target_id": "g.pinned_new"}]

    queue = fsrs.select_due_queue(
        items,
        states,
        levels=("n5", "n4"),
        active_pins=pins,
        now=T0,
        limit=4,
        max_new=2,
    )
    ids = [q["item_id"] for q in queue]
    assert ids == ["d.due_low", "e.due_high", "g.pinned_new", "a.new1"]
    assert "f.future" not in ids
    assert [q["reason"] for q in queue] == ["due", "due", "pinned", "new"]


def test_svg_parser_supports_commands_and_polylines():
    pts_svg = strokes.parse_stroke("M 10 20 l 10 0 h 10 v 20 q 10 10 20 0 c 5 -5 10 5 15 0 z")
    assert len(pts_svg) >= 20
    assert pts_svg[0] == (10.0, 20.0)
    assert pts_svg[-1] == (10.0, 20.0)

    pts_poly = strokes.parse_stroke([[0, 0], [50, 0], [50, 50]])
    assert pts_poly == [(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)]

    with pytest.raises(ValueError):
        strokes.parse_stroke("")
    with pytest.raises(ValueError):
        strokes.parse_stroke("M 10 @ 20")


def test_stroke_evaluator_handles_match_count_direction_and_order():
    ref = [
        "M 20 20 L 80 20",
        "M 50 20 L 50 85",
    ]
    exact = strokes.evaluate_handwriting(ref, ref)
    assert exact.correct is True
    assert exact.score >= 99.0
    assert exact.error_tags == []

    # Slightly shifted/perturbed user drawing should still pass.
    perturbed = [
        [[22, 23], [50, 21], [78, 22]],
        [[51, 22], [49, 55], [52, 83]],
    ]
    ok = strokes.evaluate_handwriting(perturbed, ref)
    assert ok.correct is True
    assert ok.error_tags == []

    # Empty drawing.
    empty = strokes.evaluate_handwriting([], ref)
    assert empty.correct is False
    assert empty.error_tags == ["empty_drawing"]

    # Wrong stroke count.
    wrong_count = strokes.evaluate_handwriting([ref[0]], ref)
    assert wrong_count.correct is False
    assert wrong_count.error_tags == ["stroke_count"]

    # Reversed stroke direction (e.g., bottom-to-top vertical stroke).
    reversed_stroke = [
        ref[0],
        "M 50 85 L 50 20",
    ]
    rev = strokes.evaluate_handwriting(reversed_stroke, ref)
    assert rev.correct is False
    assert "reversed_stroke" in rev.error_tags

    # Swapped stroke order.
    swapped = [ref[1], ref[0]]
    swap_eval = strokes.evaluate_handwriting(swapped, ref)
    assert swap_eval.correct is False
    assert swap_eval.error_tags == ["stroke_order"]
    assert swap_eval.swapped_indices == [(0, 1), (1, 0)]

    # Katakana シ vs ツ main stroke direction contrast.
    ja = packs.load_pack(packs.PACKS_DIR / "ja" / "pack.yaml")
    by_id = {i["item_id"]: i for i in ja["items"]}
    shi_strokes = by_id["kata.shi"]["payload"]["strokes"]
    tsu_strokes = by_id["kata.tsu"]["payload"]["strokes"]
    cross = strokes.evaluate_handwriting(tsu_strokes, shi_strokes)
    assert cross.correct is False


def test_graded_reader_hides_glosses_for_known_items():
    ja = packs.load_pack(packs.PACKS_DIR / "ja" / "pack.yaml")
    passage = next(i for i in ja["items"] if i["item_id"] == "passage.asagohan")["payload"]
    annotated = diagnostics.annotate_passage_for_learner(passage, {"vocab.mizu", "vocab.gakkou"})

    by_surface = {t["surface"]: t for t in annotated["tokens"]}
    assert by_surface["水"]["known"] is True
    assert by_surface["水"]["show_gloss"] is False
    assert by_surface["学校"]["known"] is True
    assert by_surface["学校"]["show_gloss"] is False
    assert by_surface["朝ごはん"]["known"] is False
    assert by_surface["朝ごはん"]["show_gloss"] is True
    assert 0.0 < annotated["known_token_ratio"] < 1.0

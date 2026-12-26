"""Review samples: synthetic sessions + actual Dokim in a disposable database."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path

import pytest
from psycopg2.extras import Json

from utils import dokim, dokim_runner, dokim_signals, governance
from utils.data import CompletionData, TaskCreate
from utils.dharma import complete_task_record
from utils.routines import Routine
from japanese_review_model import Response, Session, VOWELS, grade, replay, rule

START = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)


def session(name="practice-1", *, day=0, rounds=2, wrong=(), hinted=(), items=None):
    selected = items or [item for item, _, _ in VOWELS.items]
    responses = tuple(
        Response(f"{row}-{item}", item, "x" if item in wrong else item, item in hinted)
        for row in range(rounds) for item in selected
    )
    return Session(name, 1, VOWELS.id, VOWELS.version, VOWELS.modality,
                   START + timedelta(days=day), responses)


@pytest.mark.parametrize("wrong,hinted,practice,quiz", [
    ((), (), True, True), (("o",), (), True, False),
    (("a", "i", "u", "e", "o"), (), True, False),
    ((), ("a",), True, False),
])
def test_practice_and_pass_are_different(wrong, hinted, practice, quiz):
    result = grade(session(wrong=wrong, hinted=hinted))
    assert result["practice_qualifies"] is practice
    assert result["quiz_passed"] is quiz


def test_correction_and_hint_cannot_replace_the_first_response():
    original = session(wrong=("o",), hinted=("a",))
    corrected = replace(original, responses=original.responses[:5] + session().responses[5:])
    result = grade(corrected)
    assert result["eligible_correct"] == 3
    assert result["eligible_items"] == 4
    assert not result["quiz_passed"]


def test_answer_normalization_and_claimed_score_rejection():
    base = session(rounds=1)
    answers = (" Ａ ", "I", "u", "ｅ", "o")
    normalized = replace(base, responses=tuple(
        replace(response, answer=answer) for response, answer in zip(base.responses, answers)
    ))
    assert grade(normalized)["quiz_passed"]
    with pytest.raises(TypeError):
        Response("p", "a", "x", correct=True)
    assert grade(session(wrong=("a",)))["eligible_correct"] == 4


@pytest.mark.parametrize("change", [
    {"owner_id": 2}, {"version": "2"}, {"modality": "speaking"},
    {"objective_id": "ja.katakana.vowels"}, {"at": START.replace(tzinfo=None)},
    {"responses": (Response("p", "unknown", "a"),)},
    {"responses": (Response("p", "a", ""),)},
    {"responses": (Response("p", "a", "a", "false"),)},
    {"responses": (Response("p", "a", "a"), Response("p", "i", "i"))},
])
def test_invalid_sessions_fail_closed(change):
    with pytest.raises(ValueError):
        grade(replace(session(), **change))


def test_partial_coverage_and_repetition_do_not_imply_mastery():
    repeated = [session(f"repeat-{n}", day=n / 48, items=["a", "i"]) for n in range(5)]
    state = replay(repeated, now=START + timedelta(days=1))
    assert state["coverage"] == .4 and state["demonstrated_score"] == 0
    assert state["stages"]["a"] == 1 and state["stages"]["o"] == 0
    assert not grade(repeated[0])["practice_qualifies"]


def test_delayed_recall_boundaries_and_modality_separation():
    first = session("day0")
    near_day1 = session("too-early", day=1 - 1 / 86400)
    assert replay([first, near_day1], now=near_day1.at)["stages"]["a"] == 1
    day1 = session("day1", day=1)
    near_day8 = session("near-day8", day=8 - 1 / 86400)
    assert replay([first, day1, near_day8], now=near_day8.at)["demonstrated_score"] == 0
    day8 = session("day8", day=8)
    state = replay([first, day1, day8], now=day8.at)
    assert state["demonstrated_score"] == 100 and state["rank"] == "mastered"
    for dimension in ("handwriting", "speaking", "listening", "full_hiragana"):
        assert state[dimension] == "unassessed"


def test_duplicates_late_arrivals_conflicts_and_revocation():
    events = [session("day0"), session("day1", day=1), session("day8", day=8)]
    expected = replay(events, now=events[-1].at)
    assert replay([events[2], events[0], events[1], events[1]], now=events[-1].at) == expected
    with pytest.raises(ValueError, match="conflicting"):
        replay(events + [replace(events[0], responses=session(wrong=("a",)).responses)],
               now=events[-1].at)
    with pytest.raises(ValueError, match="future"):
        replay(events, now=START)
    # Removing revoked proof also removes the invalidated high-water score.
    revoked = replay(events[1:], now=events[-1].at)
    assert revoked["learned_score"] == 0


def test_staleness_is_not_failure_and_failure_restarts_delays():
    events = [session("day0"), session("day1", day=1), session("day8", day=8)]
    stale = replay(events, now=START + timedelta(days=22))
    assert stale["demonstrated_score"] == 100 and stale["freshness"] == "stale"
    failure = session("failure", day=23, wrong=("o",))
    failed = replay(events + [failure], now=failure.at)
    assert failed["demonstrated_score"] == 80 and failed["learned_score"] == 100
    assert failed["stages"]["o"] == 1
    too_soon = session("retry", day=23.5)
    assert replay(events + [failure, too_soon], now=too_soon.at)["stages"]["o"] == 1
    recovered = events + [failure, session("repair1", day=24), session("repair2", day=31)]
    assert replay(recovered, now=recovered[-1].at)["demonstrated_score"] == 100


def enable_provider(db):
    db.query("""INSERT INTO public.plugin_configs
        (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
        VALUES (1, 'review_quiz', true, 'atma', true,
        '{"compatible":true,"dokim_sources":["review_quiz"],"signal_types":["study_session"]}'::jsonb,
        ARRAY['sessions'])""")


def task(db, title, *, quiz=False):
    parent = None
    for name in ("Languages", "Japanese", "Hiragana"):
        rows = db.query("SELECT id FROM tags WHERE name=%s AND category='mental' "
                        "AND parent_tag_id IS NOT DISTINCT FROM %s", (name, parent))
        parent = rows[0]["id"] if rows else db.query(
            "INSERT INTO tags(name, category, parent_tag_id) VALUES(%s,'mental',%s) RETURNING id",
            (name, parent))[0]["id"]
    result = governance.create(TaskCreate(
        title=title, tag_id=parent,
        routine=None if quiz else Routine(kind="weekly", count=3, timezone="UTC"),
        verification={"accept": ["owner", "agent", "verifier"], "automated": rule(quiz=quiz)},
    ), assigned=1, creator=1)
    assert db.query("SELECT tag_id FROM task_tags WHERE task_id=%s",
                    (result["id"],)) == [{"tag_id": parent}]
    # Fixed synthetic enrollment, never a live record.
    db.query("UPDATE tasks SET created_at=%s WHERE id=%s",
             (START - timedelta(hours=1), result["id"]))
    return result


def insert_session(db, event, *, override=None):
    normalized = grade(event)
    normalized.pop("first")
    key = {item: answers for item, _, answers in VOWELS.items}
    normalized["graded_responses"] = [
        {"item_id": row.item_id, "response": row.answer, "accepted": list(key[row.item_id]),
         "hinted": row.hinted}
        for row in event.responses
    ]
    if override:
        normalized.update(override)
    payload = json.dumps(normalized, sort_keys=True)
    db.query("""INSERT INTO public.plugin_records
        (owner_id, plugin_id, stream, external_id, record_type, observed_at,
         ended_at, normalized, raw, content_hash)
        VALUES (%s,'review_quiz','sessions',%s,'study_session',%s,%s,%s,'{}'::jsonb,%s)""",
        (event.owner_id, event.id, event.at, event.at, Json(normalized),
         "sha256:" + hashlib.sha256(payload.encode()).hexdigest()))


def run(db, target, at=START):
    return dokim_runner.run_dokim_checks(
        db, owner_id=1, provider_id="review_quiz", task_id=target["id"],
        now=at + timedelta(minutes=1), force_due=True)


def completions(db, target):
    return db.query("SELECT id, task_id, points, credit_state, source FROM task_completions "
                    "WHERE task_id=%s ORDER BY id", (target["id"],))


def test_real_practice_completion_is_verified_and_replay_books_once(clean_db):
    enable_provider(clean_db)
    target = task(clean_db, "Practice the five hiragana vowels")
    insert_session(clean_db, session(wrong=("o",)))
    assert run(clean_db, target)["proactive_completed"] == 1
    rows = completions(clean_db, target)
    assert len(rows) == 1 and rows[0]["credit_state"] == "verified"
    assert rows[0]["source"] == "verifier" and rows[0]["points"] == 10
    assert run(clean_db, target)["proactive_completed"] == 0
    assert completions(clean_db, target) == rows
    proof = dokim.list_assessments(rows[0]["id"], owner_id=1)
    assert any(p["tier"] == "dynamic" and p["verdict"] == "accepted" for p in proof)


@pytest.mark.parametrize("wrong,hinted,items,overrides", [
    (("o",), (), None, None), ((), ("a",), None, None),
    ((), (), ["a", "i"], None),
    ((), (), None, {"modality": "speaking"}),
    ((), (), None, {"content_version": "2"}),
    ((), (), None, {"objective_id": "ja.katakana.vowels"}),
])
def test_real_quiz_does_not_verify_wrong_hinted_partial_or_other_skill(
    clean_db, wrong, hinted, items, overrides
):
    enable_provider(clean_db)
    target = task(clean_db, "Pass an unhinted five-vowel recall check", quiz=True)
    insert_session(clean_db, session(wrong=wrong, hinted=hinted, items=items), override=overrides)
    assert run(clean_db, target)["proactive_completed"] == 0
    assert not completions(clean_db, target)


def test_real_quiz_pass_and_self_report_upgrade_keep_points_once(clean_db):
    enable_provider(clean_db)
    target = task(clean_db, "Pass an unhinted five-vowel recall check", quiz=True)
    before = complete_task_record(target["id"], CompletionData(),
                                  source="self_report", at=START)
    assert before["credit_state"] == "self_verified"
    points = completions(clean_db, target)[0]["points"]
    insert_session(clean_db, session(rounds=1))
    assert run(clean_db, target)["verified"] == 1
    after = completions(clean_db, target)
    assert len(after) == 1 and after[0]["points"] == points
    assert after[0]["credit_state"] == "verified"


def test_characterize_missing_cross_task_session_claim(clean_db):
    """One study session awards participation to at most one task."""
    enable_provider(clean_db)
    one = task(clean_db, "Practice the five hiragana vowels")
    two = task(clean_db, "Review the same five hiragana vowels")
    insert_session(clean_db, session())
    assert run(clean_db, one)["proactive_completed"] == 1
    assert run(clean_db, two)["proactive_completed"] == 0
    assert len(completions(clean_db, one) + completions(clean_db, two)) == 1


def test_generate_review_samples(clean_db, tmp_path):
    """Emit actual DB results plus explicitly simulated temporal mastery."""
    enable_provider(clean_db)
    practice = task(clean_db, "Practice the five hiragana vowels")
    quiz = task(clean_db, "Pass an unhinted five-vowel recall check", quiz=True)
    mixed = session("practice", wrong=("o",))
    insert_session(clean_db, mixed)
    run(clean_db, practice)
    run(clean_db, quiz)
    failed_quiz_rows = completions(clean_db, quiz)
    assert not failed_quiz_rows
    passed = session("quiz-pass", day=1, rounds=1)
    insert_session(clean_db, passed)
    assert run(clean_db, quiz, passed.at)["proactive_completed"] == 1
    # A separate hypothetical learner timeline, not dates slept through in real life.
    spaced = [session("recall-day0", rounds=1), session("recall-day1", day=1, rounds=1),
              session("recall-day8", day=8, rounds=1)]
    samples = {
        "synthetic": True,
        "completion_source": "actual Dokim runner in disposable test database",
        "mastery_source": "test-only reference model with simulated elapsed time",
        "objective": VOWELS.id,
        "soul_tree_node": "mental/languages/japanese/hiragana",
        "assessed_modality": VOWELS.modality,
        "sample_quiz": [{"prompt": prompt, "accepted_answers": list(answers)}
                        for _, prompt, answers in VOWELS.items],
        "practice": {"title": practice["title"], "grade": grade(mixed),
                     "completions": completions(clean_db, practice)},
        "failed_quiz": {"title": quiz["title"], "eligible_correct": 4,
                        "completions": failed_quiz_rows},
        "passed_quiz": {"title": quiz["title"], "grade": grade(passed),
                        "completions": completions(clean_db, quiz)},
        "simulated_mastery": {
            "day0": replay(spaced[:1], now=START),
            "day1": replay(spaced[:2], now=spaced[1].at),
            "day8": replay(spaced, now=spaced[2].at),
            "day22_without_review": replay(spaced, now=START + timedelta(days=22)),
        },
        "limitations": [
            "No live user task or completion was created.",
            "This fixture uses a synthetic provider; durable mastery lives in OMNI-176.",
            "A trusted adapter computes grades; arbitrary telemetry is not proof.",
            "One synthetic session awards participation to at most one task.",
            "Recall intervals are proposed policy, not validated educational thresholds.",
            "Recognition does not establish writing, speaking, listening or all hiragana.",
        ],
    }
    rendered = json.dumps(samples, ensure_ascii=False, indent=2) + "\n"
    destination = Path(os.environ.get("ATMA_JAPANESE_REVIEW_REPORT", tmp_path / "review.json"))
    destination.write_text(rendered)
    if not os.environ.get("ATMA_JAPANESE_REVIEW_REPORT"):
        saved = Path(__file__).resolve().parents[3] / "docs/DOKIM-JAPANESE-REVIEW-SAMPLES.json"
        assert json.loads(saved.read_text()) == samples
    assert samples["practice"]["completions"][0]["credit_state"] == "verified"
    assert samples["passed_quiz"]["completions"][0]["credit_state"] == "verified"
    assert samples["simulated_mastery"]["day8"]["demonstrated_score"] == 100


def test_short_or_missing_practice_never_auto_completes(clean_db):
    enable_provider(clean_db)
    target = task(clean_db, "Practice the five hiragana vowels")
    assert run(clean_db, target)["proactive_completed"] == 0
    insert_session(clean_db, session(rounds=1))
    assert run(clean_db, target)["proactive_completed"] == 0
    assert not completions(clean_db, target)


def test_real_daily_and_weekly_quota_do_not_block_reference_mastery(clean_db):
    enable_provider(clean_db)
    target = task(clean_db, "Practice the five hiragana vowels")
    for day in range(4):
        event = session(f"day-{day}", day=day)
        insert_session(clean_db, event)
        assert run(clean_db, target, event.at)["proactive_completed"] == int(day < 3)
    extra = session("extra-day3", day=3.5)
    insert_session(clean_db, extra)
    assert run(clean_db, target, extra.at)["proactive_completed"] == 0
    assert len(completions(clean_db, target)) == 3
    spaced = [session("first"), session("second", day=1), session("third", day=8)]
    assert replay(spaced, now=spaced[-1].at)["demonstrated_score"] == 100


def test_real_concurrent_replay_keeps_one_award(clean_db):
    from concurrent.futures import ThreadPoolExecutor

    enable_provider(clean_db)
    target = task(clean_db, "Practice the five hiragana vowels")
    insert_session(clean_db, session())
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: run(clean_db, target), range(2)))
    assert sum(result["proactive_completed"] for result in outcomes) == 1
    assert len(completions(clean_db, target)) == 1


def test_real_wrong_owner_and_disabled_provider_supply_no_proof(clean_db):
    enable_provider(clean_db)
    target = task(clean_db, "Practice the five hiragana vowels")
    insert_session(clean_db, session())
    clean_db.query("UPDATE plugin_configs SET enabled=false")
    assert run(clean_db, target)["proactive_completed"] == 0
    clean_db.query("UPDATE plugin_configs SET enabled=true")
    clean_db.query("INSERT INTO users(id,name,user_type) VALUES (2,'Other','human')")
    clean_db.query("UPDATE plugin_records SET owner_id=2")
    clean_db.query("""INSERT INTO plugin_configs
        (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
        SELECT 2, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams
        FROM plugin_configs WHERE owner_id=1""")
    other_signals = dokim_signals.fetch_signals(
        2, START - timedelta(minutes=1), START + timedelta(minutes=1), database=clean_db)
    assert len(other_signals) == 1 and other_signals[0].external_id == "practice-1"
    assert run(clean_db, target)["proactive_completed"] == 0
    assert not completions(clean_db, target)


def test_characterize_trusted_metrics_boundary(clean_db):
    """Declarative rules derive eligible_correct from graded responses, not a client score."""
    enable_provider(clean_db)
    target = task(clean_db, "Pass an unhinted five-vowel recall check", quiz=True)
    wrong = session(wrong=("a", "i", "u", "e", "o"))
    assert grade(wrong)["eligible_correct"] == 0
    insert_session(clean_db, wrong, override={"eligible_correct": 5})
    assert run(clean_db, target)["proactive_completed"] == 0
    assert not completions(clean_db, target)


@pytest.mark.parametrize("year,month,day,next_hour,expected_stage", [
    (2026, 3, 7, 12, 1),  # spring forward: same local hour is only 23 elapsed hours
    (2026, 3, 7, 13, 2),  # now exactly 24 elapsed hours
    (2026, 10, 31, 11, 2),  # fall back: 23 wall-clock hours are 24 elapsed hours
])
def test_stage_delay_uses_elapsed_utc_across_dst(year, month, day, next_hour, expected_stage):
    from zoneinfo import ZoneInfo

    local = datetime(year, month, day, 12, tzinfo=ZoneInfo("America/New_York"))
    first = replace(session("first"), at=local)
    following = (local + timedelta(days=1)).replace(hour=next_hour)
    later = replace(session("later"), at=following)
    assert replay([first, later], now=following)["stages"]["a"] == expected_stage


def test_seven_day_delay_and_fourteen_day_freshness_use_utc():
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    events = [replace(session(str(i)), at=datetime(2026, 3, day, 12, tzinfo=ny))
              for i, day in enumerate((6, 7, 14))]
    assert replay(events, now=events[-1].at)["stages"]["a"] == 2
    events[-1] = replace(events[-1], at=events[-1].at.replace(hour=13))
    assert replay(events, now=events[-1].at)["stages"]["a"] == 3
    february = [replace(session(str(i)), at=datetime(2026, 2, day, 12, tzinfo=ny))
                for i, day in enumerate((20, 21, 28))]
    almost_due = datetime(2026, 3, 14, 12, tzinfo=ny)
    assert replay(february, now=almost_due)["freshness"] == "current"
    assert replay(february, now=almost_due.replace(hour=13))["freshness"] == "stale"


def test_equivalent_timezone_representation_is_an_identical_replay():
    event = session()
    same_instant = replace(event, at=event.at.astimezone(timezone(timedelta(hours=9))))
    assert replay([event, same_instant], now=same_instant.at)["unique_sessions"] == 1

"""Mastery reducer, replay, decay, prerequisites, claims and trusted grading (OMNI-176)."""
from datetime import datetime, timedelta, timezone

import pytest

from utils import curriculum, dokim_runner, dokim_signals, soul_governance as governance, mastery, session_claims
from utils.dharma import complete_task_record
from utils.data import CompletionData
from utils.trusted_grade import apply_trusted_metrics, derive_from_graded

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def _attempt(**kwargs):
    base = dict(item_id="hira.a", modality="visual_reading", session_id="s1", provider_id="atma_quiz",
                attempt_id="a1", response="a", accepted=["a"], correct=True, hinted=False,
                marking_tier="pack", event_at=NOW)
    base.update(kwargs)
    return base


def test_japanese_nodes_are_dual_and_ungoverned_nodes_accumulate():
    assert governance.progress_mode("mental/languages/japanese/hiragana") == "dual"
    assert governance.mastery_requires_assessment("mental/languages/japanese/listening") is True
    assert governance.progress_mode("mental/languages") == "accumulating"
    cycle = governance.detect_prerequisite_cycle(governance.prerequisite_edges("mental/languages/japanese"))
    assert cycle is None


def test_curriculum_loads_and_rejects_nothing_on_the_shipped_pack():
    pack = curriculum.load("ja")
    assert pack["curriculum_id"] == "ja"
    vowels = curriculum.objective(pack, "ja.hiragana.vowels")
    assert len(vowels["items"]) == 5


def test_partial_coverage_does_not_master_the_set():
    items = ["hira.a", "hira.i", "hira.u", "hira.e", "hira.o"]
    attempts = [_attempt(item_id="hira.a", session_id="s1", attempt_id="1")]
    reduced = mastery.reduce_attempts(attempts, item_ids=items, modalities=["visual_reading"], now=NOW)
    assert reduced["coverage"] == 0.2
    assert reduced["demonstrated_score"] == 0
    assert reduced["rank"] == "developing"


def test_early_repetition_does_not_advance_and_delayed_success_does():
    items = ["hira.a"]
    first = _attempt(event_at=NOW, session_id="s1", attempt_id="1")
    same_day = _attempt(event_at=NOW + timedelta(hours=2), session_id="s2", attempt_id="2")
    day_later = _attempt(event_at=NOW + timedelta(hours=25), session_id="s3", attempt_id="3")
    week_later = _attempt(event_at=NOW + timedelta(hours=25) + timedelta(days=7, minutes=1),
                          session_id="s4", attempt_id="4")
    early = mastery.reduce_attempts([first, same_day], item_ids=items, modalities=["visual_reading"],
                                    now=NOW + timedelta(hours=2))
    assert early["item_state"]["hira.a|visual_reading"]["stage"] == 1
    later = mastery.reduce_attempts([first, same_day, day_later, week_later], item_ids=items,
                                    modalities=["visual_reading"], now=week_later["event_at"])
    assert later["item_state"]["hira.a|visual_reading"]["stage"] == 3
    assert later["demonstrated_score"] == 100
    assert later["rank"] == "mastered"


def test_hints_do_not_advance_or_fail_and_mistakes_reset():
    items = ["hira.a"]
    learned = _attempt(event_at=NOW, session_id="s1", attempt_id="1")
    hinted = _attempt(event_at=NOW + timedelta(hours=1), session_id="s2", attempt_id="2", hinted=True,
                      response="x", correct=False)
    missed = _attempt(event_at=NOW + timedelta(hours=26), session_id="s3", attempt_id="3",
                      response="x", correct=False)
    reduced = mastery.reduce_attempts([learned, hinted], item_ids=items, modalities=["visual_reading"], now=NOW)
    assert reduced["item_state"]["hira.a|visual_reading"]["stage"] == 1
    reset = mastery.reduce_attempts([learned, missed], item_ids=items, modalities=["visual_reading"],
                                    now=missed["event_at"])
    assert reset["item_state"]["hira.a|visual_reading"]["stage"] == 1


def test_late_evidence_replays_to_the_same_projection_regardless_of_arrival():
    items = ["hira.a"]
    first = _attempt(event_at=NOW, session_id="s1", attempt_id="1")
    later = _attempt(event_at=NOW + timedelta(hours=25), session_id="s2", attempt_id="2")
    a = mastery.reduce_attempts([later, first], item_ids=items, modalities=["visual_reading"],
                                now=later["event_at"])
    b = mastery.reduce_attempts([first, later], item_ids=items, modalities=["visual_reading"],
                                now=later["event_at"])
    assert a["item_state"] == b["item_state"]
    assert a["demonstrated_score"] == b["demonstrated_score"]


def test_stale_mastery_keeps_history_and_decays_current_score():
    items = ["hira.a"]
    stamps = [
        NOW,
        NOW + timedelta(hours=25),
        NOW + timedelta(hours=25) + timedelta(days=7, minutes=1),
    ]
    attempts = [_attempt(event_at=stamp, session_id=f"s{i}", attempt_id=str(i)) for i, stamp in enumerate(stamps)]
    fresh = mastery.reduce_attempts(attempts, item_ids=items, modalities=["visual_reading"], now=stamps[-1])
    assert fresh["freshness"] == "fresh" and fresh["demonstrated_score"] == 100
    stale_now = stamps[-1] + timedelta(days=20)
    stale = mastery.reduce_attempts(attempts, item_ids=items, modalities=["visual_reading"], now=stale_now)
    assert stale["freshness"] == "stale"
    assert stale["demonstrated_score"] == 100
    assert stale["current_score"] < 100


def test_client_supplied_score_is_not_trusted():
    forged = apply_trusted_metrics("wanikani", "study_session", {"passed": True, "score": 100, "correct": 10})
    assert forged["passed"] is False and forged["untrusted_score"] is True
    graded = apply_trusted_metrics("wanikani", "study_session", {
        "passed": True, "score": 0,
        "graded_responses": [{"response": "nichi", "accepted": ["nichi"], "correct": False}],
    })
    assert graded["correct"] == 1 and graded["passed"] is True and graded["grading"] == "server"
    trusted = apply_trusted_metrics("atma_exams", "study_session", {"passed": True, "grading": "server"})
    assert trusted["passed"] is True


def test_derive_from_graded_recomputes_forged_correct_flags():
    derived = derive_from_graded([
        {"response": "nope", "accepted": ["a"], "correct": True},
        {"response": "a", "accepted": ["a"], "correct": False},
    ])
    assert derived["correct"] == 1 and derived["attempted"] == 2


def _task(db, title):
    return db.query("""INSERT INTO public.tasks (title, category, assigned_to, created_by, is_active)
                       VALUES (%s, 'mental', 1, 1, true) RETURNING id""", (title,))[0]["id"]


def test_replay_persists_projection_and_unlocks(clean_db):
    pack = curriculum.load("ja")
    vowels = curriculum.objective(pack, "ja.hiragana.vowels")
    stamps = [NOW, NOW + timedelta(hours=25), NOW + timedelta(hours=25) + timedelta(days=7, minutes=1)]
    with clean_db.cursor() as cur:
        for item in vowels["items"]:
            for i, stamp in enumerate(stamps):
                mastery.record_attempt(cur, 1, {
                    "curriculum_id": "ja", "curriculum_version": "1.0.0",
                    "objective_id": "ja.hiragana.vowels", "node_id": vowels["node"],
                    "item_id": item["id"], "modality": "visual_reading",
                    "session_id": f"{item['id']}-{i}", "provider_id": "atma_quiz",
                    "external_id": f"{item['id']}-{i}", "attempt_id": f"{item['id']}-{i}",
                    "response": item["accepted"][0], "accepted": item["accepted"], "correct": True,
                    "hinted": False, "marking_tier": "pack", "event_at": stamp,
                })
        reduced = mastery.replay_objective(cur, 1, "ja.hiragana.vowels", now=stamps[-1])
        assert reduced["rank"] == "mastered"
        proj = mastery.projection(cur, 1, "mental/languages/japanese/hiragana")
        assert float(proj["demonstrated_score"]) == 100
        unlock = mastery.objective_unlocked(cur, 1, "ja.hiragana.combinations", now=stamps[-1])
        # combinations require basic, not vowels
        assert unlock["unlocked"] is False


def test_one_study_session_cannot_credit_two_tasks(clean_db):
    a, b = _task(clean_db, "Practice hiragana"), _task(clean_db, "Study Japanese")
    evidence = [{"source": "atma_quiz", "external_id": "session:one",
                 "meta": {"signal_type": "study_session"}}]
    with clean_db.cursor() as cur:
        session_claims.claim_participation(cur, 1, a, evidence)
        with pytest.raises(session_claims.SessionAlreadyClaimed):
            session_claims.claim_participation(cur, 1, b, evidence)
        session_claims.claim_participation(cur, 1, a, evidence)  # retry is safe


def test_untrusted_plugin_score_does_not_match_passed_rule(clean_db):
    clean_db.query("""INSERT INTO public.plugin_configs
        (owner_id, plugin_id, enabled, dokim_registered, managed_by)
        VALUES (1, 'wanikani', true, true, 'atma')""")
    clean_db.query("""INSERT INTO public.plugin_records
        (owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, content_hash)
        VALUES (1, 'wanikani', 'reviews', 'r1', 'study_session', %s,
                '{"language":"ja","passed":true,"score":100}'::jsonb, 'sha256:x')""", (NOW,))
    signals = dokim_signals.fetch_signals(1, NOW - timedelta(hours=1), NOW + timedelta(hours=1),
                                          database=clean_db)
    study = [s for s in signals if s.signal_type == "study_session"]
    assert study and study[0].metrics["passed"] is False
    assert study[0].metrics["untrusted_score"] is True

"""Mastery reducer, replay, decay, prerequisites, claims and trusted grading (OMNI-176)."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest
from psycopg2.extras import RealDictCursor

from utils import curriculum, dokim_runner, dokim_signals, soul_governance as governance, mastery, mastery_quiz
from utils import exams, session_claims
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


def _mastering(item_id):
    stamps = [NOW, NOW + timedelta(hours=25), NOW + timedelta(days=9)]
    return [_attempt(item_id=item_id, event_at=stamp, session_id=f"{item_id}-{i}",
                     attempt_id=f"{item_id}-{i}") for i, stamp in enumerate(stamps)]


def test_learned_score_survives_a_later_miss_but_not_revoked_proof():
    items = ["hira.a", "hira.i"]
    proof = _mastering("hira.a") + _mastering("hira.i")
    missed = _attempt(event_at=NOW + timedelta(days=10), session_id="miss", attempt_id="miss",
                      response="x", correct=False)
    after = mastery.reduce_attempts(proof + [missed], item_ids=items, modalities=["visual_reading"],
                                    now=missed["event_at"])
    assert after["demonstrated_score"] == 50 and after["learned_score"] == 100
    revoked = mastery.reduce_attempts(_mastering("hira.a") + [missed], item_ids=items,
                                      modalities=["visual_reading"], now=missed["event_at"])
    assert revoked["demonstrated_score"] == 0 and revoked["learned_score"] == 50


def test_placement_keeps_the_higher_learned_score():
    items = ["hira.a"]
    missed = _attempt(event_at=NOW + timedelta(days=10), session_id="miss", attempt_id="miss",
                      response="x", correct=False)
    learned = mastery.reduce_attempts(_mastering("hira.a") + [missed], item_ids=items,
                                      modalities=["visual_reading"], now=missed["event_at"])
    exam = [_attempt(item_id=f"exam.{i}", marking_tier="placement", correct=i == 0,
                     attempt_id=f"p{i}", id=i) for i in range(2)]
    merged = mastery.combine_placement(learned, mastery.reduce_placement(exam, now=NOW))
    assert merged["demonstrated_score"] == 50 and merged["learned_score"] == 100


def test_a_wrong_first_response_counts_toward_coverage():
    missed = _attempt(response="x", correct=False)
    reduced = mastery.reduce_attempts([missed], item_ids=["hira.a", "hira.i"],
                                      modalities=["visual_reading"], now=NOW)
    assert reduced["coverage"] == 0.5
    assert reduced["demonstrated_score"] == 0


def test_overview_uses_only_the_curriculum_that_covers_the_subtree(clean_db):
    assert curriculum.for_subtree("mental/languages/japanese") == "ja"
    assert curriculum.for_subtree("mental/languages/japanese/hiragana") == "ja"
    assert curriculum.for_subtree("mental/languages") == "ja"
    assert curriculum.for_subtree("mental/languages/japan") is None
    with clean_db.cursor() as cur:
        shown = mastery.overview(cur, 1, "physical")
    assert shown["rollup"]["objectives"] == [] and shown["rollup"]["rank"] == "unassessed"
    assert shown["milestone"] is None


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
    forged_server = apply_trusted_metrics("wanikani", "study_session", {
        "grading": "server", "eligible_correct": 5, "eligible_items": 5, "passed": True,
        "graded_responses": [
            {"item_id": "a", "response": "x", "accepted": ["a"]},
            {"item_id": "i", "response": "x", "accepted": ["i"]},
            {"item_id": "u", "response": "x", "accepted": ["u"]},
            {"item_id": "e", "response": "x", "accepted": ["e"]},
            {"item_id": "o", "response": "x", "accepted": ["o"]},
        ],
    })
    assert forged_server["eligible_correct"] == 0
    assert forged_server["untrusted_score"] is False
    bare = apply_trusted_metrics("wanikani", "study_session", {
        "grading": "server", "eligible_correct": 5, "passed": True,
    })
    assert bare["passed"] is False and bare["untrusted_score"] is True
    assert "eligible_correct" not in bare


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


def _master_objective(cur, objective_id, now=NOW):
    pack = curriculum.load("ja")
    obj = curriculum.objective(pack, objective_id)
    stamps = [now, now + timedelta(hours=25), now + timedelta(hours=25) + timedelta(days=7, minutes=1)]
    modality = (obj.get("modalities") or ["visual_reading"])[0]
    for item in obj["items"]:
        for i, stamp in enumerate(stamps):
            mastery.record_attempt(cur, 1, {
                "curriculum_id": "ja", "curriculum_version": "1.0.0",
                "objective_id": objective_id, "node_id": obj["node"],
                "item_id": item["id"], "modality": modality,
                "session_id": f"{objective_id}-{item['id']}-{i}", "provider_id": "atma_quiz",
                "external_id": f"{objective_id}-{item['id']}-{i}",
                "attempt_id": f"{objective_id}-{item['id']}-{i}",
                "response": item["accepted"][0], "accepted": item["accepted"], "correct": True,
                "hinted": False, "marking_tier": "pack", "event_at": stamp,
            })
    return mastery.replay_objective(cur, 1, objective_id, now=stamps[-1])


def test_overview_does_not_wipe_hiragana_progress_shared_by_objectives(clean_db):
    """ja.hiragana.basic, vowels and combinations share one node; overview must keep basic."""
    with clean_db.cursor() as cur:
        reduced = _master_objective(cur, "ja.hiragana.basic")
        assert reduced["rank"] == "mastered"
        before = mastery.projection(cur, 1, "mental/languages/japanese/hiragana")
        assert before["rank"] == "mastered" and float(before["demonstrated_score"]) == 100
        shown = mastery.overview(cur, 1)
        hiragana = next(n for n in shown["nodes"] if n["node_id"] == "mental/languages/japanese/hiragana")
        after = mastery.projection(cur, 1, "mental/languages/japanese/hiragana")
        stored = mastery.objective_projection(cur, 1, "ja.hiragana.basic")
        assert stored["rank"] == "mastered" and float(stored["demonstrated_score"]) == 100
        assert after["rank"] == hiragana["projection"]["rank"] == "mastered"
        assert float(after["demonstrated_score"]) == float(hiragana["projection"]["demonstrated_score"]) == 100


@pytest.mark.parametrize("correct", [True, False])
def test_one_answer_on_a_sibling_objective_cannot_wipe_the_shared_node(clean_db, correct):
    """A later objective on the node starts at 0; that must not replace what basic proved."""
    node = "mental/languages/japanese/hiragana"
    with clean_db.cursor() as cur:
        at = _master_objective(cur, "ja.hiragana.basic")["last_assessed_at"] + timedelta(hours=1)
        item = curriculum.objective(curriculum.load("ja"), "ja.hiragana.combinations")["items"][0]
        mastery.record_attempt(cur, 1, {
            "curriculum_id": "ja", "curriculum_version": "1.0.0",
            "objective_id": "ja.hiragana.combinations", "node_id": node, "item_id": item["id"],
            "modality": "visual_reading", "session_id": "next", "provider_id": "atma_quiz",
            "external_id": "next", "attempt_id": "next",
            "response": item["accepted"][0] if correct else "no", "accepted": item["accepted"],
            "correct": correct, "hinted": False, "marking_tier": "pack", "event_at": at,
        })
        mastery.replay_objective(cur, 1, "ja.hiragana.combinations", now=at)
        for modality in ("", "visual_reading"):
            row = mastery.projection(cur, 1, node, modality)
            assert (row["rank"], float(row["demonstrated_score"]), float(row["learned_score"])) == (
                "mastered", 100, 100), modality
        next_up = mastery.objective_projection(cur, 1, "ja.hiragana.combinations")
        assert float(next_up["demonstrated_score"]) == 0  # the objective itself still reports it


@pytest.mark.parametrize("history", [["ja.hiragana.vowels"], ["ja.hiragana.vowels", "ja.hiragana.basic"]])
def test_an_old_result_reads_stale_even_for_objectives_the_overview_does_not_replay(clean_db, history):
    """Vowels is on no required list, so its stored row still says fresh long after the fact."""
    with clean_db.cursor() as cur:
        for objective_id in history:
            _master_objective(cur, objective_id, now=datetime.now(timezone.utc) - timedelta(days=200))
        mastery.overview(cur, 1)
        row = mastery.projection(cur, 1, "mental/languages/japanese/hiragana")
        assert (row["freshness"], float(row["demonstrated_score"])) == ("stale", 100)
        assert float(row["current_score"]) < 1


def test_node_prefers_an_objective_that_meets_the_unlock_gate():
    def row(objective_id, demonstrated, coverage):
        return {"objective_id": objective_id, "rank": "developing", "freshness": "fresh", "coverage": coverage,
                "demonstrated_score": demonstrated, "learned_score": demonstrated, "current_score": demonstrated}

    rows = [row("ja.hiragana.basic", 80, 1.0), row("ja.hiragana.combinations", 86.67, 0.87)]
    reduced, chosen = mastery._choose_assessed(rows, "mental/languages/japanese/hiragana")
    assert (chosen, reduced["coverage"]) == ("ja.hiragana.basic", 1.0)


def test_node_keeps_the_highest_learned_score_of_its_objectives():
    def row(objective_id, demonstrated, learned):
        return {"objective_id": objective_id, "rank": "developing", "freshness": "fresh", "coverage": 1,
                "demonstrated_score": demonstrated, "learned_score": learned, "current_score": demonstrated}

    rows = [row("ja.hiragana.basic", 40, 100), row("ja.hiragana.combinations", 60, 60)]
    reduced, chosen = mastery._choose_assessed(rows, "mental/languages/japanese/hiragana")
    assert chosen == "ja.hiragana.combinations"
    assert (reduced["demonstrated_score"], reduced["learned_score"]) == (60, 100)


def _assessment_count(cur):
    cur.execute("SELECT count(*) AS n FROM public.mastery_assessments")
    return cur.fetchone()["n"]


@pytest.mark.parametrize("history", [None, "ja.hiragana.basic"])
def test_repeated_overview_reads_add_no_assessment_history(clean_db, history):
    with clean_db.cursor() as cur:
        if history:
            _master_objective(cur, history)
        first = mastery.overview(cur, 1)
        written = _assessment_count(cur)
        for _ in range(4):
            again = mastery.overview(cur, 1)
        assert _assessment_count(cur) == written
    assert [n["projection"]["assessment_id"] for n in again["nodes"]] == [
        n["projection"]["assessment_id"] for n in first["nodes"]]


def test_a_changed_result_appends_one_superseding_assessment(clean_db):
    node = "mental/languages/japanese/hiragana"
    with clean_db.cursor() as cur:
        mastery.overview(cur, 1)
        before = mastery.projection(cur, 1, node)["assessment_id"]
        _master_objective(cur, "ja.hiragana.basic")
        after = mastery.projection(cur, 1, node)["assessment_id"]
        cur.execute("SELECT supersedes FROM public.mastery_assessments WHERE id = %s", (after,))
        assert after != before and cur.fetchone()["supersedes"] == before


def test_assessment_history_follows_write_order_not_transaction_start(clean_db, atma_db):
    node = "mental/languages/japanese/hiragana"
    objective = "ja.hiragana.basic"
    early = psycopg2.connect(atma_db, cursor_factory=RealDictCursor)
    try:
        with early, early.cursor() as cur:
            cur.execute("SELECT 1")  # Start this transaction first, but let it write second.
            with clean_db.cursor() as other:
                mastery.replay_objective(other, 1, objective, now=NOW)
                first = mastery.projection(other, 1, node)["assessment_id"]
            result = _master_objective(cur, objective)
            second = mastery.projection(cur, 1, node)["assessment_id"]
            assert second > first
    finally:
        early.close()

    with clean_db.cursor() as cur:
        mastery.replay_objective(cur, 1, objective, now=result["last_assessed_at"])
        assert mastery.projection(cur, 1, node)["assessment_id"] == second
        cur.execute("SELECT id, supersedes FROM public.mastery_assessments "
                    "WHERE owner_id = 1 AND node_id = %s AND modality = '' ORDER BY id", (node,))
        assert [(r["id"], r["supersedes"]) for r in cur.fetchall()] == [(first, None), (second, first)]


def test_clock_decay_alone_adds_no_assessment_history(clean_db, monkeypatch):
    with clean_db.cursor() as cur:
        stale_at = _master_objective(cur, "ja.hiragana.basic")["last_assessed_at"] + timedelta(days=20)
        monkeypatch.setattr(mastery, "utcnow", lambda: stale_at)
        first = mastery.overview(cur, 1)
        written = _assessment_count(cur)
        monkeypatch.setattr(mastery, "utcnow", lambda: stale_at + timedelta(days=1))
        later = mastery.overview(cur, 1)
        assert _assessment_count(cur) == written

    def score(body):
        return next(n["projection"]["current_score"] for n in body["nodes"]
                    if n["node_id"] == "mental/languages/japanese/hiragana")

    assert score(later) < score(first)


def test_forged_grading_server_cannot_complete_a_quiz_task(clean_db):
    clean_db.query("""INSERT INTO public.plugin_configs
        (owner_id, plugin_id, enabled, dokim_registered, managed_by)
        VALUES (1, 'wanikani', true, true, 'atma')""")
    tid = clean_db.query("""INSERT INTO public.tasks
        (title, category, assigned_to, created_by, is_active, verification)
        VALUES ('Pass vowels', 'mental', 1, 1, true, %s::jsonb) RETURNING id""",
        ('{"accept":["verifier"],"automated":{"match":"all","auto_complete":true,"clauses":[{'
         '"provider":"wanikani","signal":"study_session","predicates":['
         '{"field":"eligible_correct","op":">=","value":5}]}]}}',))[0]["id"]
    wrong = [{"item_id": item, "response": "x", "accepted": [item]} for item in "aiueo"]
    clean_db.query("""INSERT INTO public.plugin_records
        (owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, content_hash)
        VALUES (1, 'wanikani', 'reviews', 'forged', 'study_session', %s, %s::jsonb, 'sha256:forge')""",
        (NOW, json.dumps({
            "grading": "server", "eligible_correct": 5, "eligible_items": 5,
            "graded_responses": wrong,
        })))
    from utils import dokim_runner
    result = dokim_runner.run_dokim_checks(clean_db, owner_id=1, provider_id="wanikani", task_id=tid,
                                           now=NOW + timedelta(minutes=1), force_due=True)
    assert result["proactive_completed"] == 0
    assert clean_db.query("SELECT id FROM public.task_completions WHERE task_id=%s", (tid,)) == []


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


def _quiz_start(clean_db):
    """Replays the reading prerequisites, grammar and vocabulary."""
    return lambda cur: mastery_quiz.start(cur, 1, "ja.reading.beginner-1")


def _level_exam_close(clean_db):
    """Closing the top level replays grammar, kanji, listening, reading and vocabulary."""
    from utils.db import db
    with db.cursor() as cur:
        session = exams.start(cur, 1, "japanese", "level", level=exams.packs()["japanese"].levels[-1].id)
        cur.execute("""UPDATE public.exam_answers SET response = 'x', correct = TRUE, answered_at = now()
                        WHERE session_id = %s""", (session["id"],))
    return lambda cur: exams.stop(cur, 1, session["id"])


@pytest.mark.parametrize("writer", [_quiz_start, _level_exam_close])
def test_overview_cannot_deadlock_with_another_replay(clean_db, atma_db, monkeypatch, writer):
    """Each side replays several shared objectives in one transaction.

    The writer is held after its first replay until the overview is waiting on it.
    """
    write = writer(clean_db)
    first, second, watch = (psycopg2.connect(atma_db, cursor_factory=RealDictCursor) for _ in range(3))
    watch.autocommit = True
    replay, holding, waiting = mastery.replay_objective, threading.Event(), threading.Event()

    def replay_then_hold(cur, *args, **kwargs):
        out = replay(cur, *args, **kwargs)
        if cur.connection is first and not holding.is_set():
            holding.set()
            assert waiting.wait(10)
        return out

    def in_one_transaction(connection, call):
        with connection, connection.cursor() as cur:
            return call(cur)

    monkeypatch.setattr(mastery, "replay_objective", replay_then_hold)
    try:
        with ThreadPoolExecutor(2) as pool:
            writing = pool.submit(in_one_transaction, first, write)
            try:
                assert holding.wait(10)
                shown = pool.submit(in_one_transaction, second, lambda cur: mastery.overview(cur, 1))
                deadline = time.monotonic() + 10
                with watch.cursor() as cur:
                    while True:
                        cur.execute("SELECT cardinality(pg_blocking_pids(%s)) AS n", (second.get_backend_pid(),))
                        if cur.fetchone()["n"]:
                            break
                        assert not shown.done() and time.monotonic() < deadline
                        time.sleep(0.01)
            finally:
                waiting.set()
            writing.result(timeout=10)
            assert shown.result(timeout=10)["nodes"]
        with watch.cursor() as cur:  # An exam close logs and drops its errors, so check what it wrote.
            cur.execute("SELECT count(*) AS n FROM public.mastery_objective_projections WHERE objective_id = %s",
                        ("ja.vocabulary.beginner-1",))
            assert cur.fetchone()["n"] == 1
    finally:
        for connection in (first, second, watch):
            connection.close()


def test_hindi_curriculum_overview_and_quiz(clean_db):
    with clean_db.cursor() as cur:
        ov = mastery.overview(cur, 1, "mental/languages/hindi")
        assert ov["subtree"] == "mental/languages/hindi"
        node_ids = {n["node_id"] for n in ov["nodes"]}
        assert "mental/languages/hindi/devanagari-script" in node_ids
        quiz = mastery_quiz.start(cur, 1, "hi.devanagari.vowels")
        assert quiz["objective_id"] == "hi.devanagari.vowels"
        assert quiz["node_id"] == "mental/languages/hindi/devanagari-script"
        assert len(quiz["questions"]) == 5


@pytest.mark.parametrize("held, later, read", [
    ("_write_objective_projection", "ja.hiragana.basic",
     lambda cur: mastery.objective_projection(cur, 1, "ja.hiragana.basic")),
    ("_write_projection", "ja.hiragana.vowels",
     lambda cur: mastery.projection(cur, 1, "mental/languages/japanese/hiragana")),
], ids=["same objective", "sibling on the same node"])
def test_a_slower_replay_cannot_overwrite_a_newer_one(clean_db, atma_db, monkeypatch, held, later, read):
    """The first replay has read no attempts and not yet written when newer ones are recorded."""
    first, second, watch = (psycopg2.connect(atma_db, cursor_factory=RealDictCursor) for _ in range(3))
    watch.autocommit = True
    write, holding, release = getattr(mastery, held), threading.Event(), threading.Event()

    def hold_then_write(cur, *args):
        if cur.connection is first and not holding.is_set():
            holding.set()
            assert release.wait(10)
        return write(cur, *args)

    def in_one_transaction(connection, call):
        with connection, connection.cursor() as cur:
            return call(cur)

    monkeypatch.setattr(mastery, held, hold_then_write)
    try:
        with ThreadPoolExecutor(2) as pool:
            slower = pool.submit(in_one_transaction, first,
                                 lambda cur: mastery.replay_objective(cur, 1, "ja.hiragana.basic"))
            try:
                assert holding.wait(10)
                newer = pool.submit(in_one_transaction, second, lambda cur: _master_objective(cur, later))
                deadline = time.monotonic() + 10
                with watch.cursor() as cur:
                    while not newer.done():  # Finished, or waiting for the slower replay to commit.
                        cur.execute("SELECT cardinality(pg_blocking_pids(%s)) AS n", (second.get_backend_pid(),))
                        if cur.fetchone()["n"]:
                            break
                        assert time.monotonic() < deadline
                        time.sleep(0.01)
            finally:
                release.set()
            slower.result(timeout=10)
            newer.result(timeout=10)
        with clean_db.cursor() as cur:
            stored = read(cur)
        assert stored["rank"] == "mastered" and float(stored["demonstrated_score"]) == 100
    finally:
        for connection in (first, second, watch):
            connection.close()


def test_hindi_curriculum_overview_and_quiz(clean_db):
    with clean_db.cursor() as cur:
        ov = mastery.overview(cur, 1, "mental/languages/hindi")
        assert ov["subtree"] == "mental/languages/hindi"
        node_ids = {n["node_id"] for n in ov["nodes"]}
        assert "mental/languages/hindi/devanagari-script" in node_ids
        quiz = mastery_quiz.start(cur, 1, "hi.devanagari.vowels")
        assert quiz["objective_id"] == "hi.devanagari.vowels"
        assert quiz["node_id"] == "mental/languages/hindi/devanagari-script"
        assert len(quiz["questions"]) == 5

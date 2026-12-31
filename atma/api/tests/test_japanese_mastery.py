"""Japanese evidence, local quizzes, placement and agent-asked fallback."""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest
import yaml
from psycopg2.extras import RealDictCursor

from utils import agent_quiz, curriculum, exams, japanese_evidence, mastery, mastery_quiz, placement
from utils.dharma import complete_task_record
from utils.data import CompletionData
from utils.trusted_grade import grade_response

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def test_spotify_immersion_is_participation_not_mastery(clean_db):
    with clean_db.cursor() as cur:
        out = japanese_evidence.ingest_spotify(cur, 1, {
            "external_id": "play-1", "tag": "lang:ja", "name": "Japanese podcast", "listened_ms": 120000,
        }, observed_at=NOW)
        assert out["accepted"] is True and out["mastery"] is False
        proj = mastery.projection(cur, 1, "mental/languages/japanese/listening")
        assert proj is not None
        assert float(proj["demonstrated_score"]) == 0
        assert int(proj["accumulating_practice"]) == 1
        again = japanese_evidence.ingest_spotify(cur, 1, {
            "external_id": "play-1", "tag": "lang:ja", "name": "Japanese podcast", "listened_ms": 120000,
        }, observed_at=NOW)
        assert again["duplicate"] is True
        skipped = japanese_evidence.ingest_spotify(cur, 1, {
            "external_id": "play-2", "tag": "music", "name": "Jazz", "listened_ms": 1000,
        }, observed_at=NOW)
        assert skipped["accepted"] is False


def test_two_simultaneous_writes_of_one_session_converge(clean_db, atma_db):
    """Two devices submit one session at once: the second sees a duplicate, not a unique violation."""
    payload = {"session_id": "s-1", "pack_id": "ja", "item_count": 1, "correct_count": 1}
    first, second, watch = (psycopg2.connect(atma_db, cursor_factory=RealDictCursor) for _ in range(3))
    watch.autocommit = True

    def write(connection, session_id):
        with connection.cursor() as cur:
            return japanese_evidence.ingest_bhasa(cur, 1, {**payload, "session_id": session_id}, observed_at=NOW)

    try:
        # Store the provider's config row first, so the second write is not held up by it.
        write(first, "s-0")
        first.commit()
        assert write(first, "s-1")["duplicate"] is False  # not committed yet
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(write, second, "s-1")
            try:
                deadline = time.monotonic() + 10
                with watch.cursor() as cur:
                    while True:
                        cur.execute("select cardinality(pg_blocking_pids(%s)) as n", (second.get_backend_pid(),))
                        if cur.fetchone()["n"]:
                            break
                        assert not pending.done() and time.monotonic() < deadline
                        time.sleep(0.01)
            finally:
                first.commit()
            assert pending.result(timeout=10)["duplicate"] is True
    finally:
        for connection in (first, second, watch):
            connection.close()


def test_overview_keeps_listening_practice_count(clean_db):
    """Three immersion events must still count after overview refreshes the node."""
    with clean_db.cursor() as cur:
        for i in range(3):
            out = japanese_evidence.ingest_spotify(cur, 1, {
                "external_id": f"play-{i}", "tag": "lang:ja", "name": "Japanese podcast",
                "listened_ms": 120000,
            }, observed_at=NOW + timedelta(minutes=i))
            assert out["accepted"] is True and out["mastery"] is False
        before = mastery.projection(cur, 1, "mental/languages/japanese/listening")
        assert int(before["accumulating_practice"]) == 3
        assert float(before["demonstrated_score"]) == 0
        shown = mastery.overview(cur, 1)
        after = mastery.projection(cur, 1, "mental/languages/japanese/listening")
        viewed = next(n for n in shown["nodes"] if n["node_id"] == "mental/languages/japanese/listening")
        assert int(after["accumulating_practice"]) == 3
        assert int(viewed["projection"]["accumulating_practice"]) == 3
        assert float(after["demonstrated_score"]) == 0


def test_spotify_conflict_on_changed_payload(clean_db):
    with clean_db.cursor() as cur:
        japanese_evidence.ingest_spotify(cur, 1, {
            "external_id": "play-1", "tag": "lang:ja", "listened_ms": 1000,
        }, observed_at=NOW)
        with pytest.raises(japanese_evidence.EvidenceConflict):
            japanese_evidence.ingest_spotify(cur, 1, {
                "external_id": "play-1", "tag": "lang:ja", "listened_ms": 9999,
            }, observed_at=NOW)


def test_wanikani_without_answer_keys_is_participation_only(clean_db):
    with clean_db.cursor() as cur:
        out = japanese_evidence.ingest_study_app(cur, 1, "wanikani", {
            "external_id": "wk-1", "reviews": 20, "score": 100, "passed": True,
        }, observed_at=NOW)
        assert out["mastery"] is False
        proj = mastery.projection(cur, 1, "mental/languages/japanese/kanji")
        assert proj is None or float(proj["demonstrated_score"]) == 0


def test_bunpro_graded_responses_can_update_attempts(clean_db):
    with clean_db.cursor() as cur:
        out = japanese_evidence.ingest_study_app(cur, 1, "bunpro", {
            "external_id": "bp-1",
            "responses": [{"item_id": "gram.wa", "response": "は", "accepted": ["は", "wa"]}],
        }, observed_at=NOW)
        assert out["mastery"] is True
        again = japanese_evidence.ingest_study_app(cur, 1, "bunpro", {
            "external_id": "bp-1",
            "responses": [{"item_id": "gram.wa", "response": "は", "accepted": ["は", "wa"]}],
        }, observed_at=NOW)
        assert again["duplicate"] is True
        cur.execute("SELECT DISTINCT curriculum_version FROM public.mastery_attempts WHERE provider_id = 'bunpro'")
        assert cur.fetchone()["curriculum_version"] == curriculum.load("ja")["version"]


def test_local_quiz_grades_on_the_server_and_hides_the_key(clean_db):
    with clean_db.cursor() as cur:
        session = mastery_quiz.start(cur, 1, "ja.hiragana.vowels")
        assert session["status"] == "open"
        assert all("answer" not in q for q in session["questions"])
        first = session["questions"][0]
        answered = mastery_quiz.answer(cur, 1, session["id"], first["position"], "a")
        q = next(x for x in answered["questions"] if x["position"] == first["position"])
        # あ is first; "a" is correct. A forged later answer cannot change the first grade.
        assert q["answered"] is True
        again = mastery_quiz.answer(cur, 1, session["id"], first["position"], "zzz")
        q2 = next(x for x in again["questions"] if x["position"] == first["position"])
        assert q2["response"] == q["response"]


def test_placement_opt_out_and_allocate_from_exam(clean_db):
    with clean_db.cursor() as cur:
        status = placement.opt_out(cur, 1, "mental/languages/japanese")
        assert status["opted_out"] is True
        placement.clear_opt_out(cur, 1, "mental/languages/japanese")
        session = exams.start(cur, 1, "japanese", "placement", audio=False)
    # Answer every asked question correctly until the session ends or we have mapped skills.
    while True:
        with clean_db.cursor() as cur:
            view = exams.get(cur, 1, session["id"])
            if view["status"] != "open":
                break
            open_q = next(q for q in view["questions"] if not q["answered"])
            key = clean_db.query(
                "SELECT accepted FROM public.exam_answers WHERE session_id=%s AND position=%s",
                (session["id"], open_q["position"]))[0]["accepted"]
            exams.answer(cur, 1, session["id"], open_q["position"], key[0])
    with clean_db.cursor() as cur:
        allocated = placement.allocate_from_session(cur, 1, session["id"])
        assert allocated["practice_completions"] == 0
        assert allocated["allocated"]
        nodes = {row["node_id"] for row in allocated["allocated"]}
        assert "mental/languages/japanese/hiragana" in nodes or "mental/languages/japanese/katakana" in nodes
        completions = clean_db.query("SELECT count(*) AS n FROM public.task_completions")[0]["n"]
        assert completions == 0
        shown = mastery.overview(cur, 1)
        for node_id in ("mental/languages/japanese/hiragana", "mental/languages/japanese/katakana"):
            stored = mastery.projection(cur, 1, node_id)
            viewed = next(n for n in shown["nodes"] if n["node_id"] == node_id)
            assert stored is not None and stored["rank"] == "mastered"
            assert float(stored["demonstrated_score"]) == 100
            assert viewed["projection"]["rank"] == stored["rank"]
            assert float(viewed["projection"]["demonstrated_score"]) == float(stored["demonstrated_score"])
        visual = mastery.projection(cur, 1, "mental/languages/japanese/hiragana", "visual_reading")
        assert visual is not None
        assert visual["rank"] == "mastered"
        assert float(visual["demonstrated_score"]) == 100
        katakana = mastery.objective_unlocked(cur, 1, "ja.katakana.basic")
        assert katakana["unlocked"] is True


def test_agent_quiz_refused_when_a_fixed_pack_covers_the_node(clean_db):
    with clean_db.cursor() as cur:
        with pytest.raises(agent_quiz.Forbidden):
            agent_quiz.start(cur, 1, "mental/languages/japanese/hiragana",
                             [{"prompt": "あ", "accepted": ["a"]}], recorder="guide", authorized=True)


def test_agent_quiz_requires_authorization_and_uses_weaker_tier(clean_db):
    node = "mental/languages/korean"
    with clean_db.cursor() as cur:
        with pytest.raises(agent_quiz.Forbidden):
            agent_quiz.start(cur, 1, node, [{"prompt": "안녕", "accepted": ["hello"]}],
                             recorder="guide", authorized=False)
        session = agent_quiz.start(cur, 1, node, [{"prompt": "안녕", "accepted": ["hello"]}],
                                   recorder="guide", authorized=True)
        assert session["marking_tier"] == "agent_asked"
        done = agent_quiz.answer_all(cur, 1, session["id"], [{"position": 1, "response": "hello"}])
        assert done["result"]["marking_tier"] == "agent_asked"
        promo = agent_quiz.submit_for_review(cur, 1, session["id"], "owner")
        promoted = agent_quiz.promote(cur, 1, promo["id"], reviewer="owner", approve=True)
        assert promoted["status"] == "promoted" and promoted["pack_id"]
        with pytest.raises(agent_quiz.Forbidden):
            agent_quiz.start(cur, 1, node, [{"prompt": "안녕", "accepted": ["hello"]}],
                             recorder="guide", authorized=True)


def test_exam_close_still_records_trusted_study_session(clean_db):
    with clean_db.cursor() as cur:
        session = exams.start(cur, 1, "japanese", "check", level="kana", skill="hiragana")
        rows = exams._rows(cur, session["id"])
        for row in rows:
            exams.answer(cur, 1, session["id"], row["position"], row["accepted"][0])
    rec = clean_db.query("SELECT normalized FROM public.plugin_records WHERE plugin_id='atma_exams'")[0]
    assert rec["normalized"]["grading"] == "server"
    assert rec["normalized"]["passed"] is True


def test_two_quiz_starts_at_once_share_the_open_session(clean_db, atma_db):
    """The second start arrives before the first commits: it joins that session, not a unique violation."""
    first, second, watch = (psycopg2.connect(atma_db, cursor_factory=RealDictCursor) for _ in range(3))
    watch.autocommit = True

    def start(connection):
        with connection, connection.cursor() as cur:
            return mastery_quiz.start(cur, 1, "ja.hiragana.vowels")

    try:
        with first.cursor() as cur:
            opened = mastery_quiz.start(cur, 1, "ja.hiragana.vowels")
        with ThreadPoolExecutor(1) as pool:
            joining = pool.submit(start, second)
            try:
                deadline = time.monotonic() + 10
                with watch.cursor() as cur:
                    while True:
                        cur.execute("SELECT cardinality(pg_blocking_pids(%s)) AS n", (second.get_backend_pid(),))
                        if cur.fetchone()["n"]:
                            break
                        assert not joining.done() and time.monotonic() < deadline
                        time.sleep(0.01)
            finally:
                first.commit()
            assert joining.result(timeout=10)["id"] == opened["id"]
    finally:
        for connection in (first, second, watch):
            connection.close()


def test_every_accepted_answer_in_a_shipped_curriculum_is_text():
    """YAML reads an unquoted yes or no as true or false, and the typed word is then marked wrong."""
    for path in sorted(curriculum.CURRICULA_DIR.glob("*.yaml")):
        pack = yaml.load(path.read_text(encoding="utf-8"), Loader=curriculum.SAFE_LOADER)
        for objective in pack["objectives"]:
            for item in objective.get("items") or []:
                assert all(isinstance(a, str) for a in item.get("accepted") or []), (path.name, item["id"])


@pytest.mark.parametrize("objective_id, item_id, typed", [
    ("ja.grammar.basic-1", "gram.no", "no"),
    ("ja.listening.beginner-1", "listen.hai", "Yes"),
    ("ja.listening.beginner-1", "listen.iie", "no"),
])
def test_a_typed_yes_or_no_is_marked_right(objective_id, item_id, typed):
    items = curriculum.objective(curriculum.load("ja"), objective_id)["items"]
    accepted = next(item["accepted"] for item in items if item["id"] == item_id)
    assert grade_response(accepted, typed)
    assert not grade_response(accepted, "true") and not grade_response(accepted, "false")

"""Exams a learning guide offers or writes (OMNI-350): the owner decides, the bridge grades, and an
unreviewed exam never counts as real proof."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator

from utils import connections, exams, guide_exams
from utils.data import TaskCreate
from utils.dharma import complete_task_record
from utils.governance import create

MCP = Path(__file__).resolve().parents[2] / "mcp"


@pytest.fixture(autouse=True)
def shipped_files(monkeypatch):
    for name in ("ATMA_EXAMS_DIR", "ATMA_DOKIM_GROUPS", "ATMA_SOUL_TREE_PACK", "ATMA_SOUL_TREE_PATH"):
        monkeypatch.delenv(name, raising=False)


def _exam(**changes):
    rows = [{"q": f"word {n}", "a": [f"right {n}", f"wrong {n}a", f"wrong {n}b", f"wrong {n}c"]} for n in range(20)]
    return {"id": "amharic", "name": "Amharic", "language": "am", "node": "mental/languages",
            "skills": [{"id": "words", "name": "Words", "node": "mental/languages"}],
            "levels": [{"id": "one", "name": "One", "description": "First", "draw": {"words": 10}},
                       {"id": "two", "name": "Two", "description": "Next", "draw": {"words": 10}}],
            "bank": {level: {"words": [{"instruction": "Choose.", "choices": copy.deepcopy(rows)}]}
                     for level in ("one", "two")}} | changes


def _act(db, call, *args, **kwargs):
    with db.cursor() as cur:
        return call(cur, 1, *args, **kwargs)


def _offer(db, exam="guide-amharic", kind="check", level="one", skill="words", **kwargs):
    return _act(db, guide_exams.offer, "Study guide", exam, kind, level=level, skill=skill, **kwargs)


def _sit(db, offer, right=True):
    session = _act(db, guide_exams.reply, offer["id"], True)["session"]
    for row in db.query("SELECT position, accepted FROM public.exam_answers WHERE session_id=%s", (session["id"],)):
        session = _act(db, exams.answer, session["id"], row["position"], row["accepted"][0] if right else None)
    exams.settle(1)
    return session


def _retake(db, right=True, level="one"):
    session = _act(db, exams.start, "guide-amharic", "check", level=level, skill="words")
    for row in db.query("SELECT position, accepted FROM public.exam_answers WHERE session_id=%s", (session["id"],)):
        _act(db, exams.answer, session["id"], row["position"], row["accepted"][0] if right else None)
    exams.settle(1)


def _credit(db, task_id):
    return [r["credit_state"] for r in db.query(
        "SELECT credit_state FROM public.task_completions WHERE task_id=%s ORDER BY id", (task_id,))]


def _task(title="Practise Amharic", **kwargs):
    return create(TaskCreate(title=title, kind="task", **kwargs), 1, 1)["id"]


def _file(db, task_id, node):
    """File a task under a Soul Tree node, creating the tags on the way down."""
    category, *names = node.split("/")
    parent = None
    for name in names or ["Friends"]:
        parent = db.query("INSERT INTO tags(name, category, parent_tag_id) VALUES (%s,%s,%s) RETURNING id",
                          (name, category, parent))[0]["id"]
    db.query("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
    db.query("INSERT INTO task_tags(task_id, tag_id) VALUES (%s,%s)", (task_id, parent))
    db.query("UPDATE tasks SET category=%s WHERE id=%s", (category, task_id))


# ---------------------------------------------------------------- writing

def test_a_written_exam_is_checked_and_revised(clean_db):
    made = _act(clean_db, guide_exams.write, "Study guide", _exam())
    assert made["exam"] == "guide-amharic" and made["revision"] == 1
    assert _act(clean_db, guide_exams.write, "Study guide", _exam())["revision"] == 1     # the same exam again
    assert _act(clean_db, guide_exams.write, "Study guide", _exam(name="Amharic basics"))["revision"] == 2
    listed = {e["id"]: e for e in _act(clean_db, exams.overview)}
    assert listed["guide-amharic"]["author"] == "Study guide" and listed["guide-amharic"]["name"] == "Amharic basics"
    assert listed["japanese"]["author"] == ""


@pytest.mark.parametrize("changes,problem", [
    ({"node": "mental/languages/klingon"}, "no node mental/languages/klingon"),
    ({"node": "mental/languages/japanese"}, "offer 'japanese' instead"),
    ({"bank": {}}, "0 separate questions"),
    ({"skills": None}, "format"),
    ({"name": {"en": "Amharic"}}, "name must be text"),
    ({"levels": [{"id": "one", "name": {"en": "One"}, "description": "x", "draw": {"words": 10}}]}, "name must be text"),
    ({"note": "a\x00b"}, "null characters"),
    ({"note": "\ud800"}, "broken Unicode"),
    ({"skills": [{"id": "words", "name": "Words", "node": "mental/languages/japanese"}]}, "offer 'japanese' instead"),
    ({"levels": []}, "at least one level"),
    ({"id": "../etc"}, "id names the subject"),
    ({"levels": [{"id": "one", "name": "One", "description": "x", "draw": {"words": 1}}]}, "asks 1 questions"),
    ({"levels": [{"id": "one", "name": "One", "description": "x", "draw": {"words": 0}}]}, "1 or more"),
    ({"levels": [{"id": "one", "name": "One", "description": "x", "draw": {}}]}, "asks 0 questions"),
    # the subject under another name, node or language code
    ({"name": "Japanese for beginners"}, "offer 'japanese' instead"),
    ({"id": "japanese-words"}, "offer 'japanese' instead"),
    ({"language": "ja-JP"}, "offer 'japanese' instead"),
    ({"node": "mental/languages/japanese/kanji", "language": "en"}, "offer 'japanese' instead"),
    ({"node": "mental/music/music-theory/harmony-and-chord-progressions"}, "offer 'music-theory' instead"),
])
def test_a_bad_exam_says_what_to_fix(clean_db, changes, problem):
    with pytest.raises(ValueError, match=problem):
        _act(clean_db, guide_exams.write, "Study guide", _exam(**changes))


@pytest.mark.parametrize("answers,problem", [
    (["", "b", "c", "d"], "each text"), (["x" * 201, "b", "c", "d"], "1 to 200 characters"),
    ([{"en": "a"}, "b", "c", "d"], "each text"), (["a", "b"], "takes 4 answers"), (["a", "a ", "b", "c"], "different wrong")])
def test_an_answer_nobody_could_give_is_refused(clean_db, answers, problem):
    exam = _exam()
    exam["bank"]["one"]["words"][0]["choices"][3]["a"] = answers
    with pytest.raises(ValueError, match=problem):
        _act(clean_db, guide_exams.write, "Study guide", exam)


def test_stray_spaces_and_numbers_still_make_an_answerable_exam(clean_db):
    exam = _exam()
    for n, row in enumerate(exam["bank"]["one"]["words"][0]["choices"]):
        row["a"] = [n, f" wrong {n} ", "b", "c"]
    _act(clean_db, guide_exams.write, "Study guide", exam)
    assert _sit(clean_db, _offer(clean_db))["result"]["correct"] == 10


def test_a_neighbouring_subject_is_not_a_duplicate(clean_db):
    history = _exam(id="japanese-history", name="Japanese history", language="en", node="mental/mathematics",
                    skills=[{"id": "words", "name": "Eras", "node": "mental/mathematics"}])
    assert _act(clean_db, guide_exams.write, "Study guide", history)["revision"] == 1


def test_an_unreadable_exam_hides_no_other(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task()
    _file(clean_db, task, "mental/languages")
    complete_task_record(task, None)
    _sit(clean_db, _offer(clean_db, task_id=task))
    clean_db.query("""INSERT INTO exam_packs (owner_id, exam, revision, author, document)
                      VALUES (1, 'guide-broken', 1, 'Study guide', '{"version": 1}'), (1, 'guide-odd', 1, 'Study guide', '[]')""")
    listed = {e["id"] for e in _act(clean_db, exams.overview)}
    assert {"japanese", "guide-amharic"} <= listed and not {"guide-broken", "guide-odd"} & listed
    with pytest.raises(exams.Unknown, match="can't be read"):
        _offer(clean_db, "guide-broken")
    clean_db.query("UPDATE exam_packs SET document='[]' WHERE exam='guide-amharic'")
    assert _act(clean_db, guide_exams.offers) == [] and guide_exams.settle(1) == 0


def test_a_guide_cannot_lower_the_pass_mark(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam(**{"pass": {"overall": 1, "skill": 0}}))
    pack = _act(clean_db, guide_exams.load, "guide-amharic")
    assert (pack.pass_overall, pack.pass_skill) == (80, 60)


def test_an_open_exam_keeps_the_revision_it_started_with(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    session = _act(clean_db, exams.start, "guide-amharic", "level", level="one")
    _act(clean_db, guide_exams.write, "Study guide", _exam(levels=[
        {"id": "new", "name": "New", "description": "x", "draw": {"words": 10}}], bank={"new": _exam()["bank"]["one"]}))
    for row in clean_db.query("SELECT position, accepted FROM exam_answers WHERE session_id=%s", (session["id"],)):
        session = _act(clean_db, exams.answer, session["id"], row["position"], row["accepted"][0])
    assert session["result"]["levels"][0]["passed"]


# ---------------------------------------------------------------- offers

def test_no_is_remembered_and_a_new_offer_replaces_the_waiting_one(clean_db):
    first = _offer(clean_db, "japanese", "placement", level=None, skill=None)
    second = _offer(clean_db, "japanese", level="kana", skill="katakana")
    assert [o["status"] for o in _act(clean_db, guide_exams.offers)] == ["open", "replaced"]
    with pytest.raises(ValueError, match="no longer open"):
        _act(clean_db, guide_exams.reply, first["id"], True)
    assert _act(clean_db, guide_exams.reply, second["id"], False) == {"session": None}
    with pytest.raises(ValueError, match="said no"):
        _offer(clean_db, "japanese", level="kana", skill="hiragana")      # the whole subject, not one check
    assert clean_db.query("SELECT count(*) AS n FROM exam_sessions")[0]["n"] == 0


def test_the_next_level_waits_for_the_one_before(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    with pytest.raises(ValueError, match="Pass One first"):
        _offer(clean_db, kind="level", level="two", skill=None)
    _sit(clean_db, _offer(clean_db, kind="level", skill=None))
    assert _offer(clean_db, kind="level", level="two", skill=None)["status"] == "open"


def test_an_old_offer_expires(clean_db):
    _offer(clean_db, "japanese", "placement", level=None, skill=None)
    clean_db.query("UPDATE exam_offers SET created_at = now() - interval '25 hours'")
    offer = _act(clean_db, guide_exams.offers)[0]
    assert offer["status"] == "expired"
    for accept in (True, False):
        with pytest.raises(ValueError, match="no longer open"):
            _act(clean_db, guide_exams.reply, offer["id"], accept)
    assert clean_db.query("SELECT 1 FROM exam_sessions") == []


def test_yes_starts_the_exam_that_was_offered_even_if_it_was_rewritten(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    offer = _offer(clean_db)
    _act(clean_db, guide_exams.write, "Study guide", _exam(name="Something else"))
    assert _act(clean_db, guide_exams.offers)[0]["exam_name"] == "Amharic"
    session = _act(clean_db, guide_exams.reply, offer["id"], True)["session"]
    assert clean_db.query("SELECT revision FROM exam_sessions WHERE id=%s", (session["id"],))[0]["revision"] == 1


# ---------------------------------------------------------------- credit

@pytest.mark.parametrize("right,credit", [(True, "self_verified"), (False, "unverified")])
def test_passing_a_written_exam_self_verifies_only_the_task_it_was_for(clean_db, right, credit):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task, other = _task(), _task("Practise Swahili")
    for tid in (task, other):
        _file(clean_db, tid, "mental/languages")
        complete_task_record(tid, None)
    _sit(clean_db, _offer(clean_db, task_id=task), right)
    assert _credit(clean_db, task) == [credit] and _credit(clean_db, other) == ["unverified"]
    assert clean_db.query("SELECT 1 FROM plugin_records") == []     # never study evidence for Dokim
    exams.settle(1)
    assert len(clean_db.query("SELECT 1 FROM dokim_assessments")) == int(right)


def test_an_exam_taken_first_settles_the_check_in_that_follows(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task()
    _file(clean_db, task, "mental/languages")
    _sit(clean_db, _offer(clean_db, task_id=task))
    complete_task_record(task, None)
    exams.settle(1, task_id=task)
    assert _credit(clean_db, task) == ["self_verified"]


def test_a_retake_from_the_exams_screen_counts_for_the_offered_task(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task()
    _file(clean_db, task, "mental/languages")
    complete_task_record(task, None)
    _retake(clean_db)                                       # before any offer: tied to no task
    _sit(clean_db, _offer(clean_db, task_id=task), right=False)
    _retake(clean_db, level="two")                          # not the exam that was offered
    assert _credit(clean_db, task) == ["unverified"]
    _retake(clean_db)
    assert _credit(clean_db, task) == ["self_verified"]


def test_a_retake_a_day_later_needs_a_new_offer(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task()
    _file(clean_db, task, "mental/languages")
    complete_task_record(task, None)
    _sit(clean_db, _offer(clean_db, task_id=task), right=False)
    clean_db.query("UPDATE exam_offers SET answered_at = now() - interval '25 hours'")
    _retake(clean_db)
    assert _credit(clean_db, task) == ["unverified"]


def test_one_sitting_settles_one_task(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    tasks = [_task(), _task("Amharic again")]
    for task in tasks:
        _file(clean_db, task, "mental/languages")
        complete_task_record(task, None)
        _sit(clean_db, _offer(clean_db, task_id=task), right=False)
    _retake(clean_db)
    assert [_credit(clean_db, task) for task in tasks] == [["unverified"], ["self_verified"]]


def test_two_offers_never_share_a_sitting(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    waiting = _offer(clean_db)
    session = _act(clean_db, exams.start, "guide-amharic", "check", level="one", skill="words")
    with pytest.raises(ValueError, match="open first"):
        _act(clean_db, guide_exams.reply, waiting["id"], True)
    with pytest.raises(ValueError, match="open already"):
        _offer(clean_db)
    _act(clean_db, exams.stop, session["id"])
    assert _act(clean_db, guide_exams.reply, waiting["id"], True)["session"]["id"] != session["id"]


def test_todays_exam_leaves_yesterdays_check_in_alone(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = create(TaskCreate(title="Practise Amharic", kind="routine", routine={
        "kind": "interval", "count": 1, "timezone": "America/New_York"}), 1, 1)["id"]
    _file(clean_db, task, "mental/languages")
    complete_task_record(task, None)
    # Two minutes before today began, New York time; the exam is at one minute past.
    midnight = "(date_trunc('day', now() AT TIME ZONE 'America/New_York') AT TIME ZONE 'America/New_York')"
    clean_db.query(f"UPDATE task_completions SET completed_at = {midnight} - interval '2 minutes'")
    _sit(clean_db, _offer(clean_db, task_id=task))
    clean_db.query(f"UPDATE exam_sessions SET finished_at = {midnight} + interval '1 minute'")
    exams.settle(1)
    assert _credit(clean_db, task) == ["unverified"]
    clean_db.query(f"UPDATE task_completions SET completed_at = {midnight} + interval '3 minutes'")
    exams.settle(1)
    assert _credit(clean_db, task) == ["self_verified"]


def test_the_dokim_sweep_retries_a_check_in_that_was_missed(clean_db):
    from utils import dokim_runner

    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task()
    _file(clean_db, task, "mental/languages")
    _sit(clean_db, _offer(clean_db, task_id=task))
    complete_task_record(task, None)
    dokim_runner.run_dokim_checks(owner_id=1, dry_run=True)
    assert _credit(clean_db, task) == ["unverified"]
    dokim_runner.run_dokim_checks(owner_id=1)
    assert _credit(clean_db, task) == ["self_verified"]


def test_an_unfiled_task_earns_nothing_until_it_is_filed(clean_db):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task("Zxqv blorp")
    clean_db.query("DELETE FROM task_tags WHERE task_id=%s", (task,))
    clean_db.query("UPDATE tasks SET category='unclassified' WHERE id=%s", (task,))
    complete_task_record(task, None)
    offer = _offer(clean_db, task_id=task)
    assert offer["self_verifies"] is False
    _sit(clean_db, offer)
    assert _credit(clean_db, task) == ["unverified"]
    _file(clean_db, task, "mental/languages")
    assert _act(clean_db, guide_exams.offers)[0]["self_verifies"] is True
    exams.settle(1)
    assert _credit(clean_db, task) == ["self_verified"]


@pytest.mark.parametrize("node", ["physical/strength-training", "mental/languages/japanese",
                                  "mental/languages/japanese/speaking", "financial/investing", "social",
                                  "financial/bills-and-obligations/housing-and-utility-payments",
                                  "mental/mindfulness-and-focus", "mental/mathematics"])
def test_a_written_exam_never_stands_in_for_real_proof(clean_db, node):
    _act(clean_db, guide_exams.write, "Study guide", _exam())
    task = _task("Something else")
    _file(clean_db, task, node)
    complete_task_record(task, None)
    _sit(clean_db, _offer(clean_db, task_id=task))
    assert _credit(clean_db, task) == ["unverified"]


# ---------------------------------------------------------------- the bridge

@pytest.mark.asyncio
async def test_a_guide_offers_over_mcp_and_only_the_owner_answers(clean_db, monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server as bridge

    _, owner = connections.issue("app", ["check_in", "manage", "confirm"])
    _, guide_token = connections.issue("Study guide", ["manage"])
    schemas = bridge.openapi_document()["components"]
    server = bridge.build_server()
    app = bridge.http_app(server, {})

    def fits(name, value):
        schema = {"$ref": f"#/components/schemas/{name}", "components": schemas}
        assert [e.message for e in Draft202012Validator(schema).iter_errors(value)] == []

    async with server.session_manager.run(), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765") as client:
        async def tool(name, **arguments):
            answer = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                     "params": {"name": name, "arguments": arguments}},
                                       headers={"Accept": "application/json, text/event-stream",
                                                "Authorization": f"Bearer {guide_token}"})
            return answer.json()["result"]

        bad = await tool("atma_write_exam", request_id="w0", exam=_exam(bank={}))
        assert bad["isError"] and "separate questions" in bad["content"][0]["text"]
        written = (await tool("atma_write_exam", request_id="w1", exam=_exam()))["structuredContent"]
        fits("WrittenExam", written)
        offered = (await tool("atma_offer_exam", request_id="o1", exam=written["exam"], kind="check", level="one",
                              skill="words", reason="You practised all week."))["structuredContent"]
        fits("ExamOffer", offered)
        assert offered["from"] == offered["exam_author"] == "Study guide"

        url = f"/api/exams/offers/{offered['id']}/reply"
        as_ = lambda token: {"Authorization": f"Bearer {token}"}
        assert (await client.post(url, json={"accept": True}, headers=as_(guide_token))).status_code == 403
        reply = await client.post(url, json={"accept": True}, headers=as_(owner))
        assert reply.status_code == 200
        fits("ExamOfferAnswer", reply.json())
        session = reply.json()["session"]
        assert (await client.post(url, json={"accept": True}, headers=as_(owner))).json()["session"]["id"] == session["id"]
        assert "right" not in json.dumps([{k: v for k, v in q.items() if k != "choices"} for q in session["questions"]])
        assert (await client.get(f"/api/exams/sessions/{session['id']}", headers=as_(guide_token))).status_code == 403
        listed = await client.get("/api/exams/offers", headers=as_(guide_token))
        fits("ExamOffer", listed.json()[0])
        assert listed.json()[0]["status"] == "accepted" and listed.json()[0]["session_status"] == "open"
        for entry in (await client.get("/api/exams", headers=as_(guide_token))).json():
            fits("Exam", entry)

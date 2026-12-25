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
    rows = [{"q": f"word {n}", "a": [f"right {n}", f"wrong {n}a", f"wrong {n}b", f"wrong {n}c"]} for n in range(12)]
    return {"id": "amharic", "name": "Amharic", "language": "am", "node": "mental/languages",
            "skills": [{"id": "words", "name": "Words", "node": "mental/languages"}],
            "levels": [{"id": "one", "name": "One", "description": "First", "draw": {"words": 5}},
                       {"id": "two", "name": "Two", "description": "Next", "draw": {"words": 5}}],
            "bank": {level: {"words": [{"instruction": "Choose.", "choices": copy.deepcopy(rows)}]}
                     for level in ("one", "two")}} | changes


def _act(db, call, *args, **kwargs):
    with db.cursor() as cur:
        return call(cur, 1, *args, **kwargs)


def _offer(db, exam="guide-amharic", kind="check", level="one", skill="words", **kwargs):
    return _act(db, guide_exams.offer, "Gyani", exam, kind, level=level, skill=skill, **kwargs)


def _sit(db, offer, right=True):
    session = _act(db, guide_exams.reply, offer["id"], True)["session"]
    for row in db.query("SELECT position, accepted FROM public.exam_answers WHERE session_id=%s", (session["id"],)):
        session = _act(db, exams.answer, session["id"], row["position"], row["accepted"][0] if right else None)
    exams.settle(1)
    return session


def _credit(db, task_id):
    return [r["credit_state"] for r in db.query(
        "SELECT credit_state FROM public.task_completions WHERE task_id=%s ORDER BY id", (task_id,))]


def _task(title="Practise Amharic", **kwargs):
    return create(TaskCreate(title=title, kind="task", **kwargs), 1, 1)["id"]


def _file(db, task_id, node):
    """File a task under a Soul Tree node, creating the tags on the way down."""
    category, *names = node.split("/")
    parent = None
    for name in names:
        parent = db.query("INSERT INTO tags(name, category, parent_tag_id) VALUES (%s,%s,%s) RETURNING id",
                          (name, category, parent))[0]["id"]
    db.query("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
    db.query("INSERT INTO task_tags(task_id, tag_id) VALUES (%s,%s)", (task_id, parent))
    db.query("UPDATE tasks SET category=%s WHERE id=%s", (category, task_id))


# ---------------------------------------------------------------- writing

def test_a_written_exam_is_checked_and_revised(clean_db):
    made = _act(clean_db, guide_exams.write, "Gyani", _exam())
    assert made["exam"] == "guide-amharic" and made["revision"] == 1
    assert _act(clean_db, guide_exams.write, "Gyani", _exam())["revision"] == 1     # the same exam again
    assert _act(clean_db, guide_exams.write, "Gyani", _exam(name="Amharic basics"))["revision"] == 2
    listed = {e["id"]: e for e in _act(clean_db, exams.overview)}
    assert listed["guide-amharic"]["author"] == "Gyani" and listed["guide-amharic"]["name"] == "Amharic basics"
    assert listed["japanese"]["author"] == ""


@pytest.mark.parametrize("changes,problem", [
    ({"node": "mental/languages/klingon"}, "no node mental/languages/klingon"),
    ({"node": "mental/languages/japanese"}, "offer 'japanese' instead"),
    ({"bank": {}}, "0 separate questions"),
    ({"skills": None}, "format"),
    ({"levels": []}, "at least one level"),
    ({"id": "../etc"}, "id names the subject"),
])
def test_a_bad_exam_says_what_to_fix(clean_db, changes, problem):
    with pytest.raises(ValueError, match=problem):
        _act(clean_db, guide_exams.write, "Gyani", _exam(**changes))


def test_a_guide_cannot_lower_the_pass_mark(clean_db):
    _act(clean_db, guide_exams.write, "Gyani", _exam(**{"pass": {"overall": 1, "skill": 0}}))
    pack = _act(clean_db, guide_exams.load, "guide-amharic")
    assert (pack.pass_overall, pack.pass_skill) == (80, 60)


def test_an_open_exam_keeps_the_revision_it_started_with(clean_db):
    _act(clean_db, guide_exams.write, "Gyani", _exam())
    session = _act(clean_db, exams.start, "guide-amharic", "level", level="one")
    _act(clean_db, guide_exams.write, "Gyani", _exam(levels=[
        {"id": "new", "name": "New", "description": "x", "draw": {"words": 5}}], bank={"new": _exam()["bank"]["one"]}))
    for row in clean_db.query("SELECT position, accepted FROM exam_answers WHERE session_id=%s", (session["id"],)):
        session = _act(clean_db, exams.answer, session["id"], row["position"], row["accepted"][0])
    assert session["result"]["levels"][0]["passed"]


# ---------------------------------------------------------------- offers

def test_no_is_remembered_and_a_new_offer_replaces_the_waiting_one(clean_db):
    first = _offer(clean_db, "japanese", level="kana", skill="hiragana")
    second = _offer(clean_db, "japanese", level="kana", skill="katakana")
    assert [o["status"] for o in _act(clean_db, guide_exams.offers)] == ["open", "replaced"]
    with pytest.raises(ValueError, match="no longer open"):
        _act(clean_db, guide_exams.reply, first["id"], True)
    assert _act(clean_db, guide_exams.reply, second["id"], False) == {"session": None}
    with pytest.raises(ValueError, match="said no"):
        _offer(clean_db, "japanese", level="kana", skill="katakana")
    assert clean_db.query("SELECT count(*) AS n FROM exam_sessions")[0]["n"] == 0


def test_the_next_level_waits_for_the_one_before(clean_db):
    _act(clean_db, guide_exams.write, "Gyani", _exam())
    with pytest.raises(ValueError, match="Pass One first"):
        _offer(clean_db, kind="level", level="two", skill=None)
    _sit(clean_db, _offer(clean_db, kind="level", skill=None))
    assert _offer(clean_db, kind="level", level="two", skill=None)["status"] == "open"


def test_an_old_offer_expires(clean_db):
    _offer(clean_db, "japanese", "placement", level=None, skill=None)
    clean_db.query("UPDATE exam_offers SET created_at = now() - interval '25 hours'")
    assert _act(clean_db, guide_exams.offers)[0]["status"] == "expired"


# ---------------------------------------------------------------- credit

@pytest.mark.parametrize("right,credit", [(True, "self_verified"), (False, "unverified")])
def test_passing_a_written_exam_self_verifies_only_the_task_it_was_for(clean_db, right, credit):
    _act(clean_db, guide_exams.write, "Gyani", _exam())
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
    _act(clean_db, guide_exams.write, "Gyani", _exam())
    task = _task()
    _file(clean_db, task, "mental/languages")
    _sit(clean_db, _offer(clean_db, task_id=task))
    complete_task_record(task, None)
    exams.settle(1, task_id=task)
    assert _credit(clean_db, task) == ["self_verified"]


@pytest.mark.parametrize("node", ["physical/strength-training", "mental/languages/japanese",
                                  "mental/languages/japanese/speaking"])
def test_a_written_exam_never_stands_in_for_real_proof(clean_db, node):
    _act(clean_db, guide_exams.write, "Gyani", _exam())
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
    _, gyani = connections.issue("Gyani", ["manage"])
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
                                                "Authorization": f"Bearer {gyani}"})
            return answer.json()["result"]

        bad = await tool("atma_write_exam", request_id="w0", exam=_exam(bank={}))
        assert bad["isError"] and "separate questions" in bad["content"][0]["text"]
        written = (await tool("atma_write_exam", request_id="w1", exam=_exam()))["structuredContent"]
        fits("WrittenExam", written)
        offered = (await tool("atma_offer_exam", request_id="o1", exam=written["exam"], kind="check", level="one",
                              skill="words", reason="You practised all week."))["structuredContent"]
        fits("ExamOffer", offered)
        assert offered["from"] == offered["exam_author"] == "Gyani"

        url = f"/api/exams/offers/{offered['id']}/reply"
        as_ = lambda token: {"Authorization": f"Bearer {token}"}
        assert (await client.post(url, json={"accept": True}, headers=as_(gyani))).status_code == 403
        reply = await client.post(url, json={"accept": True}, headers=as_(owner))
        assert reply.status_code == 200
        fits("ExamOfferAnswer", reply.json())
        session = reply.json()["session"]
        assert (await client.post(url, json={"accept": True}, headers=as_(owner))).json()["session"]["id"] == session["id"]
        assert "right" not in json.dumps([{k: v for k, v in q.items() if k != "choices"} for q in session["questions"]])
        assert (await client.get(f"/api/exams/sessions/{session['id']}", headers=as_(gyani))).status_code == 403
        listed = await client.get("/api/exams/offers", headers=as_(gyani))
        fits("ExamOffer", listed.json()[0])
        assert listed.json()[0]["status"] == "accepted" and listed.json()[0]["session_status"] == "open"
        for entry in (await client.get("/api/exams", headers=as_(gyani))).json():
            fits("Exam", entry)

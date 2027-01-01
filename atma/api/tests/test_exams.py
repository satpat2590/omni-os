"""Level exams (OMNI-320): fair packs, server-side grading, honest levels, and evidence for Dokim."""
from __future__ import annotations

import json
import math
import random
import re
import sys
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator

from utils.dharma import complete_task_record
from utils import connections, dokim, dokim_groups, dokim_signals, exams, mastery, placement, plugins, taxonomy
from utils.data import CompletionData

PACK_FILES = sorted(exams.EXAMS_DIR.glob("*.yaml"))
MCP = Path(__file__).resolve().parents[2] / "mcp"
REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture(autouse=True)
def shipped_files(monkeypatch):
    for name in ("ATMA_EXAMS_DIR", "ATMA_DOKIM_GROUPS", "ATMA_SOUL_TREE_PACK", "ATMA_SOUL_TREE_PATH"):
        monkeypatch.delenv(name, raising=False)


def _act(db, call, *args, **kwargs):
    with db.cursor() as cur:
        return call(cur, 1, *args, **kwargs)


def _key(db, session_id):
    rows = db.query("SELECT position, level, skill, accepted, question FROM public.exam_answers WHERE session_id=%s",
                    (session_id,))
    return {r["position"]: r for r in rows}


def _sit(db, session, right=lambda row: True, **kwargs):
    """Answer every question, following the session as it grows. ``right`` decides which are correct."""
    while session["status"] == "open":
        key = _key(db, session["id"])
        for question in [q for q in session["questions"] if not q["answered"]]:
            row = key[question["position"]]
            response = row["accepted"][0] if right(row) else None
            session = _act(db, exams.answer, session["id"], question["position"], response, **kwargs)
    return session


def _standing(db):
    return _act(db, lambda cur, owner: exams.standing(cur, owner, exams.get_pack("japanese")))


# ---------------------------------------------------------------- packs

@pytest.mark.parametrize("path", PACK_FILES, ids=lambda p: p.stem)
def test_a_shipped_pack_is_fair_and_fits_the_tree(path):
    from atma.soul_tree.schema import load_tree

    doc = taxonomy.load_document(path)
    nodes = [n.id for n in load_tree(taxonomy.DEFAULT_TREE_PATH).nodes]
    assert exams.problems(exams.parse(doc), nodes) == []
    # A stray comma in an `a` list would quietly add or split a choice.
    rows = []
    for by_skill in doc["bank"].values():
        for block in (b for blocks in by_skill.values() for b in blocks):
            rows += block.get("choices", []) + block.get("audio", [])
            rows += [q for p in block.get("passages", []) for q in p["questions"]]
    for row in rows:
        assert set(row) <= {"q", "en", "a", "say", "choices_target", "why", "calc"} and len(row["a"]) == len(set(row["a"])) == 4, row


def _rows(path):
    for by_skill in taxonomy.load_document(path)["bank"].values():
        for blocks in by_skill.values():
            for block in blocks:
                yield from block.get("choices", [])


def _number(text):
    found = re.search(r"-?[\d,]*\.?\d+", text.replace("$", ""))
    return float(found.group().replace(",", "")) if found else None


def test_every_calculated_answer_matches_its_formula():
    checked = 0
    for row in (r for path in PACK_FILES for r in _rows(path) if "calc" in r):
        assert not re.fullmatch(r"[\d.]+", str(row["calc"])), ("the answer again is no check", row["q"])
        value = eval(row["calc"], {"__builtins__": {}}, {"log": math.log, "max": max})  # noqa: S307 - our own file
        right, *wrong = [_number(a) for a in row["a"]]
        shown = re.search(r"\.(\d+)", row["a"][0])
        half = 0.5 * 10 ** -(len(shown.group(1)) if shown else 0) + 1e-9
        assert abs(value - right) <= half, (row["q"], value, right)
        assert all(abs(value - w) > half for w in wrong), (row["q"], value, wrong)
        checked += 1
    assert checked >= 95


def test_the_right_answer_does_not_stand_out_by_length():
    rows = [r for r in _rows(exams.EXAMS_DIR / "cfa.yaml") if "calc" not in r]
    longest = sum(len(r["a"][0]) > max(map(len, r["a"][1:])) for r in rows)
    assert longest / len(rows) <= 0.45, (longest, len(rows))


def test_no_word_list_has_two_words_with_one_answer():
    """With a shared meaning or reading, a "wrong" choice could be right."""
    for path in PACK_FILES:
        for level, by_skill in taxonomy.load_document(path)["bank"].items():
            for block in (b for blocks in by_skill.values() for b in blocks if "words" in b):
                rows = [[p.strip() for p in line.split("|")] for line in block["words"]]
                for column in (0, -2, -1):
                    values = [r[column] for r in rows]
                    assert len(values) == len(set(values)), (path.stem, level, column)


def test_another_language_is_only_another_file(clean_db, tmp_path, monkeypatch):
    words = "\n".join(f"          - palabra{i} | word {i}" for i in range(12))
    (tmp_path / "spanish.yaml").write_text(f"""
version: 1
revision: 1
id: spanish
name: Spanish
language: es
speech: es-ES
node: mental/languages/spanish
pass: {{overall: 80, skill: 60}}
skills: [{{id: vocabulary, name: Vocabulary, strand: vocabulary, node: mental/languages/spanish/vocabulary}}]
levels: [{{id: a1, name: A1, description: First words, draw: {{vocabulary: 5}}}}]
bank:
  a1:
    vocabulary:
      - ask: [meaning, recall]
        words:
{words}
""")
    (tmp_path / "broken.yaml").write_text("version: 9")
    monkeypatch.setenv("ATMA_EXAMS_DIR", str(tmp_path))
    assert list(exams.packs()) == ["spanish"]
    done = _sit(clean_db, _act(clean_db, exams.start, "spanish", "placement"))
    assert done["result"]["levels"][0]["passed"] is True


@pytest.mark.parametrize("typed, ok", [("shi", True), (" SHI ", True), ("si", True), ("ｓｈｉ", True), ("chi", False), ("", False)])
def test_typed_answers_accept_known_spellings(typed, ok):
    assert exams.is_correct({"type": "typed"}, ["shi", "si"], typed) is ok


# ---------------------------------------------------------------- sitting an exam

def test_a_placement_test_climbs_until_a_level_is_failed(clean_db):
    session = _act(clean_db, exams.start, "japanese", "placement")
    assert {q["level"] for q in session["questions"]} == {"kana"} and len(session["questions"]) == 20
    done = _sit(clean_db, session, right=lambda row: row["level"] in ("kana", "starter"))
    assert [(lv["level"], lv["passed"]) for lv in done["result"]["levels"]] == [
        ("kana", True), ("starter", True), ("n5", False)]
    now = _standing(clean_db)
    assert now["level"] == "starter" and now["open_session"] is None
    assert [lv["latest"] is not None for lv in now["levels"]] == [True, True, True, False]


def test_a_total_beginner_stops_after_the_first_level(clean_db):
    done = _sit(clean_db, _act(clean_db, exams.start, "japanese", "placement"), right=lambda row: False)
    assert len(done["questions"]) == 20
    now = _standing(clean_db)
    assert (now["level"], now["tested"]) == (None, True)
    assert clean_db.query("SELECT 1 FROM public.plugin_records") == []   # only "I don't know": no study shown


def test_a_high_total_does_not_hide_a_missing_skill():
    pack = exams.get_pack("japanese")
    level = pack.level("n5")
    rows = [{"skill": s, "correct": not (s == "listening" and i < 3)} for s, n in level.draw.items() for i in range(n)]
    graded = exams.grade_level(pack, level, rows)
    assert graded["correct"] / graded["total"] > 0.8 and graded["passed"] is False


def test_the_answer_key_stays_on_the_server_until_the_exam_ends(clean_db):
    session = _act(clean_db, exams.start, "japanese", "level", level="starter")
    session = _act(clean_db, exams.answer, session["id"], 1, None)
    assert all(not {"answer", "correct", "accepted"} & set(q) for q in session["questions"])
    done = _sit(clean_db, session)
    assert all(q["answer"] for q in done["questions"])


def test_a_skill_check_teaches_after_each_answer_and_sets_no_level(clean_db):
    session = _act(clean_db, exams.start, "japanese", "check", level="kana", skill="hiragana")
    assert len(session["questions"]) == 10 and "answer" not in session["questions"][0]
    session = _act(clean_db, exams.answer, session["id"], 1, "zzz")
    assert session["questions"][0]["correct"] is False and session["questions"][0]["answer"]
    assert "answer" not in session["questions"][1]
    done = _sit(clean_db, session)
    assert done["result"]["correct"] == 9
    assert _standing(clean_db)["level"] is None


@pytest.mark.parametrize("kind,skill", [("level", None), ("check", "hiragana")])
def test_only_placement_exams_can_be_reallocated(clean_db, kind, skill):
    session = _act(clean_db, exams.start, "japanese", kind, level="kana", skill=skill)
    _sit(clean_db, session)
    with pytest.raises(ValueError, match="placement exam"):
        _act(clean_db, placement.allocate_from_session, session["id"])
    assert not clean_db.query(
        "SELECT id FROM public.mastery_attempts WHERE session_id = %s AND marking_tier = 'placement'",
        (session["id"],),
    )


def test_only_the_first_response_counts(clean_db):
    session = _act(clean_db, exams.start, "japanese", "check", level="kana", skill="hiragana")
    right = _key(clean_db, session["id"])[1]["accepted"][0]
    _act(clean_db, exams.answer, session["id"], 1, "zzz")
    again = _act(clean_db, exams.answer, session["id"], 1, right)
    assert (again["questions"][0]["response"], again["questions"][0]["correct"]) == ("zzz", False)


def test_a_response_must_be_one_of_the_choices(clean_db):
    session = _act(clean_db, exams.start, "japanese", "check", level="n5", skill="grammar")
    with pytest.raises(ValueError, match="one of the choices"):
        _act(clean_db, exams.answer, session["id"], 1, "banana")
    with pytest.raises(ValueError, match="no such question"):
        _act(clean_db, exams.answer, session["id"], 99, None)


def test_a_device_without_a_voice_leaves_listening_untested(clean_db):
    session = _act(clean_db, exams.start, "japanese", "level", level="starter", audio=False)
    assert "listening" not in {q["skill"] for q in session["questions"]}
    done = _sit(clean_db, session)
    assert done["result"]["levels"][0]["not_tested"] == ["listening"]
    with pytest.raises(ValueError, match="can't play"):
        _act(clean_db, exams.start, "japanese", "check", level="n5", skill="listening", audio=False)
    assert _standing(clean_db)["open_session"] is None


def test_starting_twice_resumes_and_a_different_exam_waits(clean_db):
    first = _act(clean_db, exams.start, "japanese", "placement")
    assert _act(clean_db, exams.start, "japanese", "placement")["id"] == first["id"]
    with pytest.raises(ValueError, match="Finish or stop"):
        _act(clean_db, exams.start, "japanese", "level", level="n5")
    stopped = _act(clean_db, exams.stop, first["id"])
    assert (stopped["status"], stopped["result"]) == ("stopped", {"levels": []})
    assert _standing(clean_db)["tested"] is False
    _act(clean_db, exams.start, "japanese", "level", level="n5")


def test_failing_a_level_later_lowers_the_standing(clean_db):
    _sit(clean_db, _act(clean_db, exams.start, "japanese", "level", level="kana"))
    _sit(clean_db, _act(clean_db, exams.start, "japanese", "level", level="starter"))
    assert _standing(clean_db)["level"] == "starter"
    _sit(clean_db, _act(clean_db, exams.start, "japanese", "level", level="starter"), right=lambda r: False)
    assert _standing(clean_db)["level"] == "kana"


def test_a_retake_asks_unseen_questions_first(clean_db):
    ask = lambda: _sit(clean_db, _act(clean_db, exams.start, "japanese", "level", level="n5"))["id"]
    items = lambda sid: {r["item_id"] for r in clean_db.query(
        "SELECT item_id FROM public.exam_answers WHERE session_id=%s", (sid,))}
    assert not items(ask()) & items(ask())


def test_questions_on_one_passage_stay_together():
    items = exams.get_pack("japanese").bank[("n5", "reading")]
    for seed in range(20):
        passages = [i.question["passage"] for i in exams.draw(items, 5, {}, random.Random(seed))]
        runs = [p for i, p in enumerate(passages) if i == 0 or passages[i - 1] != p]
        assert len(runs) == len(set(runs))


def test_another_owner_cannot_see_or_answer_a_session(clean_db):
    session = _act(clean_db, exams.start, "japanese", "placement")
    with clean_db.cursor() as cur:
        for call in (lambda: exams.get(cur, 2, session["id"]), lambda: exams.answer(cur, 2, session["id"], 1, "a"),
                     lambda: exams.stop(cur, 2, session["id"]), lambda: exams.get(cur, 1, "not-a-uuid")):
            with pytest.raises(exams.Unknown):
                call()


def test_an_explanation_arrives_only_with_its_answer(clean_db):
    exam = _act(clean_db, exams.start, "cfa", "level", level="level-1")
    assert len(exam["questions"]) == 60 and not any("why" in q for q in exam["questions"])
    exam = _act(clean_db, exams.answer, exam["id"], 1, exam["questions"][0]["choices"][0])
    assert "why" not in exam["questions"][0]
    assert all(q["why"] for q in _act(clean_db, exams.stop, exam["id"])["questions"])

    check = _act(clean_db, exams.start, "cfa", "check", level="level-1", skill="ethics")
    check = _act(clean_db, exams.answer, check["id"], 1, None)
    assert ["why" in q for q in check["questions"]] == [True] + [False] * 9


# ---------------------------------------------------------------- Dokim

def _task(db, *names):
    tid = db.query("""INSERT INTO public.tasks (title, category, assigned_to, created_by, is_active)
                      VALUES (%s, 'mental', 1, 1, true) RETURNING id""", ("/".join(names),))[0]["id"]
    parent = None
    for name in ("Languages", "Japanese", *names):
        found = db.query("SELECT id FROM public.tags WHERE category='mental' AND name=%s "
                         "AND parent_tag_id IS NOT DISTINCT FROM %s", (name, parent))
        parent = (found or db.query("INSERT INTO public.tags (name, category, parent_tag_id) "
                                    "VALUES (%s,'mental',%s) RETURNING id", (name, parent)))[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s,%s)", (tid, parent))
    return tid


def _check_in(tid):
    return complete_task_record(tid, CompletionData(notes=""), source="self_report")["completion_id"]


def _row(db, cid):
    return db.query("SELECT credit_state, points FROM public.task_completions WHERE id=%s", (cid,))[0]


def _check(db, skill, level="kana"):
    return _sit(db, _act(db, exams.start, "japanese", "check", level=level, skill=skill))


def test_an_exam_confirms_check_ins_made_before_and_after_it(clean_db):
    session = _act(clean_db, exams.start, "japanese", "check", level="kana", skill="hiragana")
    before = _check_in(_task(clean_db, "Hiragana"))
    points = _row(clean_db, before)["points"]
    _sit(clean_db, session)
    exams.settle(1)
    assert dict(_row(clean_db, before)) == {"credit_state": "verified", "points": points}
    assert dokim.list_assessments(before, owner_id=1)[0]["policy"]["group"]["id"] == "japanese-hiragana"

    general = _task(clean_db)
    after = _check_in(general)
    exams.settle(1, task_id=general)
    assert _row(clean_db, after)["credit_state"] == "verified"


@pytest.mark.parametrize("names, verified", [
    (("Hiragana",), True), ((), True), (("Kanji",), False), (("Speaking",), False), (("Writing",), False)])
def test_an_exam_proves_only_the_skill_it_asked(clean_db, names, verified):
    _check(clean_db, "hiragana")
    cid = _check_in(_task(clean_db, *names))
    exams.settle(1)
    assert (_row(clean_db, cid)["credit_state"] == "verified") is verified


@pytest.mark.parametrize("right, verified", [(10, True), (8, True), (7, False), (0, False)])
def test_only_a_passed_check_confirms_a_check_in(clean_db, right, verified):
    session = _act(clean_db, exams.start, "japanese", "check", level="kana", skill="hiragana")
    _sit(clean_db, session, right=lambda r: r["position"] <= right)
    hiragana, general = _check_in(_task(clean_db, "Hiragana")), _check_in(_task(clean_db))
    exams.settle(1)
    assert [_row(clean_db, c)["credit_state"] == "verified" for c in (hiragana, general)] == [verified] * 2


def _task_at(db, *path, category="financial"):
    tid = db.query("""INSERT INTO public.tasks (title, category, assigned_to, created_by, is_active)
                      VALUES (%s, %s, 1, 1, true) RETURNING id""", (path[-1], category))[0]["id"]
    parent = None
    for name in path:
        parent = db.query("INSERT INTO public.tags (name, category, parent_tag_id) VALUES (%s,%s,%s) RETURNING id",
                          (name, category, parent))[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s,%s)", (tid, parent))
    return tid


@pytest.mark.parametrize("right, verified", [(7, True), (6, False)])
def test_a_passed_cfa_check_proves_its_topic_and_no_other(clean_db, right, verified):
    ethics = _check_in(_task_at(clean_db, "Investing", "Investment Ethics and Standards"))
    derivatives = _check_in(_task_at(clean_db, "Investing ", "Derivatives and Risk Management"))
    session = _act(clean_db, exams.start, "cfa", "check", level="level-1", skill="ethics")
    _sit(clean_db, session, right=lambda r: r["position"] <= right)
    exams.settle(1)
    states = [_row(clean_db, c)["credit_state"] for c in (ethics, derivatives)]
    assert states == ["verified" if verified else "unverified", "unverified"]


THEORY, HINDI = ("Music", "Music Theory"), ("Languages", "Hindi")


@pytest.mark.parametrize("right, verified", [(8, True), (7, False)])
@pytest.mark.parametrize("exam, level, skill, proven, never", [
    ("music-theory", "foundations", "harmony", [(*THEORY, "Harmony and Chord Progressions"), THEORY],
     [(*THEORY, "Counterpoint Rhythm and Form"), ("Music", "Piano"), ("Music", "Songwriting and Composition")]),
    ("hindi", "vowels", "script", [(*HINDI, "Devanagari Script"), HINDI],
     [(*HINDI, name) for name in ("Vocabulary", "Grammar", "Reading", "Listening", "Speaking", "Writing")]),
])
def test_a_passed_check_proves_its_skill_and_nothing_beyond_it(clean_db, exam, level, skill, proven, never,
                                                              right, verified):
    # The helper makes each tag once, so every task gets its own copy of the root.
    done = [_check_in(_task_at(clean_db, path[0] + " " * i, *path[1:], category="mental"))
            for i, path in enumerate(proven + never)]
    session = _act(clean_db, exams.start, exam, "check", level=level, skill=skill)
    _sit(clean_db, session, right=lambda r: r["position"] <= right)
    exams.settle(1)
    states = [_row(clean_db, c)["credit_state"] == "verified" for c in done]
    assert states == [verified] * len(proven) + [False] * len(never)


def test_a_finance_quiz_never_proves_a_money_move():
    groups = dokim_groups.load()
    for node in ("financial/investing/equities-and-index-funds/broad-market-index-funds",
                 "financial/investing/fixed-income-and-real-estate/treasury-bills-and-money-markets"):
        assert groups.for_node(node).rule is None
    assert groups.for_node("financial/investing/retirement-accounts") is None


def test_i_do_not_know_and_stopping_early_do_not_raise_the_mark(clean_db):
    cid = _check_in(_task(clean_db, "Hiragana"))
    for stop in (False, True):
        session = _act(clean_db, exams.start, "japanese", "check", level="kana", skill="hiragana")
        for position, row in _key(clean_db, session["id"]).items():
            if position <= 6:
                _act(clean_db, exams.answer, session["id"], position, row["accepted"][0])
            elif not stop:
                _act(clean_db, exams.answer, session["id"], position, None)
        if stop:
            _act(clean_db, exams.stop, session["id"])
        exams.settle(1)
        assert _row(clean_db, cid)["credit_state"] == "unverified"


def test_a_retake_confirms_the_check_in_a_failed_exam_did_not(clean_db):
    cid = _check_in(_task(clean_db, "Hiragana"))   # before the owner's first exam ever
    points = _row(clean_db, cid)["points"]
    for _ in range(15):   # more failures than a check has retries
        session = _act(clean_db, exams.start, "japanese", "check", level="kana", skill="hiragana")
        for position in range(1, 11):
            _act(clean_db, exams.answer, session["id"], position, "zzz")
        exams.settle(1)
    assert dict(_row(clean_db, cid)) == {"credit_state": "unverified", "points": points}
    _check(clean_db, "hiragana")
    exams.settle(1)
    assert dict(_row(clean_db, cid)) == {"credit_state": "verified", "points": points}


def test_a_level_exam_proves_each_skill_on_its_own_mark(clean_db):
    _sit(clean_db, _act(clean_db, exams.start, "japanese", "level", level="kana"),
         right=lambda r: r["skill"] == "hiragana")
    kana = [_check_in(_task(clean_db, *n)) for n in (("Hiragana",), ("Katakana",), ())]
    exams.settle(1)
    assert [_row(clean_db, c)["credit_state"] for c in kana] == ["verified", "unverified", "unverified"]


def test_one_session_does_not_confirm_two_check_ins_of_a_task(clean_db):
    _check(clean_db, "hiragana")
    tid = _task(clean_db, "Hiragana")
    first = _check_in(tid)
    exams.settle(1)
    clean_db.query("UPDATE public.tasks SET is_active = true WHERE id = %s", (tid,))
    second = _check_in(tid)
    exams.settle(1)
    assert [_row(clean_db, c)["credit_state"] for c in (first, second)] == ["verified", "unverified"]


def test_the_exam_provider_is_known_to_dokim_and_left_alone_by_plugin_sync(clean_db):
    _check(clean_db, "hiragana")
    assert exams.PROVIDER in {p["provider_id"] for p in dokim_signals.list_dokim_providers(1, database=clean_db)}
    assert exams.PROVIDER not in {p["plugin_id"] for p in plugins.list_plugin_configs(1, database=clean_db)}
    assert plugins.sync_all_plugins(1, database=clean_db) == []


def test_an_owner_who_turns_exam_evidence_off_keeps_it_off(clean_db):
    _check(clean_db, "hiragana")
    clean_db.query("UPDATE public.plugin_configs SET enabled = false WHERE plugin_id = %s", (exams.PROVIDER,))
    _check(clean_db, "hiragana")
    assert clean_db.query("SELECT enabled FROM public.plugin_configs WHERE plugin_id = %s", (exams.PROVIDER,)) == [
        {"enabled": False}]


def test_a_settle_with_no_exam_uses_up_no_retries(clean_db):
    _act(clean_db, exams.stop, _act(clean_db, exams.start, "japanese", "placement")["id"])
    _check_in(_task(clean_db, "Hiragana"))
    assert exams.settle(1) is None
    assert [c["attempts"] for c in dokim.list_checks(owner_id=1)] == [0]


# ---------------------------------------------------------------- the bridge

@pytest.mark.asyncio
async def test_the_owner_sits_an_exam_over_rest_and_an_agent_cannot(clean_db, monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server as bridge

    _, owner = connections.issue("app", ["check_in", "manage", "confirm"])
    _, agent = connections.issue("agent", ["check_in", "manage"])
    app = bridge.http_app(bridge.build_server(), {})
    schemas = bridge.openapi_document()["components"]

    def fits(name, value):
        schema = {"$ref": f"#/components/schemas/{name}", "components": schemas}
        assert [e.message for e in Draft202012Validator(schema).iter_errors(value)] == []

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765") as client:
        async def call(method, path, token=owner, **kwargs):
            return await client.request(method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs)

        begin = {"exam": "japanese", "kind": "check", "level": "kana", "skill": "hiragana"}
        assert (await call("POST", "/api/exams/sessions", agent, json=begin)).status_code == 403
        assert (await call("POST", "/api/exams/sessions", json={**begin, "score": 100})).status_code == 422
        assert (await call("POST", "/api/exams/sessions", json={**begin, "exam": "klingon"})).status_code == 404
        started = await call("POST", "/api/exams/sessions", json=begin)
        assert started.status_code == 200
        session = started.json()
        fits("ExamSession", session)
        url = f"/api/exams/sessions/{session['id']}"
        assert (await call("GET", url, agent)).status_code == 403

        cid = _check_in(_task(clean_db, "Hiragana"))
        for position, row in _key(clean_db, session["id"]).items():
            session = (await call("POST", f"{url}/answers",
                                  json={"position": position, "response": row["accepted"][0]})).json()
        assert session["status"] == "finished"
        fits("ExamSession", session)
        assert _row(clean_db, cid)["credit_state"] == "verified"   # settled with the last answer

        # Exam first, then a check-in through the bridge.
        tid = _task(clean_db)
        assert (await call("POST", f"/api/tasks/{tid}/complete", json={})).status_code == 200
        assert clean_db.query("SELECT credit_state FROM public.task_completions WHERE task_id=%s", (tid,)) == [
            {"credit_state": "verified"}]

        listed = await call("GET", "/api/exams", agent)
        fits("Exam", listed.json()[0])
        assert "accepted" not in json.dumps(listed.json())
        assert (await call("GET", "/api/exams/sessions/nope")).status_code == 404
        assert (await call("POST", f"{url}/stop")).json()["status"] == "finished"


def test_a_mastery_database_error_cannot_abort_the_exam_close(clean_db, monkeypatch):
    """The close and its evidence stand; only the mastery writes are undone."""
    def fail_in_the_database(cur, *args, **kwargs):
        cur.execute("SELECT 1/0")

    monkeypatch.setattr(mastery, "replay_objectives", fail_in_the_database)
    level = exams.packs()["japanese"].levels[0].id
    closed = _sit(clean_db, _act(clean_db, exams.start, "japanese", "level", level=level))
    assert closed["status"] == "finished"
    counts = clean_db.query("""SELECT (SELECT count(*) FROM public.exam_sessions WHERE status = 'finished') AS closed,
                                      (SELECT count(*) FROM public.plugin_records) AS evidence,
                                      (SELECT count(*) FROM public.mastery_attempts) AS attempts""")[0]
    assert counts == {"closed": 1, "evidence": 1, "attempts": 0}

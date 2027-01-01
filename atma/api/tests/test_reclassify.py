"""Reclassifying a task's Soul Tree node, archived tasks included (OMNI-213).

A completed one-off is archived, and its points must still follow its node: set, clear,
re-suggest and accept work on it without unarchiving it, through governance, the bridge's REST and
MCP, and the CLI. Each change lands in classification_feedback as the task's history, and the
history-only kinds never become training labels.
"""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for _p in (str(ROOT), str(ROOT / "lib" / "src"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import httpx
import psycopg2
import pytest
from jsonschema import Draft202012Validator

from atma import cli as atma_cli
from utils.dharma import complete_task_record
from utils.skill_tree import build_skill_tree_payload
from utils import connections, governance, router
from utils.classifiers import ClassificationResult, SoulTreeView
from utils.classifiers.distill import cases_from_feedback
from utils.classifiers.memory import FeedbackMemoryStore
from utils.data import CompletionData, TaskCreate

MCP = Path(__file__).resolve().parents[2] / "mcp"
BASE = "http://127.0.0.1:8765"


class _ByTitle:
    """A classifier that files a title by its first matching keyword, confidently."""

    name = "by-title"

    def __init__(self, routes, confidence=0.9):
        self.routes, self.confidence = routes, confidence

    def classify(self, *, title, description="", hint=None, tree=None):
        text = f"{title} {description or ''}".lower()
        category, path = next((route for word, route in self.routes.items() if word in text),
                              next(iter(self.routes.values())))
        return ClassificationResult(category=category, path=list(path), node_id="n",
                                    confidence=self.confidence, method="stub")


@pytest.fixture
def routing(clean_db, monkeypatch):
    for name in ("ATMA_CLASSIFIER", "ATMA_CLASSIFIER_BACKEND", "ATMA_AUTOTAG_MIN_CONFIDENCE",
                 "ATMA_CLASSIFIER_CALIBRATION", "ATMA_SOUL_TREE_PATH"):
        monkeypatch.delenv(name, raising=False)
    router.reset()
    tree = SoulTreeView.load_default()

    def use(stub):
        monkeypatch.setattr(router, "_load", lambda: (stub, tree))

    yield use
    router.reset()


# Keyword order matters: a description that mentions a haiku skews a kettlebell title.
ROUTES = {"haiku": ("mental", ["Writing", "Creative Writing"]),
          "kettlebell": ("physical", ["Strength Training", "Kettlebell Training"])}


def _tag(db, category, *path):
    parent = None
    for name in path:
        rows = db.query("select id from tags where name=%s and category=%s and parent_tag_id is not distinct from %s",
                        (name, category, parent))
        parent = rows[0]["id"] if rows else db.query(
            "insert into tags(name,category,parent_tag_id) values (%s,%s,%s) returning id",
            (name, category, parent))[0]["id"]
    return parent


def _linked(db, task_id):
    return [r["tag_id"] for r in db.query("select tag_id from task_tags where task_id=%s order by tag_id", (task_id,))]


def _history(db, task_id):
    with db.cursor() as cur:
        return governance.history(cur, task_id)


def _node(tree, *names):
    for name in names:
        tree = next(child for child in tree["children"] if child["name"] == name)
    return tree


def _completed_one_off(db, title, tag_id):
    """A one-off task, checked in once: completing it archives it."""
    task = governance.create(TaskCreate(title=title, tag_id=tag_id, priority=2), 1, 1)
    complete_task_record(task["id"], CompletionData())
    row = db.query("select * from tasks where id=%s", (task["id"],))[0]
    assert row["is_active"] is False
    return row


# ---------------------------------------------------------------- governance

def test_setting_an_archived_tasks_node_rerolls_its_credit_without_unarchiving(routing, clean_db):
    routing(_ByTitle(ROUTES))
    wrong = _tag(clean_db, "mental", "Writing", "Creative Writing")
    right = _tag(clean_db, "physical", "Strength Training", "Kettlebell Training")
    task = _completed_one_off(clean_db, "Kettlebell triples", wrong)
    before = build_skill_tree_payload(owner_id=1)
    points = _node(before, "Mental", "Writing", "Creative Writing")["points"]
    assert points > 0

    # Owner-scoped edits now work on archived tasks, matching the CLI.
    edited = governance.edit(task["id"], {"tag_id": right}, owner=1)
    assert edited["is_active"] is False and edited["category"] == "physical"
    # Restore the wrong node so the dedicated reclassify path is still covered.
    governance.reclassify(task["id"], "set", tag_id=wrong, owner=1)
    row = governance.reclassify(task["id"], "set", tag_id=right, owner=1, actor="connection:test")
    assert row["is_active"] is False and row["category"] == "physical"
    assert _linked(clean_db, task["id"]) == [right]

    after = build_skill_tree_payload(owner_id=1)
    assert _node(after, "Physical", "Strength Training", "Kettlebell Training")["points"] == points
    assert _node(after, "Mental")["points"] == 0
    assert after["points"] == before["points"]

    [change] = [c for c in _history(clean_db, task["id"]) if c["actor"] == "connection:test"]
    assert change["kind"] == "manual" and change["method"] == "manual"
    assert change["previous_paths"] == [{"tag_id": wrong, "category": "mental", "path": ["Writing", "Creative Writing"]}]
    assert change["corrected_paths"][0]["path"] == ["Strength Training", "Kettlebell Training"]


def test_clear_then_resuggest_an_archived_task(routing, clean_db):
    routing(_ByTitle(ROUTES))
    task = governance.create(TaskCreate(title="Kettlebell triples", priority=2), 1, 1)
    assert task["classification"]["method"] == "stub"
    complete_task_record(task["id"], CompletionData())
    [auto] = _linked(clean_db, task["id"])

    cleared = governance.reclassify(task["id"], "clear", owner=1, actor="cli")
    assert cleared["category"] == "unclassified" and cleared["is_active"] is False
    assert cleared["classification"]["cleared"] is True and not _linked(clean_db, task["id"])
    assert _node(build_skill_tree_payload(owner_id=1), "Physical")["points"] == 0

    again = governance.reclassify(task["id"], "resuggest", owner=1, actor="cli")
    assert again["category"] == "physical" and again["classification"]["method"] == "stub"
    assert "kind_source" not in again["classification"]
    assert _linked(clean_db, task["id"]) == [auto]
    assert _node(build_skill_tree_payload(owner_id=1), "Physical")["points"] > 0

    assert [(c["kind"], c["method"]) for c in _history(clean_db, task["id"])] == [
        ("cleared", "manual"), ("resuggest", "auto")]
    assert _history(clean_db, task["id"])[0]["previous_paths"][0]["tag_id"] == auto


def test_reclassify_refuses_errands_bad_arguments_and_other_owners(routing, clean_db):
    routing(_ByTitle(ROUTES))
    errand = governance.create(TaskCreate(title="Buy milk", kind="errand"), 1, 1)
    for action in ("clear", "resuggest"):
        with pytest.raises(ValueError, match="errand"):
            governance.reclassify(errand["id"], action, owner=1)
    task = governance.create(TaskCreate(title="Kettlebell triples"), 1, 1)
    with pytest.raises(ValueError, match="tag_id"):
        governance.reclassify(task["id"], "set", owner=1)
    with pytest.raises(ValueError, match="tag_id"):
        governance.reclassify(task["id"], "clear", tag_id=1, owner=1)
    with pytest.raises(ValueError, match="Action"):
        governance.reclassify(task["id"], "unarchive", owner=1)
    with pytest.raises(ValueError, match="no suggestion"):
        governance.reclassify(task["id"], "accept", owner=1)
    clean_db.query("insert into users (id, name) values (9, 'Other')")
    assert governance.reclassify(task["id"], "resuggest", owner=9) is None
    assert governance.reclassify(999999, "resuggest", owner=1) is None


def test_accepting_a_suggestion_on_an_archived_task(routing, clean_db):
    routing(_ByTitle(ROUTES, confidence=0.4))
    task = governance.create(TaskCreate(title="Kettlebell triples"), 1, 1)
    assert task["classification"]["method"] == "pending"
    governance.edit(task["id"], {"is_active": False}, owner=1)
    row = governance.accept_suggestion(task["id"], 1)
    assert row["is_active"] is False and row["classification"]["method"] == "manual"
    assert row["classification"]["path"] == ["Strength Training", "Kettlebell Training"]
    [tag] = _linked(clean_db, task["id"])
    with clean_db.cursor() as cur:
        assert router.tag_path(cur, tag) == ("physical", ["Strength Training", "Kettlebell Training"])
    assert [c["method"] for c in _history(clean_db, task["id"])] == ["accepted"]


def test_editing_the_words_resuggests_atmas_node_but_keeps_the_owners(routing, clean_db):
    routing(_ByTitle(ROUTES))
    task = governance.create(TaskCreate(title="Kettlebell triples"), 1, 1)
    [lifting] = _linked(clean_db, task["id"])

    renamed = governance.edit(task["id"], {"title": "Draft a haiku"}, owner=1, reporter="connection:x")
    assert renamed["category"] == "mental" and renamed["classification"]["input_title"] == "Draft a haiku"
    [reading] = _linked(clean_db, task["id"])
    with clean_db.cursor() as cur:
        assert router.tag_path(cur, reading) == ("mental", ["Writing", "Creative Writing"])
    [change] = _history(clean_db, task["id"])
    assert (change["kind"], change["actor"]) == ("resuggest", "connection:x")
    assert change["previous_paths"][0]["tag_id"] == lifting

    # Clearing a skewing description re-suggests too.
    governance.edit(task["id"], {"title": "Kettlebell triples", "description": "after drafting a haiku"}, owner=1)
    assert _linked(clean_db, task["id"]) == [reading]
    governance.edit(task["id"], {"description": None}, owner=1)
    assert _linked(clean_db, task["id"]) == [lifting]

    # Sending the same words again is not a re-suggestion.
    count = len(_history(clean_db, task["id"]))
    governance.edit(task["id"], {"title": "Kettlebell triples", "description": None}, owner=1)
    assert len(_history(clean_db, task["id"])) == count

    # Once the owner picks the node, new words leave it alone.
    governance.reclassify(task["id"], "set", tag_id=reading, owner=1)
    kept = governance.edit(task["id"], {"title": "Kettlebell fives"}, owner=1)
    assert kept["category"] == "mental" and _linked(clean_db, task["id"]) == [reading]


def test_a_blank_description_is_not_new_words(routing, clean_db):
    routing(_ByTitle(ROUTES))
    task = governance.create(TaskCreate(title="Kettlebell triples"), 1, 1)
    assert task["description"] is None
    # A client that always sends the description field sends "" for none.
    governance.edit(task["id"], {"title": "Kettlebell triples", "description": ""}, owner=1)
    governance.edit(task["id"], {"title": " Kettlebell triples "}, owner=1)
    assert _history(clean_db, task["id"]) == []


def test_a_category_the_owner_chose_survives_a_later_title_edit(routing, clean_db):
    routing(_ByTitle(ROUTES))
    task = governance.create(TaskCreate(title="Kettlebell triples"), 1, 1)
    moved = governance.edit(task["id"], {"category": "mental"}, owner=1, reporter="cli")
    assert moved["classification"]["method"] == "manual" and moved["classification"]["tag_id"] is None
    assert not _linked(clean_db, task["id"])
    renamed = governance.edit(task["id"], {"title": "Kettlebell fives"}, owner=1)
    assert renamed["category"] == "mental" and not _linked(clean_db, task["id"])
    assert [c["kind"] for c in _history(clean_db, task["id"])] == ["category"]


def test_clear_keeps_provenance_and_set_refiles_an_errand_as_growth(routing, clean_db):
    routing(_ByTitle(ROUTES))
    lifting = _tag(clean_db, "physical", "Strength Training", "Kettlebell Training")
    routine = governance.create(TaskCreate(title="Kettlebell triples 3x a week", kind="routine"), 1, 1)
    assert routine["classification"]["kind_source"] == "owner"
    cleared = governance.reclassify(routine["id"], "clear", owner=1)
    assert cleared["classification"]["kind_source"] == "owner"
    assert cleared["classification"]["schedule_inferred"] == routine["classification"]["schedule_inferred"]

    errand = governance.create(TaskCreate(title="Buy chalk", kind="errand"), 1, 1)
    refiled = governance.reclassify(errand["id"], "set", tag_id=lifting, owner=1)
    assert (refiled["kind"], refiled["category"]) == ("task", "physical")
    assert _linked(clean_db, errand["id"]) == [lifting]


def test_history_only_rows_are_never_training_labels(routing, clean_db):
    routing(_ByTitle(ROUTES))
    owned = _tag(clean_db, "physical", "Strength Training", "Kettlebell Training")
    labelled = governance.create(TaskCreate(title="Kettlebell triples", tag_id=owned), 1, 1)
    resuggested = governance.create(TaskCreate(title="Kettlebell doubles", tag_id=owned), 1, 1)
    governance.reclassify(resuggested["id"], "resuggest", owner=1)
    cleared = governance.create(TaskCreate(title="Kettlebell singles", tag_id=owned), 1, 1)
    governance.reclassify(cleared["id"], "clear", owner=1)

    rows = clean_db.query("""select f.id,f.task_id,f.kind,f.corrected_category,f.corrected_paths,f.created_at,
                                    t.title,t.description from classification_feedback f
                             join tasks t on t.id=f.task_id order by f.id""")
    assert {r["kind"] for r in rows} == {"manual", "resuggest", "cleared"}
    assert [case["title"] for case in cases_from_feedback(rows)] == ["Kettlebell triples"]

    store = FeedbackMemoryStore()
    store.load_from_postgres(lambda sql, params: [dict(r) for r in reversed(rows)])
    assert [entry.title for entry in store.entries] == ["Kettlebell triples"]


def test_feedback_kinds_are_still_checked(clean_db):
    task = clean_db.query("insert into tasks(title) values ('x') returning id")[0]["id"]
    with pytest.raises(psycopg2.Error, match="classification_feedback_kind_check"):
        clean_db.query("insert into classification_feedback(task_id,kind) values (%s,'guess')", (task,))


# ---------------------------------------------------------------- REST, MCP and the CLI

@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def _auth(credential, key=None):
    headers = {"Authorization": f"Bearer {credential}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


@pytest.mark.asyncio
async def test_rest_and_mcp_reclassify_an_archived_task(routing, clean_db, bridge):
    routing(_ByTitle(ROUTES))
    wrong = _tag(clean_db, "mental", "Writing", "Creative Writing")
    right = _tag(clean_db, "physical", "Strength Training", "Kettlebell Training")
    task = _completed_one_off(clean_db, "Kettlebell triples", wrong)
    connection, writer = connections.issue("desk", ["manage"])
    _, read = connections.issue("observer", ["read"])
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server, {})), base_url=BASE)
    path = f"/api/tasks/{task['id']}/classification"
    async with server.session_manager.run(), client as http:
        async def tool(name, args):
            r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                              "params": {"name": name, "arguments": args}},
                                headers={"Accept": "application/json, text/event-stream", **_auth(writer)})
            result = r.json()["result"]
            assert not result["isError"], result
            return result["structuredContent"]

        # PATCH edits an archived task without unarchiving it. Classification stays on /classification.
        patched = await http.patch(f"/api/tasks/{task['id']}", json={"title": "Kettlebell triples"},
                                   headers=_auth(writer, "p1"))
        assert patched.status_code == 200, patched.text
        assert patched.json()["is_active"] is False and patched.json()["title"] == "Kettlebell triples"
        assert (await http.patch("/api/tasks/999999", json={"title": "Nope"},
                                 headers=_auth(writer))).status_code == 404
        assert (await http.post(path, json={"action": "set", "tag_id": right}, headers=_auth(read))).status_code == 403
        moved = await http.post(path, json={"action": "set", "tag_id": right}, headers=_auth(writer, "r1"))
        assert moved.status_code == 200, moved.text
        assert moved.json()["category"] == "physical" and moved.json()["is_active"] is False
        assert moved.json()["classification"]["path"] == ["Strength Training", "Kettlebell Training"]
        retry = await http.post(path, json={"action": "set", "tag_id": right}, headers=_auth(writer, "r1"))
        assert retry.json() == moved.json()
        assert _linked(clean_db, task["id"]) == [right]

        by_mcp = await tool("atma_reclassify_task", {"request_id": "m1", "task_id": task["id"], "action": "clear"})
        assert by_mcp["category"] == "unclassified" and not _linked(clean_db, task["id"])
        by_rest = await http.post(path, json={"action": "clear"}, headers=_auth(writer, "m1"))
        assert by_rest.json() == by_mcp                                   # one receipt for both doors

        resuggested = await http.post(path, json={"action": "resuggest"}, headers=_auth(writer))
        assert resuggested.json()["category"] == "physical"

        one = (await http.get(f"/api/tasks/{task['id']}", headers=_auth(read))).json()
        assert [c["kind"] for c in one["classification_history"]] == ["manual", "manual", "cleared", "resuggest"]
        assert {c["actor"] for c in one["classification_history"][-3:]} == {f"connection:{connection}"}
        assert one["classification_history"][-1]["method"] == "auto"
        assert [p["path"] for p in one["soul_tree_paths"]] == [["Strength Training", "Kettlebell Training"]]

        document = (await http.get("/api/openapi.json")).json()
        schema = {"$ref": "#/components/schemas/Task", "components": document["components"]}
        assert not list(Draft202012Validator(schema).iter_errors(one)), one
        assert not list(Draft202012Validator(schema).iter_errors(resuggested.json()))

        for bad in ({"action": "set"}, {"action": "clear", "tag_id": right}):
            refused = await http.post(path, json=bad, headers=_auth(writer))
            assert refused.status_code == 400, refused.text
        for bad in ({"action": "unarchive"}, {"action": "set", "tag_id": 0}, {}, {"action": "clear", "owner": 2}):
            assert (await http.post(path, json=bad, headers=_auth(writer))).status_code == 422
        assert (await http.post("/api/tasks/999999/classification", json={"action": "clear"},
                                headers=_auth(writer))).status_code == 404
        other = clean_db.query("insert into users(name) values ('other') returning id")[0]["id"]
        private = clean_db.query("insert into tasks(title, assigned_to) values ('private', %s) returning id",
                                 (other,))[0]["id"]
        assert (await http.post(f"/api/tasks/{private}/classification", json={"action": "clear"},
                                headers=_auth(writer))).status_code == 404


def _cli(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        assert atma_cli.main(list(argv)) == 0
    return out.getvalue()


@pytest.mark.asyncio
async def test_patch_archived_automatic_task_resuggests_without_unarchiving(routing, clean_db, bridge):
    routing(_ByTitle(ROUTES))
    task = governance.create(TaskCreate(title="Kettlebell triples", priority=2), 1, 1)
    complete_task_record(task["id"], CompletionData())
    _, writer = connections.issue("desk", ["manage"])
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server, {})), base_url=BASE)
    async with server.session_manager.run(), client as http:
        patched = await http.patch(
            f"/api/tasks/{task['id']}", json={"title": "Draft a haiku"}, headers=_auth(writer, "arch-edit"),
        )
        assert patched.status_code == 200, patched.text
        body = patched.json()
        assert body["is_active"] is False and body["title"] == "Draft a haiku"
        assert body["category"] == "mental"
        assert body["classification"]["path"] == ["Writing", "Creative Writing"]
        shown = (await http.get(f"/api/tasks/{task['id']}", headers=_auth(writer))).json()
        assert shown["is_active"] is False
        assert [c["kind"] for c in shown["classification_history"]][-1] == "resuggest"


YOGA = ("Movement", "Yoga")
FOCUS = ("Mindfulness and Focus",)


def _homes(db, task_id):
    with db.cursor() as cur:
        paths = router.tag_paths_for(cur, governance.linked_tags(cur, task_id))
    return sorted((p["category"], tuple(p["path"])) for p in paths)


BOTH = [("mental", FOCUS), ("physical", YOGA)]


@pytest.mark.parametrize("title", ["Yoga", "yoga class", "Practice yoga every day"])
def test_an_everyday_activity_links_both_homes(routing, clean_db, title):
    """The activity catalog answers before the classifier, and follows the same rule."""
    routing(_ByTitle(ROUTES))
    shown = governance.preview(title)
    assert shown["method"] == "catalog" and [s["category"] for s in shown["suggestions"]] == ["physical", "mental"]
    task = governance.create(TaskCreate(title=title, priority=2), 1, 1)
    assert task["category"] == "physical" and _homes(clean_db, task["id"]) == BOTH


def test_one_root_only_when_the_setting_says_so(routing, clean_db, monkeypatch):
    routing(_ByTitle(ROUTES))
    monkeypatch.setenv("ATMA_CLASSIFIER_MULTI_ROOT", "0")
    typed = governance.create(TaskCreate(title="Yoga", priority=2), 1, 1)
    picked = governance.create(TaskCreate(title="Studio hour", tag_id=_tag(clean_db, "physical", *YOGA), priority=2), 1, 1)
    assert _homes(clean_db, typed["id"]) == _homes(clean_db, picked["id"]) == [("physical", YOGA)]


def test_a_node_picked_by_hand_brings_its_second_home(routing, clean_db):
    routing(_ByTitle(ROUTES))
    yoga = _tag(clean_db, "physical", *YOGA)
    created = governance.create(TaskCreate(title="Studio hour", tag_id=yoga, priority=2), 1, 1)
    assert created["category"] == "physical" and created["classification"]["tag_id"] == yoga
    assert _homes(clean_db, created["id"]) == BOTH

    # A style under Yoga inherits the second home; a node without one still links alone.
    flow = _tag(clean_db, "physical", *YOGA, "Vinyasa and Power Yoga")
    governance.reclassify(created["id"], "set", tag_id=flow)
    assert _homes(clean_db, created["id"]) == [("mental", FOCUS), ("physical", (*YOGA, "Vinyasa and Power Yoga"))]
    bells = _tag(clean_db, "physical", "Strength Training", "Kettlebell Training")
    governance.edit(created["id"], {"tag_id": bells})
    assert _linked(clean_db, created["id"]) == [bells]
    with pytest.raises(ValueError, match="no second home"):
        governance.reclassify(created["id"], "set", tag_id=bells, second_home=True)


def test_one_task_can_leave_out_its_second_home(routing, clean_db):
    routing(_ByTitle(ROUTES))
    yoga = _tag(clean_db, "physical", *YOGA)
    task = governance.create(TaskCreate(title="Yoga", priority=2), 1, 1)
    complete_task_record(task["id"], CompletionData())
    both = build_skill_tree_payload(owner_id=1)
    assert _node(both, "Mental")["points"] == _node(both, "Physical")["points"] > 0

    row = governance.reclassify(task["id"], "set", tag_id=yoga, second_home=False)
    assert row["classification"]["second_home"] is False and _linked(clean_db, task["id"]) == [yoga]
    one = build_skill_tree_payload(owner_id=1)
    assert _node(one, "Mental")["points"] == 0 and one["points"] == both["points"]

    # Saving the same node again keeps the choice; asking for the second home restores it.
    governance.edit(task["id"], {"tag_id": yoga, "title": "Evening yoga"})
    assert _linked(clean_db, task["id"]) == [yoga]
    row = governance.reclassify(task["id"], "set", tag_id=yoga, second_home=True)
    assert "second_home" not in row["classification"] and _homes(clean_db, task["id"]) == BOTH
    with pytest.raises(ValueError, match="only with set"):
        governance.reclassify(task["id"], "clear", second_home=False)
    assert [c["kind"] for c in _history(clean_db, task["id"])] == ["correction", "manual", "manual"]


def test_picking_what_atma_predicted_is_a_confirmation_with_or_without_the_second_home(routing, clean_db):
    routing(_ByTitle({"studio": ("physical", list(YOGA))}))
    yoga = _tag(clean_db, "physical", *YOGA)
    sure = governance.create(TaskCreate(title="Studio hour", priority=2), 1, 1)
    governance.reclassify(sure["id"], "set", tag_id=yoga)
    routing(_ByTitle({"studio": ("physical", list(YOGA))}, confidence=0.3))
    unsure = governance.create(TaskCreate(title="Studio hour two", priority=2), 1, 1)
    assert _linked(clean_db, unsure["id"]) == []
    governance.accept_suggestion(unsure["id"])
    for task in (sure, unsure):
        assert _homes(clean_db, task["id"]) == BOTH
        assert [c["kind"] for c in _history(clean_db, task["id"])] == ["confirmation"]


@pytest.mark.asyncio
async def test_rest_and_cli_can_leave_out_the_second_home(routing, clean_db, bridge):
    routing(_ByTitle(ROUTES))
    yoga = _tag(clean_db, "physical", *YOGA)
    task = governance.create(TaskCreate(title="Yoga", priority=2), 1, 1)
    _, writer = connections.issue("desk", ["manage"])
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server, {})), base_url=BASE)
    async with client as http:
        for n, (choice, homes) in enumerate([(False, BOTH[1:]), (True, BOTH)]):
            r = await http.post(f"/api/tasks/{task['id']}/classification", headers=_auth(writer, f"home-{n}"),
                                json={"action": "set", "tag_id": yoga, "second_home": choice})
            assert r.status_code == 200, r.text
            assert _homes(clean_db, task["id"]) == homes
    tid = str(task["id"])
    _cli("task", "reclassify", tid, "--path", "physical/Movement/Yoga", "--one-home")
    assert _homes(clean_db, task["id"]) == BOTH[1:]
    assert atma_cli.main(["task", "reclassify", tid, "--clear", "--one-home"]) != 0


def test_cli_reclassify_and_edit_follow_the_same_rules(routing, clean_db):
    routing(_ByTitle(ROUTES))
    wrong = _tag(clean_db, "mental", "Writing", "Creative Writing")
    right = _tag(clean_db, "physical", "Strength Training", "Kettlebell Training")
    task = _completed_one_off(clean_db, "Kettlebell triples", wrong)
    tid = str(task["id"])

    moved = json.loads(_cli("task", "reclassify", tid, "--path", "physical/Strength Training/Kettlebell Training", "--json"))
    assert moved["category"] == "physical" and moved["is_active"] is False
    assert moved["classification"]["path"] == ["Strength Training", "Kettlebell Training"]
    assert _linked(clean_db, task["id"]) == [right]
    assert json.loads(_cli("task", "reclassify", tid, "--clear", "--json"))["category"] == "unclassified"
    tagged = json.loads(_cli("task", "reclassify", tid, "--tag", str(wrong), "--json"))
    assert tagged["category"] == "mental"
    assert tagged["classification"]["path"] == ["Writing", "Creative Writing"]
    assert "Reclassified" in _cli("task", "reclassify", tid, "--resuggest")
    assert atma_cli.main(["task", "reclassify", tid, "--path", "physical/Nowhere"]) != 0

    # `task edit --category` goes through governance: the classification snapshot survives, as the
    # owner's, so a later title edit keeps the category.
    edited = json.loads(_cli("task", "edit", tid, "--category", "mental", "--json"))
    assert edited["category"] == "mental" and edited["classification"]["method"] == "manual"
    renamed = json.loads(_cli("task", "edit", tid, "--title", "Kettlebell fives", "--json"))
    assert renamed["category"] == "mental"

    shown = json.loads(_cli("task", "show", tid, "--json"))
    kinds = [c["kind"] for c in shown["classification_history"]]
    assert kinds[-5:] == ["manual", "cleared", "manual", "resuggest", "category"]
    assert {c["actor"] for c in shown["classification_history"][-5:]} == {"cli"}
    assert "Classification history:" in _cli("task", "show", tid)

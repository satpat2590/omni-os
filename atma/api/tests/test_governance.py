from concurrent.futures import ThreadPoolExecutor
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from main import app
from utils import auth, governance
from utils.classifiers import SoulTreeView
from utils.data import TaskCreate


@pytest.fixture
def owner(clean_db, monkeypatch):
    monkeypatch.setenv("ATMA_GOVERNANCE", "1")
    monkeypatch.setenv("OMNI_AI_PROVIDER", "offline")
    monkeypatch.setenv("ATMA_AGENT_TOKEN", "owner-test")
    auth.load_agent_registry.cache_clear()
    yield TestClient(app, headers={"Authorization": "Bearer owner-test"})
    auth.load_agent_registry.cache_clear()


def test_title_only_concurrent_creation_and_reparent(owner, clean_db):
    def add(_):
        res = owner.post("/api/agent/tasks", json={"title": "Learn piano"})
        assert res.status_code == 200, res.text
        return res.json()["classification"]["tag_id"]
    with ThreadPoolExecutor(2) as pool:
        tag, same = pool.map(add, range(2))
    assert tag == same
    parent = clean_db.query("insert into tags(name,category) values ('Arts','mental') returning id")[0]["id"]
    move = lambda t,p: owner.patch(f"/api/tags/{t}/parent",json={"parent_tag_id":p})
    assert move(tag,parent).status_code == 200
    assert move(parent,tag).status_code == 409
    assert move(tag,tag).status_code == 409
    assert clean_db.query("select tag_id from task_tags") == [{"tag_id":tag}]*2
    assert add(2) == tag
    assert move(tag,None).status_code == 200


def test_local_provider_and_malformed_output_fallback(owner, monkeypatch):
    class Server(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.headers["Authorization"] == "Bearer test-dummy"
            assert self.path == "/v1/chat/completions" and body["model"] == "test-model"
            reply = json.dumps({"choices":[{"message":{"content":self.server.answer}}]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(reply)
    monkeypatch.setattr("socket.getfqdn", lambda *args: "localhost")
    with HTTPServer(("127.0.0.1",0),Server) as server:
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("OMNI_AI_PROVIDER","compatible")
            monkeypatch.setenv("OMNI_AI_KEY","test-dummy")
            monkeypatch.setenv("OMNI_AI_MODEL","test-model")
            monkeypatch.setenv("OMNI_AI_BASE_URL",f"http://127.0.0.1:{server.server_port}/v1")
            from utils.daily import run
            from omnikit.providers import complete
            unknown = owner.post("/api/tasks",json={"title":"Learn how chords fit together"}).json()
            assert unknown["category"] == "unclassified"
            server.answer = '{"target":"mental/Music","leaf":"Harmony","source":"title"}'
            result = run(complete,"test-model")
            assert result["classified"] == result["calls"] == 1
            assert run(complete,"test-model")["calls"] == 0
            owner.post("/api/tasks",json={"title":"Figure things out"})
            server.answer = "malformed"
            assert run(complete,"test-model")["errors"] == 1
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("title,category,path", [
    ("Do three sets of squats at the gym","physical",["Strength Training","Squats"]),
    ("Study algorithms","mental",["Computer Science","Algorithms"]),
    ("Going to the Gym","physical",["Movement"]),
    ("Practice Hiragana Alphabet","mental",["Languages","Japanese","Hiragana"]),
    ("Practice writing katakana","mental",["Languages","Japanese","Katakana"]),
    ("Review hiragana and katakana","mental",["Languages","Japanese"]),
    ("Practice Japanese","mental",["Languages","Japanese"]),
    ("Practice French and Spanish","mental",["Languages"]),
    ("Pay rent","financial",["Bills and Obligations"]),
    ("Catch up with a friend","social",["Friendships"]),
    ("Prepare for tomorrow","unclassified",[]),
])
def test_catalog_capture(owner,title,category,path):
    row = owner.post("/api/tasks",json={"title":title}).json()
    assert row["category"] == category
    assert row["classification"]["path"] == path
    node = SoulTreeView.load_default().find_by_path(category, path) if path else None
    assert row["classification"]["node_id"] == (node.id if node else None)


def test_refine_old_languages_link_after_base_moved(owner,clean_db):
    from utils.daily import run, tag_paths
    task = owner.post("/api/tasks",json={
        "title":"Practice a language"
    }).json()
    base = task["classification"]["tag_id"]
    new_parent = clean_db.query("insert into tags(name,category) values ('Skills','mental') returning id")[0]["id"]
    governance.move(base,new_parent)
    clean_db.query("""update tasks set title='Practice Hiragana Alphabet',
        classification=classification || '{"catalog_revision":1,"input_title":"Practice Hiragana Alphabet"}'
        where id=%s""",(task["id"],))
    assert run()["classified"] == 1
    leaf = clean_db.query("select tag_id from task_tags where task_id=%s",(task["id"],))[0]["tag_id"]
    assert next(t["path"] for t in tag_paths() if t["id"] == leaf) == ["Skills","Languages","Japanese","Hiragana"]
    again = owner.post("/api/tasks",json={"title":"Practice ひらがな"}).json()
    assert again["classification"]["tag_id"] == leaf
    assert run()["classified"] == 0


def test_provider_selects_deep_catalog_path(owner,clean_db,monkeypatch):
    # The provider pipeline itself: Soul Tree routing would settle this task at capture.
    monkeypatch.setenv("ATMA_CLASSIFIER","catalog")
    from utils.daily import run, tag_paths
    task = owner.post("/api/tasks",json={"title":"Review flashcards for Japanese characters of Chinese origin"}).json()
    path = ["Languages","Japanese","Kanji"]
    def choose(messages):
        assert "mental/Languages/Japanese/Kanji" in json.loads(messages[-1]["content"])["catalog"]
        return json.dumps({"target":"mental/Languages/Japanese/Kanji","source":"title"})
    assert run(choose,"test-model")["classified"] == 1
    tag = clean_db.query("select tag_id from task_tags where task_id=%s",(task["id"],))[0]["tag_id"]
    assert next(t["path"] for t in tag_paths() if t["id"] == tag) == path


def test_old_fallback_and_changed_title(owner,clean_db):
    from utils.daily import run
    task = owner.post("/api/tasks",json={"title":"Read a book"}).json()
    tid = task["id"]
    clean_db.query("""update tasks set title='Lift weights', classification=
        jsonb_build_object('policy_version',1,'method','default','tag_id',%s::int) where id=%s""",
        (task["classification"]["tag_id"],tid))
    assert run()["classified"] == 1
    assert clean_db.query("select category from tasks where id=%s",(tid,))[0]["category"] == "physical"
    clean_db.query("update tasks set title='Pay rent' where id=%s",(tid,))
    assert run()["classified"] == 1
    assert clean_db.query("select category from tasks where id=%s",(tid,))[0]["category"] == "financial"


def test_model_budget_and_manual_links(owner,clean_db):
    from utils.daily import run
    for title in ("Prepare tomorrow","Think ahead","Try something new"):
        owner.post("/api/tasks",json={"title":title})
    answer = lambda _: '{"target":"social/Community and Volunteering","source":"title"}'
    assert run(answer,"example",1)["calls"] == 1
    assert run(answer,"example",1)["classified"] == 1
    unmatched = clean_db.query("select id from tasks where category='unclassified'")[0]["id"]
    tag = clean_db.query("select id from tags limit 1")[0]["id"]
    clean_db.query("insert into task_tags(task_id,tag_id) values (%s,%s)",(unmatched,tag))
    result = run(answer,"example",1)
    assert result["skipped"] == 1 and result["calls"] == 0
    assert clean_db.query("select tag_id from task_tags where task_id=%s",(unmatched,)) == [{"tag_id":tag}]


def test_endpoint_credentials_are_bound_to_destination(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    import classifier
    monkeypatch.setattr(classifier,"CONFIG",tmp_path/"settings")
    monkeypatch.setattr(classifier,"REPORT",tmp_path/"report")
    settings = dict(classifier.DEFAULT,mode="compatible",model="example",key="test-only")
    classifier.configure(settings)
    assert classifier.CONFIG.stat().st_mode & 0o777 == 0o600
    assert classifier.public()["hasKey"] and "key" not in classifier.public()
    classifier.configure(dict(settings,key="",model="cheaper-model"))
    assert classifier.config()["key"] == "test-only"
    classifier.configure(dict(settings,key="",endpoint="https://models.example/v1"))
    assert not classifier.public()["hasKey"]
    with pytest.raises(ValueError):
        classifier.configure(dict(settings,endpoint="http://models.example/v1"))


def test_existing_catalog_id_reused(owner,clean_db):
    from utils.daily import run
    known = owner.post("/api/tasks",json={"title":"Practice guitar"}).json()
    task = owner.post("/api/tasks",json={"title":"Rehearse the new arrangement"}).json()
    assert task["category"] == "unclassified"
    tag = known["classification"]["tag_id"]
    assert run(lambda _:json.dumps({"target":f"tag:{tag}","source":"title"}),"model")["classified"] == 1
    assert clean_db.query("select tag_id from task_tags where task_id=%s",(task["id"],)) == [{"tag_id":tag}]


@pytest.mark.parametrize("title,description", [
    ("Meet my sister at the gym to reconnect", None),
    ("Don't practice Hiragana Alphabet", None),
    ("Book it", None),
    ("Going to the gym", "Only to pick up my brother after his workout"),
    ("Pay rent?", None),
])
def test_incidental_words_do_not_assign_tags(owner, clean_db, title, description):
    task = owner.post("/api/tasks", json={"title": title, "description": description}).json()
    assert task["classification"]["method"] == "pending"
    assert task["category"] == "unclassified"
    assert not clean_db.query("select id from tags")


def test_cancelling_a_gym_membership_is_money_not_exercise(owner, clean_db):
    task = owner.post("/api/tasks", json={"title": "Cancel the gym membership"}).json()
    assert task["category"] == "financial"
    assert task["classification"]["path"][-1] == "Subscription and Cost Audits"


def test_unclear_intent_waits_for_context_then_routes_once(owner, clean_db):
    from utils.daily import run
    task = owner.post("/api/tasks", json={"title": "Sort out the gym thing"}).json()
    answer = lambda _: '{"target":null}'
    assert run(answer)["pending"] == 1
    assert run(answer)["calls"] == 0
    assert not clean_db.query("select id from tags")
    context = "I want to reconnect with my sister after her class"
    clean_db.query("update tasks set description=%s where id=%s", (context, task["id"]))
    def decide(messages):
        payload = json.loads(messages[-1]["content"])
        assert payload["title"] == task["title"] and payload["description"] == context
        return json.dumps({"target":"social/Family","source":"description"})
    assert run(decide, "local-test")["classified"] == 1
    assert run(decide)["calls"] == 0
    row = clean_db.query("select category,classification from tasks where id=%s", (task["id"],))[0]
    assert row["category"] == "social"
    assert row["classification"]["evidence_source"] == "description"
    assert row["classification"]["input_description"] == context
    assert row["classification"]["model"] == "local-test"


def test_missing_evidence_source_keeps_task_pending(owner, clean_db):
    from utils.daily import run
    owner.post("/api/tasks", json={"title":"Sort out the gym thing"})
    answer = lambda _: '{"target":"physical/Movement","source":"description"}'
    assert run(answer)["errors"] == 1
    assert not clean_db.query("select id from tags")


def test_revisits_legacy_incidental_match(owner, clean_db):
    from utils.daily import run
    task = owner.post("/api/tasks", json={"title":"Going to the gym"}).json()
    title = "Meet my sister at the gym to reconnect"
    clean_db.query("""update tasks set title=%s,
        classification=classification || jsonb_build_object('catalog_revision',2,'input_title',%s::text)
        where id=%s""", (title, title, task["id"]))
    assert run()["pending"] == 1
    assert clean_db.query("select category from tasks where id=%s", (task["id"],))[0]["category"] == "unclassified"
    assert not clean_db.query("select tag_id from task_tags where task_id=%s", (task["id"],))


def test_edit_during_model_call_discards_stale_decision(owner, clean_db):
    from utils.daily import run
    task = owner.post("/api/tasks", json={"title":"Meet my sister at the gym to reconnect"}).json()
    def decide(_):
        clean_db.query("update tasks set title='Practice Japanese' where id=%s", (task["id"],))
        return '{"target":"social/Relationships","source":"title"}'
    assert run(decide)["skipped"] == 1
    assert not clean_db.query("select id from tags")
    assert run()["classified"] == 1
    row = clean_db.query("select classification from tasks where id=%s", (task["id"],))[0]
    assert row["classification"]["path"] == ["Languages","Japanese"]


def test_daily_respects_atma_owner_id(clean_db, monkeypatch):
    from utils.daily import run
    clean_db.query("insert into users (id, name, user_type) values (7, 'Owner7', 'human')")
    monkeypatch.setenv("ATMA_OWNER_ID", "7")

    owner_task = governance.create(TaskCreate(title="Learn how chords fit together"), 7, 7)
    unassigned_task = governance.create(TaskCreate(title="Explore counterpoint"), None, 7)
    other_task = governance.create(TaskCreate(title="Sort out unrelated note"), 1, 1)

    answer = lambda _: '{"target":"mental/Music","source":"title"}'
    stats = run(answer, "test-model")
    assert stats["classified"] == 2 and stats["calls"] == 2

    rows = {r["id"]: r for r in clean_db.query("select id, category, classification from tasks")}
    assert rows[owner_task["id"]]["category"] == "mental"
    assert rows[unassigned_task["id"]]["category"] == "mental"
    assert rows[other_task["id"]]["category"] == "unclassified"
    assert rows[other_task["id"]]["classification"]["method"] == "pending"


def test_daily_records_relink_history(owner, clean_db):
    from utils.daily import run

    task = owner.post("/api/tasks", json={"title": "Practice Hiragana Alphabet"}).json()
    old_tag = clean_db.query("select tag_id from task_tags where task_id=%s", (task["id"],))[0]["tag_id"]
    assert not clean_db.query("select id from classification_feedback where task_id=%s", (task["id"],))

    # A title edit changes the catalog node; the job's relink becomes history.
    clean_db.query("update tasks set title=%s where id=%s", ("Practice writing katakana", task["id"]))
    assert run()["classified"] == 1

    new_tag = clean_db.query("select tag_id from task_tags where task_id=%s", (task["id"],))[0]["tag_id"]
    assert new_tag != old_tag
    change, = clean_db.query(
        "select kind,actor,source,corrected_paths,previous_paths,predicted "
        "from classification_feedback where task_id=%s", (task["id"],))
    assert change["kind"] == "resuggest"
    assert change["actor"] == "daily" and change["source"] == "daily"
    assert [part["path"] for part in change["corrected_paths"]] == [["Languages", "Japanese", "Katakana"]]
    assert [part["path"] for part in change["previous_paths"]] == [["Languages", "Japanese", "Hiragana"]]
    assert change["predicted"]["method"] == "catalog"

    # Running the pass again changes nothing and adds no second history row.
    run()
    assert len(clean_db.query("select id from classification_feedback where task_id=%s", (task["id"],))) == 1


def test_daily_rewrites_without_relinking_record_no_history(owner, clean_db):
    from utils.daily import run

    task = owner.post("/api/tasks", json={"title": "Practice Hiragana Alphabet"}).json()
    clean_db.query("update tasks set classification = classification || '{\"method\":\"pending\"}' where id=%s",
                   (task["id"],))
    run()
    assert not clean_db.query("select id from classification_feedback where task_id=%s", (task["id"],))


def test_local_seed_owner_uses_explicit_atma_owner_id(clean_db, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import local

    clean_db.query("truncate table users restart identity cascade")
    clean_db.query("select setval(pg_get_serial_sequence('users', 'id'), 15, true)")

    monkeypatch.setenv("ATMA_OWNER_ID", "7")
    with clean_db.cursor() as cur:
        cur.execute(local.seed_owner_sql())
        cur.execute(local.seed_owner_sql())  # idempotent on re-run
    users = clean_db.query("select id, name from users order by id")
    assert users == [{"id": 7, "name": "Me"}]

    next_user = clean_db.query("insert into users (name) values ('Helper') returning id")[0]["id"]
    assert next_user > 7

    # Sequence advanced past 1 still seeds explicit default id=1 when ATMA_OWNER_ID is unset.
    clean_db.query("truncate table users restart identity cascade")
    clean_db.query("select setval(pg_get_serial_sequence('users', 'id'), 15, true)")
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    with clean_db.cursor() as cur:
        cur.execute(local.seed_owner_sql())
    assert clean_db.query("select id, name from users order by id") == [{"id": 1, "name": "Me"}]


def test_desktop_operation_uses_atma_owner_id(clean_db, monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import desktop
    import local

    monkeypatch.setenv("ATMA_OWNER_ID", "7")
    clean_db.query("insert into users (id, name, user_type) values (7, 'Owner7', 'human')")

    other_task = governance.create(TaskCreate(title="Practice Japanese"), 1, 1)

    monkeypatch.setattr(desktop, "SETTINGS", tmp_path / "desktop-settings.json")
    monkeypatch.setattr(desktop, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(desktop, "preflight", lambda: (None, tmp_path))
    monkeypatch.setattr(desktop, "runtime_env", lambda: {})
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(desktop.classifier, "public", lambda: {"mode": "static", "report": {"state": "idle"}})

    added = desktop.operation("add", {"title": "Practice Hiragana Alphabet"})
    visible_ids = [t["id"] for t in added["tasks"]]
    assert other_task["id"] not in visible_ids
    assert len(visible_ids) == 1
    created_id = visible_ids[0]

    row = clean_db.query("select assigned_to, created_by from tasks where id=%s", (created_id,))[0]
    assert row == {"assigned_to": 7, "created_by": 7}

    edited = desktop.operation("edit", {"id": created_id, "title": "Practice Japanese"})
    assert edited["tasks"][0]["title"] == "Practice Japanese"

    with pytest.raises(ValueError, match="no longer active"):
        desktop.operation("archive", {"id": other_task["id"]})

    completed = desktop.operation("complete", {"id": created_id})
    assert completed["tasks"][0]["points"] > 0

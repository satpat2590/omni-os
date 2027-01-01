"""REST parity for app clients (OMNI-113): every MCP tool has a REST twin with the same permissions and
receipts, the bridge publishes an OpenAPI 3.1 document that matches what it serves, and CORS lets
only the origins it is told about call it from a browser."""
import asyncio
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate as validate_openapi

from utils import connections

MCP = Path(__file__).resolve().parents[2] / "mcp"
BASE = "http://127.0.0.1:8765"

# The contract clients rely on: each MCP tool and its REST twin. The bridge builds both from one
# registry row, so this is only here to catch a tool that is renamed, moved or dropped by accident.
TWINS = {
    "atma_whoami": ("GET", "/api/whoami"),
    "atma_list_active_tasks": ("GET", "/api/tasks"),
    "atma_calendar": ("GET", "/api/calendar"),
    "atma_list_tags": ("GET", "/api/tags"),
    "atma_get_task": ("GET", "/api/tasks/{task_id}"),
    "atma_list_completed_tasks": ("GET", "/api/completions"),
    "atma_preview_task": ("GET", "/api/preview"),
    "atma_create_task": ("POST", "/api/tasks"),
    "atma_update_task": ("PATCH", "/api/tasks/{task_id}"),
    "atma_archive_task": ("POST", "/api/tasks/{task_id}/archive"),
    "atma_reclassify_task": ("POST", "/api/tasks/{task_id}/classification"),
    "atma_complete_task": ("POST", "/api/tasks/{task_id}/complete"),
    "atma_wait_for_progress": ("GET", "/api/progress"),
    "atma_confirm_completion": ("POST", "/api/completions/{completion_id}/confirm"),
    "atma_log_external_action": ("POST", "/api/external-actions"),
    "atma_list_external_actions": ("GET", "/api/external-actions"),
    "atma_list_plugins": ("GET", "/api/plugins"),
    "atma_list_plugin_records": ("GET", "/api/plugins/{plugin_id}/records"),
    "atma_list_exams": ("GET", "/api/exams"),
    "atma_list_mastery": ("GET", "/api/mastery"),
    "atma_get_mastery_node": ("GET", "/api/mastery/node"),
    "atma_ingest_mastery_evidence": ("POST", "/api/mastery/evidence"),
    "atma_placement_status": ("GET", "/api/mastery/placement"),
    "atma_promote_agent_quiz": ("POST", "/api/mastery/agent-quizzes/promotions/{promotion_id}"),
    "atma_list_dokim_providers": ("GET", "/api/dokim/providers"),
    "atma_list_assessments": ("GET", "/api/completions/{completion_id}/assessments"),
    "atma_set_task_verification": ("PUT", "/api/tasks/{task_id}/verification"),
    "atma_run_dokim_check": ("POST", "/api/dokim/run"),
    "atma_get_skill_tree": ("GET", "/api/skill-tree"),
    "atma_get_skill_tree_node": ("GET", "/api/skill-tree/nodes/{tag_id}"),
    "atma_get_skill_tree_category": ("GET", "/api/skill-tree/categories/{category}"),
    "board_list": ("GET", "/api/board"),
    "board_show": ("GET", "/api/board/{card_id}"),
    "board_add": ("POST", "/api/board"),
    "board_comment": ("POST", "/api/board/{card_id}/comments"),
}


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def connect(bridge, env=None):
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server, env or {})),
                               base_url=BASE)
    return server, client


def auth(credential, key=None):
    headers = {"Authorization": f"Bearer {credential}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def conforms(document, name, value):
    """Validate a live response against the document's own component schema."""
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=str)
    assert not errors, (name, [e.message for e in errors[:3]])


# ---------------------------------------------------------------- parity

@pytest.mark.asyncio
async def test_every_mcp_tool_has_a_rest_twin(bridge):
    server = bridge.build_server()
    tools = {tool.name for tool in await server.list_tools()}
    assert set(TWINS) <= tools
    rows = {op.tool: (op.method, op.document_path) for op in bridge.operations() if op.tool}
    assert set(rows) == tools and {name: rows[name] for name in TWINS} == TWINS
    served = {(method, route.path.replace(":int", "").replace(":path", "")) for route in bridge.rest_routes()
              for method in route.methods if method != "HEAD"}
    document = bridge.openapi_document()
    for method, path in rows.values():
        assert (method, path) in served
        assert method.lower() in document["paths"][path]
    # and the document describes exactly what is routed
    described = {(method.upper(), path) for path, item in document["paths"].items()
                 for method in item if method != "parameters"}
    assert described == served


@pytest.mark.asyncio
async def test_reads(clean_db, bridge):
    tag = clean_db.query("insert into tags(name, category) values ('Languages', 'mental') returning id")[0]["id"]
    clean_db.query("insert into tags(name, category, parent_tag_id) values ('Japanese', 'mental', %s)", (tag,))
    _, read = connections.issue("observer", ["read"])
    _, writer = connections.issue("desk", ["manage", "check_in", "log_external"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        assert (await http.get("/api/tags")).status_code == 401
        tags = await http.get("/api/tags", headers=auth(read))
        assert tags.status_code == 200
        assert [t["path"] for t in tags.json()] == [["Languages"], ["Languages", "Japanese"]]

        made = (await http.post("/api/tasks", json={"title": "Practice Hiragana", "kind": "task"},
                                headers=auth(writer))).json()
        one = await http.get(f"/api/tasks/{made['id']}", headers=auth(read))
        assert one.status_code == 200 and one.json()["title"] == "Practice Hiragana"
        assert (await http.get("/api/tasks/999999", headers=auth(read))).status_code == 404
        other = clean_db.query("insert into users(name) values ('other') returning id")[0]["id"]
        private = clean_db.query("insert into tasks(title, assigned_to) values ('private', %s) returning id",
                                 (other,))[0]["id"]
        assert (await http.get(f"/api/tasks/{private}", headers=auth(read))).status_code == 404

        for notes in ("first", "second", "third"):     # a one-off task completes once, so one each
            task = (await http.post("/api/tasks", json={"title": f"Read chapter {notes}", "kind": "task"},
                                    headers=auth(writer))).json()
            done = await http.post(f"/api/tasks/{task['id']}/complete", json={"notes": notes},
                                   headers=auth(writer))
            assert done.status_code == 200, done.text
        history = await http.get("/api/completions", headers=auth(read))
        assert [c["notes"] for c in history.json()] == ["third", "second", "first"]
        page = await http.get("/api/completions", params={"limit": 1, "offset": 1}, headers=auth(read))
        assert [c["notes"] for c in page.json()] == ["second"]
        assert page.json()[0]["source"] == "rest"
        for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": "many"}):
            refused = await http.get("/api/completions", params=bad, headers=auth(read))
            assert refused.status_code == 422 and refused.json()["detail"]


@pytest.mark.asyncio
async def test_update_follows_task_fields(clean_db, bridge):
    _, read = connections.issue("observer", ["read"])
    _, writer = connections.issue("desk", ["manage"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        task = (await http.post("/api/tasks", json={"title": "Practice scales", "kind": "task",
                                                    "description": "C major"},
                                headers=auth(writer))).json()
        path = f"/api/tasks/{task['id']}"
        assert (await http.patch(path, json={"title": "x"}, headers=auth(read))).status_code == 403

        renamed = await http.patch(path, json={"title": "Practice arpeggios"}, headers=auth(writer, "u1"))
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["title"] == "Practice arpeggios"
        assert renamed.json()["description"] == "C major"            # omitted fields stay
        again = await http.patch(path, json={"title": "Practice arpeggios"}, headers=auth(writer, "u1"))
        assert again.json() == renamed.json()
        reused = await http.patch(path, json={"title": "Something else"}, headers=auth(writer, "u1"))
        assert reused.status_code == 400 and "already used" in reused.json()["error"]

        routine = await http.patch(path, json={"routine": {"kind": "weekly", "count": 3, "timezone": "UTC"}},
                                   headers=auth(writer))
        assert routine.json()["routine"]["count"] == 3
        cleared = await http.patch(path, json={"routine": None, "description": None}, headers=auth(writer))
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["routine"] is None and cleared.json()["description"] is None

        errand = await http.patch(path, json={"kind": "errand", "request_id": "body-key"}, headers=auth(writer))
        assert errand.json()["kind"] == "errand"
        receipts = clean_db.query("select request_id from atma_request_receipts where request_id = 'body-key'")
        assert len(receipts) == 1

        assert (await http.patch(path, json={}, headers=auth(writer))).status_code == 400
        assert (await http.patch(path, json={"title": "   "}, headers=auth(writer))).status_code == 400
        assert (await http.patch(path, json={"title": ""}, headers=auth(writer))).status_code == 422
        assert (await http.patch(path, json={"owner": 2}, headers=auth(writer))).status_code == 422
        assert (await http.patch(path, json={"kind": "auto"}, headers=auth(writer))).status_code == 422
        assert (await http.patch(path, content=b"[]", headers=auth(writer))).status_code == 400
        assert (await http.patch("/api/tasks/999999", json={"title": "x"}, headers=auth(writer))).status_code == 404


@pytest.mark.asyncio
async def test_archive_keeps_history(clean_db, bridge):
    _, read = connections.issue("observer", ["read"])
    _, writer = connections.issue("desk", ["manage", "check_in", "log_external"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        task = (await http.post("/api/tasks", json={"title": "Read a chapter", "kind": "routine",
                                                    "routine": {"kind": "weekly", "count": 3, "timezone": "UTC"}},
                                headers=auth(writer))).json()
        await http.post(f"/api/tasks/{task['id']}/complete", headers=auth(writer))
        path = f"/api/tasks/{task['id']}/archive"
        assert (await http.post(path, headers=auth(read))).status_code == 403
        archived = await http.post(path, headers=auth(writer, "a1"))
        assert archived.status_code == 200, archived.text
        assert archived.json()["is_active"] is False
        assert (await http.post(path, headers=auth(writer, "a1"))).json() == archived.json()   # a retry
        assert (await http.post(path, headers=auth(writer, "a2"))).status_code == 404          # already gone
        assert (await http.get("/api/tasks", headers=auth(read))).json() == []
        kept = await http.get(f"/api/tasks/{task['id']}", headers=auth(read))
        assert kept.status_code == 200 and kept.json()["is_active"] is False
        assert len((await http.get("/api/completions", headers=auth(read))).json()) == 1
        assert (await http.post(path, json={"request_id": ""}, headers=auth(writer))).status_code == 422


@pytest.mark.asyncio
async def test_rest_and_mcp_share_receipts(clean_db, bridge):
    _, writer = connections.issue("desk", ["manage"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        async def tool(name, args):
            r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                              "params": {"name": name, "arguments": args}},
                                headers={"Accept": "application/json, text/event-stream", **auth(writer)})
            result = r.json()["result"]
            assert not result["isError"], result
            return result["structuredContent"]
        task = await tool("atma_create_task", {"request_id": "c1", "title": "Stretch", "kind": "task"})
        by_mcp = await tool("atma_update_task", {"request_id": "same", "task_id": task["id"],
                                                 "changes": {"title": "Stretch for ten minutes"}})
        by_rest = await http.patch(f"/api/tasks/{task['id']}", json={"title": "Stretch for ten minutes"},
                                   headers=auth(writer, "same"))
        assert by_rest.status_code == 200 and by_rest.json() == by_mcp
        archived = await http.post(f"/api/tasks/{task['id']}/archive", headers=auth(writer, "arch"))
        assert await tool("atma_archive_task", {"request_id": "arch", "task_id": task["id"]}) == archived.json()


@pytest.mark.asyncio
async def test_reclassify_request_id_contract_parity(clean_db, bridge):
    _, writer = connections.issue("desk", ["manage"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        listed = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                                 headers={"Accept": "application/json, text/event-stream", **auth(writer)})
        tools = {t["name"]: t for t in listed.json()["result"]["tools"]}
        reclassify_schema = tools["atma_reclassify_task"]["inputSchema"]
        assert "request_id" not in reclassify_schema.get("required", [])
        assert "request_id" in reclassify_schema["properties"]

        async def call_mcp(args):
            r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                              "params": {"name": "atma_reclassify_task", "arguments": args}},
                                headers={"Accept": "application/json, text/event-stream", **auth(writer)})
            return r.json()["result"]

        task = (await http.post("/api/tasks", json={"title": "Practice scales", "kind": "task"},
                                headers=auth(writer))).json()
        tag_a = clean_db.query("INSERT INTO tags(name, category) VALUES ('Music', 'mental') RETURNING id")[0]["id"]
        tag_b = clean_db.query("INSERT INTO tags(name, category) VALUES ('Fitness', 'physical') RETURNING id")[0]["id"]

        # 1. Both REST and MCP succeed without a request_id.
        rest_no_key = await http.post(f"/api/tasks/{task['id']}/classification",
                                      json={"action": "set", "tag_id": tag_a}, headers=auth(writer))
        assert rest_no_key.status_code == 200 and rest_no_key.json()["classification"]["tag_id"] == tag_a

        mcp_no_key = await call_mcp({"task_id": task["id"], "action": "set", "tag_id": tag_b})
        assert not mcp_no_key["isError"], mcp_no_key
        assert mcp_no_key["structuredContent"]["classification"]["tag_id"] == tag_b

        # 2. With a stable request_id, retries return the original result across REST and MCP,
        #    and reusing the same key with different arguments fails on both surfaces.
        mcp_keyed = await call_mcp({"task_id": task["id"], "action": "set", "tag_id": tag_a, "request_id": "rec-1"})
        assert not mcp_keyed["isError"], mcp_keyed
        mcp_retry = await call_mcp({"task_id": task["id"], "action": "set", "tag_id": tag_a, "request_id": "rec-1"})
        assert not mcp_retry["isError"] and mcp_retry["structuredContent"] == mcp_keyed["structuredContent"]
        rest_retry = await http.post(f"/api/tasks/{task['id']}/classification",
                                     json={"action": "set", "tag_id": tag_a}, headers=auth(writer, "rec-1"))
        assert rest_retry.status_code == 200 and rest_retry.json() == mcp_keyed["structuredContent"]

        mcp_conflict = await call_mcp({"task_id": task["id"], "action": "clear", "request_id": "rec-1"})
        assert mcp_conflict["isError"]
        rest_conflict = await http.post(f"/api/tasks/{task['id']}/classification",
                                        json={"action": "clear"}, headers=auth(writer, "rec-1"))
        assert rest_conflict.status_code == 400 and "already used" in rest_conflict.json()["error"]


@pytest.mark.asyncio
async def test_progress_long_poll(clean_db, bridge):
    _, read = connections.issue("observer", ["read"])
    _, writer = connections.issue("desk", ["manage"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        assert (await http.get("/api/progress")).status_code == 401
        snapshot = await http.get("/api/progress", headers=auth(read))
        assert snapshot.status_code == 200
        first = snapshot.json()
        assert first["changed"] is True and first["tasks"] == []
        idle = await http.get("/api/progress", params={"after": first["revision"], "seconds": 0},
                              headers=auth(read))
        assert idle.json() == {"revision": first["revision"], "changed": False}

        waiting = asyncio.create_task(http.get("/api/progress", params={"after": first["revision"], "seconds": 10},
                                               headers=auth(read)))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        await http.post("/api/tasks", json={"title": "Practice Hiragana", "kind": "task"}, headers=auth(writer))
        woke = (await asyncio.wait_for(waiting, 10)).json()
        assert woke["changed"] is True and woke["revision"] > first["revision"]
        assert [t["title"] for t in woke["tasks"]] == ["Practice Hiragana"]

        for bad in ({"seconds": 26}, {"seconds": -1}, {"after": -1}, {"after": "soon"}):
            assert (await http.get("/api/progress", params=bad, headers=auth(read))).status_code == 422


# ---------------------------------------------------------------- the OpenAPI document

@pytest.mark.asyncio
async def test_openapi_document_is_public_valid_and_true(clean_db, bridge):
    tag = clean_db.query("insert into tags(name, category) values ('Music', 'mental') returning id")[0]["id"]
    _, writer = connections.issue("desk", ["manage", "check_in", "log_external"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        served = await http.get("/api/openapi.json")             # no credential: clients fetch it to build
        assert served.status_code == 200
        document = served.json()
        validate_openapi(document)
        assert document["openapi"] == "3.1.0" and document["servers"] == [{"url": BASE}]
        assert (await http.get("/.well-known/atma")).json()["openapi_url"] == BASE + "/api/openapi.json"
        assert set(document["paths"]["/api/pair"]["post"]["security"]) == set()

        # what the bridge returns matches what the document promises
        h = auth(writer)
        conforms(document, "Identity", (await http.get("/api/whoami", headers=h)).json())
        task = (await http.post("/api/tasks", json={"title": "Practice scales", "tag_id": tag,
                                                    "routine": {"kind": "weekly", "count": 3, "timezone": "UTC"}}, headers=h)).json()
        conforms(document, "Task", task)
        for listed in (await http.get("/api/tasks", headers=h)).json():
            conforms(document, "Task", listed)
        conforms(document, "Task", (await http.get(f"/api/tasks/{task['id']}", headers=h)).json())
        conforms(document, "Task", (await http.patch(f"/api/tasks/{task['id']}", json={"title": "Scales"},
                                                     headers=h)).json())
        done = (await http.post(f"/api/tasks/{task['id']}/complete", json={"notes": "15 min", "quality": 4},
                                headers=h)).json()
        conforms(document, "CheckInResult", done)
        for completion in (await http.get("/api/completions", headers=h)).json():
            conforms(document, "Completion", completion)
        for tag_row in (await http.get("/api/tags", headers=h)).json():
            conforms(document, "Tag", tag_row)
        conforms(document, "Preview", (await http.get("/api/preview", params={"title": "Run daily"}, headers=h)).json())
        conforms(document, "Progress", (await http.get("/api/progress", headers=h)).json())
        conforms(document, "Task", (await http.post(f"/api/tasks/{task['id']}/archive", headers=h)).json())
        ext = (await http.post("/api/external-actions", json={
            "service": "calendar", "action": "create_event", "summary": "Booked dentist visit",
            "gap_category": "scheduling", "payload": {"duration_min": 30},
        }, headers=h)).json()
        conforms(document, "ExternalAction", ext)
        for ext_row in (await http.get("/api/external-actions", headers=h)).json():
            conforms(document, "ExternalAction", ext_row)
        for prov in (await http.get("/api/dokim/providers", headers=h)).json():
            conforms(document, "DokimProvider", prov)
        for assess_row in (await http.get(f"/api/completions/{done['completion_id']}/assessments", headers=h)).json():
            conforms(document, "DokimAssessment", assess_row)
        conforms(document, "DokimRunResult", (await http.post("/api/dokim/run", json={"proactive": False}, headers=h)).json())
        conforms(document, "SkillTree", (await http.get("/api/skill-tree", headers=h)).json())
        conforms(document, "SkillTreeNodeDetail", (await http.get(f"/api/skill-tree/nodes/{tag}", headers=h)).json())
        conforms(document, "SkillTreeNodeDetail", (await http.get("/api/skill-tree/categories/mental", headers=h)).json())
        conforms(document, "Error", (await http.get("/api/tasks/999999", headers=h)).json())
        conforms(document, "Discovery", (await http.get("/.well-known/atma")).json())


# ---------------------------------------------------------------- CORS

@pytest.mark.asyncio
async def test_cors_allows_loopback_and_listed_origins_only(clean_db, bridge):
    _, read = connections.issue("observer", ["read"])
    preflight = {"Access-Control-Request-Method": "PATCH",
                 "Access-Control-Request-Headers": "authorization, content-type, idempotency-key"}
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        dev = await http.options("/api/tasks/1", headers={"Origin": "http://localhost:5173", **preflight})
        assert dev.status_code == 200
        assert dev.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert "PATCH" in dev.headers["access-control-allow-methods"]
        assert "idempotency-key" in dev.headers["access-control-allow-headers"].lower()
        app_origin = {"Origin": "https://app.example.test"}
        refused = await http.options("/api/tasks/1", headers={**app_origin, **preflight})
        assert refused.status_code == 400 and "access-control-allow-origin" not in refused.headers
        plain = await http.get("/api/tasks", headers={**app_origin, **auth(read)})
        assert "access-control-allow-origin" not in plain.headers
        for lookalike in ("http://localhost.example.test", "http://127.0.0.1.example.test:80"):
            r = await http.options("/api/tasks", headers={"Origin": lookalike, **preflight})
            assert "access-control-allow-origin" not in r.headers

    server, client = connect(bridge, {"ATMA_CORS_ORIGINS": "https://app.example.test, tauri://localhost"})
    async with server.session_manager.run(), client as http:
        for origin in ("https://app.example.test", "tauri://localhost"):
            ok = await http.options("/api/tasks", headers={"Origin": origin, **preflight})
            assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == origin
        listed = await http.get("/api/tasks", headers={"Origin": "https://app.example.test", **auth(read)})
        assert listed.status_code == 200
        assert listed.headers["access-control-allow-origin"] == "https://app.example.test"
        denied = await http.get("/api/tasks", headers={"Origin": "https://app.example.test"})
        assert denied.status_code == 401                      # the browser can read why
        assert denied.headers["access-control-allow-origin"] == "https://app.example.test"
        assert "access-control-allow-credentials" not in listed.headers   # bearer tokens, not cookies


def test_cors_origins_must_be_exact(bridge):
    assert bridge.cors_origins(None) == []
    assert bridge.cors_origins(" https://a.example.test/ ,http://b.example.test:8080") == [
        "https://a.example.test", "http://b.example.test:8080"]
    for bad in ("*", "https://*.example.test", "https://a.example.test/app", "ftp://a.example.test",
                "a.example.test", "https://user@a.example.test", "https://a.example.test?x=1"):
        with pytest.raises(ValueError):
            bridge.cors_origins(bad)


# ---------------------------------------------------------------- the registry

@pytest.mark.asyncio
async def test_one_row_makes_the_tool_the_route_and_the_document(clean_db, bridge, monkeypatch):
    """Adding an operation is one handler and one row."""
    from bridge_registry import Operation, QueryModel

    class EchoQuery(QueryModel):
        times: int = 1

    def echo(credential, task_id: int, times: int = 1, *, channel: str = "mcp") -> dict[str, object]:
        """Say it back."""
        connections.read_identity(credential)
        return {"task_id": task_id, "times": times, "channel": channel}

    row = Operation("echo", "GET", "/api/echo/{task_id:int}", echo, "Say it back", "read", "Task",
                    tool="atma_echo", query=EchoQuery, rest={"channel": "rest"})
    monkeypatch.setattr(bridge, "OPERATIONS", [*bridge.OPERATIONS, row])
    _, read = connections.issue("observer", ["read"])
    server, client = connect(bridge)
    async with server.session_manager.run(), client as http:
        answer = await http.get("/api/echo/7", params={"times": 2}, headers=auth(read))
        assert answer.json() == {"task_id": 7, "times": 2, "channel": "rest"}
        assert (await http.get("/api/echo/7", params={"loud": 1}, headers=auth(read))).status_code == 422
        called = await http.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "atma_echo", "arguments": {"task_id": 7}},
        }, headers={"Accept": "application/json, text/event-stream", **auth(read)})
        assert called.json()["result"]["structuredContent"] == {"task_id": 7, "times": 1, "channel": "mcp"}
    tool = next(t for t in await server.list_tools() if t.name == "atma_echo")
    assert tool.description == "Say it back." and set(tool.inputSchema["properties"]) == {"task_id", "times"}
    documented = bridge.openapi_document()["paths"]["/api/echo/{task_id}"]
    assert documented["get"]["operationId"] == "echo" and documented["get"]["parameters"][0]["name"] == "times"


def test_every_row_can_be_called_with_what_its_route_sends(bridge):
    """A handler parameter that no path, query, body or request ID fills would fail only when called."""
    import inspect

    for op in bridge.operations():
        if op.handler is None:
            assert op.endpoint, op.name
            continue
        sent = set(op.rest) | set(op.query.model_fields) | {
            part.split("}")[0] for part in op.document_path.split("{")[1:]}
        if op.body:
            sent |= {op.body_as} if op.body_as else set(op.body.model_fields) - {"request_id"}
        if op.retry:
            sent.add("request_id")
        _credential, *parameters = inspect.signature(op.handler).parameters.values()
        assert sent <= {p.name for p in parameters}, op.name
        assert {p.name for p in parameters if p.default is p.empty} <= sent, op.name


@pytest.mark.asyncio
async def test_dharma_calendar(clean_db, bridge):
    _, read = connections.issue("calendar reader", ["read"])
    _, writer = connections.issue("planner", ["manage", "check_in"])
    server, client = connect(bridge)
    path = "/api/calendar?start=2027-03-08&timezone=America%2FNew_York"
    async with server.session_manager.run(), client as http:
        assert (await http.get(path)).status_code == 401
        assert (await http.get(path + "&days=43", headers=auth(read))).status_code == 422
        assert (await http.get(path.replace("New_York", "Invalid"), headers=auth(read))).status_code == 400
        async def add(title, **fields):
            r = await http.post("/api/tasks", headers=auth(writer), json=dict(title=title, **fields))
            assert r.status_code == 201, r.text
            return r.json()["id"]

        called = await http.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "atma_create_task", "arguments": {
                "request_id": "parcel", "title": "Collect parcel", "kind": "errand", "scheduled_on": "2027-03-09"}},
        }, headers={"Accept": "application/json, text/event-stream", **auth(writer)})
        errand = called.json()["result"]["structuredContent"]["id"]
        await add("Read", kind="task", due_date="2027-03-11T01:00:00Z")
        await add("Unscheduled", kind="task")
        await add("Gym", kind="routine", routine=dict(kind="interval", count=1, timezone="America/New_York",
                                                       starts_on="2027-03-08", ends_on="2027-03-14"))
        await add("Practice", kind="routine", routine=dict(kind="weekly", count=3, starts_on="2027-03-08"))
        other = clean_db.query("insert into users(name) values ('other') returning id")[0]["id"]
        clean_db.query("insert into tasks(title, assigned_to, scheduled_on) values ('private', %s, '2027-03-09')",
                       (other,))
        result = await http.get(path, headers=auth(read))
        assert result.status_code == 200, result.text
        items = result.json()
        assert len(items) == 10
        for item in items:
            conforms(bridge.openapi_document(), "CalendarItem", item)
        assert [i["day"] for i in items if i["title"] == "Gym"] == [f"2027-03-{d:02}" for d in range(8, 15)]
        assert next(i for i in items if i["weekly"])["target"] == 3
        assert next(i for i in items if i["at"])["day"] == "2027-03-10"
        assert next(i for i in items if i["kind"] == "errand")["at"] is None
        assert not any(i["title"] == "Gym" for i in
                       (await http.get(path.replace("03-08", "03-15"), headers=auth(read))).json())
        edit = f"/api/tasks/{errand}"
        conflict = await http.patch(edit, headers=auth(writer), json={"due_date": "2027-03-09T09:00:00Z"})
        assert conflict.status_code == 400
        for _ in range(2):
            response = await http.patch(edit, headers=auth(writer, "move-parcel"), json={"scheduled_on":"2027-03-12"})
            assert response.status_code == 200, response.text
        done = await http.post(edit + "/complete", headers=auth(writer))
        assert done.json()["points_earned"] == 0
        item = next(i for i in (await http.get(path, headers=auth(read))).json() if i["task_id"] == errand)
        assert item["done"] == 1 and item["day"] == "2027-03-12"


@pytest.mark.asyncio
async def test_calendar_feed_link_opens_only_the_calendar(clean_db, bridge):
    from datetime import datetime, timezone
    from utils.data import TaskCreate
    from utils.governance import create
    _, owner = connections.issue("app", ["manage", "confirm"])
    _, writer = connections.issue("planner", ["manage"])
    today = datetime.now(timezone.utc).date()
    create(TaskCreate(title="Parcel", description="Private details", kind="errand", scheduled_on=today), 1, 1)
    server, client = connect(bridge)
    feeds = "/api/calendar/feeds"
    async with server.session_manager.run(), client as http:
        assert (await http.post(feeds, json={"name": "Phone"})).status_code == 401
        assert (await http.post(feeds, json={"name": "Phone"}, headers=auth(writer))).status_code == 403
        assert (await http.post(feeds, json={"name": ""}, headers=auth(owner))).status_code == 422
        made = await http.post(feeds, json={"name": "Phone"}, headers=auth(owner))
        assert made.status_code == 201 and made.headers["cache-control"] == "no-store"
        conforms(bridge.openapi_document(), "CalendarFeed", made.json())
        path = "/api/calendar.ics?" + made.json()["url"].partition("?")[2]
        feed = await http.get(path)
        assert feed.status_code == 200 and feed.headers["content-type"].startswith("text/calendar")
        assert "SUMMARY:Parcel" in feed.text and "Private details" not in feed.text
        # the link's key is not a credential for anything else, and other credentials are not feed keys
        key = path.partition("key=")[2]
        for other in ("/api/whoami", "/api/tasks", "/api/calendar?start=2027-01-04", "/mcp"):
            assert (await http.get(other, headers=auth(key))).status_code == 401
        assert (await http.get("/api/calendar.ics?key=" + owner)).status_code == 404
        assert (await http.get("/api/calendar.ics")).status_code == 404
        listed = (await http.get("/api/connections", headers=auth(owner))).json()
        row = next(c for c in listed if c["id"] == made.json()["id"])
        conforms(bridge.openapi_document(), "ConnectionSummary", row)
        assert row["name"] == "Calendar: Phone" and row["permissions"] == ["calendar_feed"]
        assert (await http.post(f"/api/connections/{row['id']}/revoke", headers=auth(owner))).status_code == 200
        assert (await http.get(path)).status_code == 404


def test_access_log_hides_feed_keys(bridge):
    import logging
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:1", "GET", "/api/calendar.ics?key=s3cret-_x", "1.1", 200), None)
    assert bridge.HideFeedKeys().filter(record)
    assert "s3cret" not in record.getMessage() and "/api/calendar.ics?key=…" in record.getMessage()

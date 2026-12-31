"""The bridge side of the Atma app (web/): owner confirmation of needs_owner completions, completion
history with Dokim's verdict, and serving the built app at /app/. CORS is covered in test_rest_parity."""
import os
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from psycopg2.extras import Json

from utils import connections, dokim

MCP = Path(__file__).resolve().parents[2] / "mcp"
# An agent's (or the app's) check-in without evidence waits for the owner under this policy.
POLICY = {"accept": ["owner", "agent"], "agent": {"sources": ["whoop"], "min_duration": 20}}


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def _task(db, title="Run 5k", verification=None):
    return db.query("""INSERT INTO tasks (title, category, priority, is_active, is_recurring, verification)
                       VALUES (%s, 'physical', 3, true, false, %s) RETURNING id""",
                    (title, Json(verification) if verification is not None else None))[0]["id"]


def _client(bridge, env=None):
    server = bridge.build_server()
    app = bridge.http_app(server, env=env or {})
    return server, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765")


def _conforms(bridge, name, value):
    """A live response agrees with the bridge's own OpenAPI component schema."""
    document = bridge.openapi_document()
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = [e.message for e in Draft202012Validator(schema).iter_errors(value)]
    assert not errors, (name, errors[:3])


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- confirm and history

def test_confirm_settles_a_needs_owner_completion_once(clean_db, bridge):
    tid = _task(clean_db, verification=POLICY)
    _, app = connections.issue("app", ["check_in", "confirm"])
    done = bridge.complete_task(app, "c-1", tid, "ran it", source="rest")
    assert done["credit_state"] == "unverified"
    cid = done["completion_id"]
    assert dokim.latest_assessment(cid)["verdict"] == "needs_owner"

    confirmed = bridge.confirm_completion(app, "k-1", cid)
    assert confirmed == {"completion_id": cid, "verdict": "accepted", "credit_state": "self_verified"}
    row = clean_db.query("SELECT credit_state FROM task_completions WHERE id=%s", (cid,))[0]
    assert row["credit_state"] == "self_verified"
    latest = dokim.latest_assessment(cid)
    assert latest["verdict"] == "accepted" and latest["actor"].startswith("connection:")
    # A retry (same request id) returns the receipt; a new request id is a no-op, not a second row.
    assert bridge.confirm_completion(app, "k-1", cid) == confirmed
    assert bridge.confirm_completion(app, "k-2", cid)["credit_state"] == "self_verified"
    assert clean_db.query("SELECT count(*) AS n FROM dokim_assessments WHERE completion_id=%s", (cid,))[0]["n"] == 2


def test_confirm_needs_the_permission_and_a_pending_completion(clean_db, bridge):
    tid = _task(clean_db, verification=POLICY)
    _, agent = connections.issue("agent", ["check_in"])
    cid = bridge.complete_task(agent, "c-1", tid, source="rest")["completion_id"]
    with pytest.raises(PermissionError):
        bridge.confirm_completion(agent, "k-1", cid)
    _, owner_app = connections.issue("app", ["confirm"])
    plain = _task(clean_db, title="Read")
    _, checker = connections.issue("checker", ["check_in"])
    other = bridge.complete_task(checker, "c-2", plain, source="rest")["completion_id"]
    with pytest.raises(dokim.NotPending):            # never assessed: nothing waits for the owner
        bridge.confirm_completion(owner_app, "k-2", other)
    with pytest.raises(LookupError):
        bridge.confirm_completion(owner_app, "k-3", 999999)


def test_confirm_is_a_known_permission():
    with pytest.raises(ValueError):
        connections._validate("x", ["admin"])
    connections._validate("x", ["confirm"])


@pytest.mark.asyncio
async def test_history_and_confirm_over_rest(clean_db, bridge):
    tid = _task(clean_db, verification=POLICY)
    _, app = connections.issue("app", ["check_in", "confirm"])
    _, reader = connections.issue("reader", [])
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        done = await http.post(f"/api/tasks/{tid}/complete", json={"notes": "felt good"},
                               headers={**_auth(app), "Idempotency-Key": "chk-1"})
        assert done.status_code == 200, done.text
        cid = done.json()["completion_id"]
        history = await http.get("/api/completions", headers=_auth(reader))
        assert history.status_code == 200
        [row] = history.json()
        assert row["id"] == cid and row["verdict"] == "needs_owner" and row["credit_state"] == "unverified"
        assert "no evidence" in row["rationale"]
        _conforms(bridge, "Completion", row)
        _conforms(bridge, "CheckInResult", done.json())

        refused = await http.post(f"/api/completions/{cid}/confirm", headers=_auth(reader))
        assert refused.status_code == 403
        ok = await http.post(f"/api/completions/{cid}/confirm", headers={**_auth(app), "Idempotency-Key": "cf-1"})
        assert ok.status_code == 200 and ok.json()["credit_state"] == "self_verified"
        _conforms(bridge, "Confirmation", ok.json())
        [row] = (await http.get("/api/completions", headers=_auth(reader))).json()
        assert row["verdict"] == "accepted" and row["credit_state"] == "self_verified"
        assert (await http.post("/api/completions/999999/confirm", headers=_auth(app))).status_code == 404

        plain = _task(clean_db, title="Read")
        other = (await http.post(f"/api/tasks/{plain}/complete", headers=_auth(app))).json()["completion_id"]
        assert (await http.post(f"/api/completions/{other}/confirm", headers=_auth(app))).status_code == 409


# ---------------------------------------------------------------- serving the built app

@pytest.mark.asyncio
async def test_the_bridge_serves_the_built_app(clean_db, bridge, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Atma</title>")
    (tmp_path / "sw.js").write_text("self.addEventListener('fetch', () => {})")
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)")
    server, client = _client(bridge, env={"ATMA_APP_DIR": str(tmp_path)})
    async with server.session_manager.run(), client as http:
        moved = await http.get("/app")
        assert moved.status_code in (307, 302) and moved.headers["location"].endswith("/app/")
        page = await http.get("/app/")                   # public: no credential
        assert page.status_code == 200 and "<title>Atma</title>" in page.text
        assert page.headers["cache-control"] == "no-cache"
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert page.headers["x-content-type-options"] == "nosniff"
        assert (await http.get("/app/sw.js")).headers["cache-control"] == "no-cache"
        asset = await http.get("/app/assets/index-abc123.js")
        assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"]
        assert (await http.get("/app/../api/tasks")).status_code in (401, 404)
        assert (await http.get("/api/tasks")).status_code == 401   # the API still needs a credential


@pytest.mark.asyncio
async def test_discovery_reports_the_served_build_id(clean_db, bridge, tmp_path):
    sha = "0123456789abcdef0123" * 2
    (tmp_path / "index.html").write_text(
        f'<!doctype html><head><meta name="omni-build" content="{sha}" /></head><body></body>\n'
    )
    server, client = _client(bridge, env={"ATMA_APP_DIR": str(tmp_path)})
    async with server.session_manager.run(), client as http:
        body = (await http.get("/.well-known/atma")).json()
        assert body["version"] == 1 and body["service"] == "atma"
        assert body["web_build"] == sha
        release = (bridge.ROOT / "VERSION").read_text().strip()
        assert body["release"] == release and release.count(".") == 2
        assert server._mcp_server.version == release   # MCP serverInfo, not the mcp package version
        assert body["mcp_url"].endswith("/mcp") and body["rest_base"].endswith("/api")
        assert "pairing" in body["auth"]
        # The stamp is not a commit in this checkout, so the served bundle is stale.
        if body["commit"] is None:
            assert body["web_stale"] is None
        else:
            assert len(body["commit"]) == 40 and body["web_stale"] is True
        document = (await http.get("/api/openapi.json")).json()
        assert document["info"]["version"] == "1.0.0"
        _conforms(bridge, "Discovery", body)


def test_build_status_is_reused_briefly_and_a_rebuild_shows_at_once(bridge, tmp_path, monkeypatch):
    asked, clock = [], [1000.0]
    monkeypatch.setattr(bridge.web_build, "bundle_status", lambda root, dist: asked.append(dist) or len(asked))
    monkeypatch.setattr(bridge.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bridge, "_build_status", None)
    index = tmp_path / "index.html"
    index.write_text("first build")
    assert [bridge.build_status(tmp_path), bridge.build_status(tmp_path)] == [1, 1]
    os.utime(index, ns=(1, 1))  # a rebuild replaces index.html
    assert bridge.build_status(tmp_path) == 2
    clock[0] += bridge._BUILD_STATUS_SECONDS
    assert bridge.build_status(tmp_path) == 3
    assert bridge.build_status(None) == 4  # nothing served is its own answer


def test_app_dir(bridge, tmp_path):
    assert bridge.app_dir({"ATMA_APP_DIR": ""}) in (None, bridge.ROOT / "web" / "dist")
    with pytest.raises(ValueError):
        bridge.app_dir({"ATMA_APP_DIR": str(tmp_path)})   # named but not built
    (tmp_path / "index.html").write_text("x")
    assert bridge.app_dir({"ATMA_APP_DIR": str(tmp_path)}) == tmp_path

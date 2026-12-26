"""Bridge errors are JSON, and a read-only client can read plugin health without a sync.

Starlette answers an unknown route with text/plain "Not Found" and a wrong method with
text/plain "Method Not Allowed". Application errors are already ``{"error": "..."}``.
GET /api/plugins/{id}/health used to be 405, so a read-only connection could not see
health at all: the only route was POST, which runs a live check and stores it.
"""
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from omnikit.plugins import HealthResult, get_plugin

from utils import connections

MCP = Path(__file__).resolve().parents[2] / "mcp"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def _client(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server, {})), base_url=BASE)
    return server, client


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _json_error(response, status, message):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"error": message}


def _conforms(bridge, name, value):
    document = bridge.openapi_document()
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = [e.message for e in Draft202012Validator(schema).iter_errors(value)]
    assert not errors, errors[:3]


def _plugin_state(db):
    configs = db.query(
        "SELECT plugin_id, last_health_status, last_health_detail, last_health_at, updated_at "
        "FROM public.plugin_configs ORDER BY plugin_id")
    runs = db.query("SELECT count(*) AS n FROM public.plugin_sync_runs")[0]["n"]
    records = db.query("SELECT count(*) AS n FROM public.plugin_records")[0]["n"]
    return configs, runs, records


@pytest.mark.asyncio
async def test_unknown_routes_and_wrong_methods_are_json(clean_db, bridge):
    _, reader = connections.issue("observer", ["read"])
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        discovery = await http.get("/.well-known/atma")
        assert discovery.status_code == 200
        assert discovery.headers["content-type"].startswith("application/json")
        assert discovery.json()["service"] == "atma" and discovery.json()["mcp_url"].endswith("/mcp")

        # A public route with the wrong method is 405 JSON, not a plain-text rejection.
        wrong_pair = await http.get("/api/pair")
        _json_error(wrong_pair, 405, "Method Not Allowed")
        assert "POST" in wrong_pair.headers["allow"]

        # Unknown paths are 404 even without a credential. Known protected routes stay 401.
        missing = await http.get("/api/does-not-exist")
        _json_error(missing, 404, "Not Found")
        _json_error(await http.get("/api/tasks"), 401, "Valid Atma connection required")
        _json_error(await http.put("/api/whoami"), 401, "Valid Atma connection required")

        auth = _auth(reader)
        _json_error(await http.get("/api/does-not-exist", headers=auth), 404, "Not Found")
        wrong = await http.put("/api/whoami", headers=auth)
        _json_error(wrong, 405, "Method Not Allowed")
        assert "GET" in wrong.headers["allow"]

        # An application 404 stays the same JSON shape, not the framework phrase.
        _json_error(await http.get("/api/tasks/999999", headers=auth), 404, "Unknown task")

        refused = await http.post("/api/pair", json={"code": "ZZZZZ-ZZZZZ"})
        assert refused.status_code == 400
        assert refused.headers["content-type"].startswith("application/json")
        assert isinstance(refused.json()["error"], str) and refused.json()["error"]

        listed = await http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Accept": "application/json, text/event-stream", **auth},
        )
        assert listed.status_code == 200, listed.text
        assert "json" in listed.headers["content-type"]
        assert listed.json()["result"]["tools"]


@pytest.mark.asyncio
async def test_read_only_plugin_health_does_not_check_or_sync(clean_db, bridge, monkeypatch):
    calls = {"health": 0, "pull": 0}
    whoop = get_plugin("whoop")

    def health_check(_config, _env):
        calls["health"] += 1
        return HealthResult(ok=True, status="ok", detail="fine", latency_ms=3, account_hint="acct")

    def pull(*_args, **_kwargs):
        calls["pull"] += 1
        raise AssertionError("plugin health must not sync")

    monkeypatch.setattr(whoop, "health_check", health_check)
    monkeypatch.setattr(whoop, "pull", pull)

    _, reader = connections.issue("observer", ["read"])
    _, manager = connections.issue("manager", ["manage"])
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        read_headers = _auth(reader)
        empty = _plugin_state(clean_db)

        first = await http.get("/api/plugins/whoop/health", headers=read_headers)
        assert first.status_code == 200, first.text
        assert first.headers["content-type"].startswith("application/json")
        assert first.json() == {
            "plugin_id": "whoop",
            "ok": False,
            "status": "unchecked",
            "detail": "No health check has been recorded",
            "checked_at": None,
        }
        _conforms(bridge, "PluginHealthResult", first.json())
        assert calls == {"health": 0, "pull": 0}
        assert _plugin_state(clean_db) == empty

        denied = await http.post("/api/plugins/whoop/health", headers=read_headers)
        _json_error(denied, 403, "Connection is unavailable or lacks this permission")
        assert calls == {"health": 0, "pull": 0}
        assert _plugin_state(clean_db) == empty

        live = await http.post("/api/plugins/whoop/health", headers=_auth(manager))
        assert live.status_code == 200, live.text
        posted = live.json()
        _conforms(bridge, "PluginHealthResult", posted)
        assert posted["plugin_id"] == "whoop" and posted["ok"] is True and posted["status"] == "ok"
        assert posted["detail"] == "fine" and posted["latency_ms"] == 3 and posted["account_hint"] == "acct"
        assert calls == {"health": 1, "pull": 0}
        stored = _plugin_state(clean_db)
        assert stored[1] == 0 and stored[2] == 0 and stored[0][0]["last_health_status"] == "ok"

        again = await http.get("/api/plugins/whoop/health", headers=read_headers)
        assert again.status_code == 200, again.text
        got = again.json()
        _conforms(bridge, "PluginHealthResult", got)
        assert got["plugin_id"] == "whoop" and got["ok"] is True and got["status"] == "ok"
        assert got["detail"] == "fine" and got["checked_at"] == posted["checked_at"]
        assert "latency_ms" not in got and "account_hint" not in got
        assert calls == {"health": 1, "pull": 0}
        assert _plugin_state(clean_db) == stored

        # HEAD is a read of the same snapshot. It must not fall through to the live check.
        head = await http.head("/api/plugins/whoop/health", headers=read_headers)
        assert head.status_code == 200
        assert calls == {"health": 1, "pull": 0}
        assert _plugin_state(clean_db) == stored

        wrong = await http.delete("/api/plugins/whoop/health", headers=read_headers)
        _json_error(wrong, 405, "Method Not Allowed")
        assert "GET" in wrong.headers["allow"] and "POST" in wrong.headers["allow"]
        assert calls == {"health": 1, "pull": 0}
        assert _plugin_state(clean_db) == stored

        unknown = await http.get("/api/plugins/not-a-plugin/health", headers=read_headers)
        assert unknown.status_code == 400
        assert unknown.headers["content-type"].startswith("application/json")
        assert "unknown plugin" in unknown.json()["error"]
        assert calls == {"health": 1, "pull": 0}
        assert _plugin_state(clean_db) == stored

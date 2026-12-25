"""Query parameters are either honored or a 422 that names them (OMNI-177).

A parameter the route does not declare used to be ignored, so ``task_id`` on completions
and ``stream`` on plugin records looked like filters and were not. Declared filters run.
Anything else is rejected, on every route, in the error shape that surface already uses.
"""
from pathlib import Path

import httpx
import pytest

from utils import connections

MCP = Path(__file__).resolve().parents[2] / "mcp"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def _connect(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
    )
    return server, client


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _named(body):
    """The parameter names a 422 reports, from either error shape."""
    if "detail" in body and isinstance(body["detail"], list):
        names = []
        for item in body["detail"]:
            loc = item.get("loc") or ()
            if loc:
                names.append(str(loc[-1]))
        if names:
            return names
    text = body.get("error") or ""
    return [part.strip() for part in text.split(":", 1)[-1].split(",") if part.strip()]


# ---------------------------------------------------------------- bridge


@pytest.mark.asyncio
async def test_bridge_completions_task_id_and_unknown_params(clean_db, bridge):
    _, reader = connections.issue("observer", ["read"])
    _, writer = connections.issue("desk", ["manage", "check_in"])
    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        ids = []
        for title in ("Read a chapter", "Walk outside"):
            created = await http.post("/api/tasks", json={"title": title, "kind": "task"}, headers=_auth(writer))
            assert created.status_code == 201, created.text
            task_id = created.json()["id"]
            done = await http.post(
                f"/api/tasks/{task_id}/complete", json={"notes": title}, headers=_auth(writer),
            )
            assert done.status_code == 200, done.text
            ids.append(task_id)

        only = await http.get("/api/completions", params={"task_id": ids[0]}, headers=_auth(reader))
        assert only.status_code == 200, only.text
        assert [row["task_id"] for row in only.json()] == [ids[0]]

        none = await http.get("/api/completions", params={"task_id": 999999}, headers=_auth(reader))
        assert none.status_code == 200 and none.json() == []

        paged = await http.get(
            "/api/completions", params={"task_id": ids[1], "limit": 20, "offset": 0}, headers=_auth(reader),
        )
        assert [row["notes"] for row in paged.json()] == ["Walk outside"]

        unknown = await http.get("/api/completions", params={"task_id": ids[0], "nope": "1"}, headers=_auth(reader))
        assert unknown.status_code == 422
        body = unknown.json()
        assert body["error"] == "Unrecognized query parameter: nope"
        assert body["detail"][0]["loc"] == ["nope"]
        assert _named(body) == ["nope"]

        # A route with no filters rejects any query parameter, including on writes.
        bare = await http.get("/api/tasks", params={"category": "mental"}, headers=_auth(reader))
        assert bare.status_code == 422 and _named(bare.json()) == ["category"]
        who = await http.get("/api/whoami", params={"verbose": "1"}, headers=_auth(reader))
        assert who.status_code == 422 and "verbose" in who.json()["error"]
        posted = await http.post(
            "/api/tasks", params={"owner": "2"}, json={"title": "Should not land", "kind": "task"},
            headers=_auth(writer),
        )
        assert posted.status_code == 422 and _named(posted.json()) == ["owner"]
        assert clean_db.query("select id from tasks where title='Should not land'") == []

        # Declared parameters still work, and a bad value is still a validation 422.
        preview = await http.get("/api/preview", params={"title": "Run daily"}, headers=_auth(reader))
        assert preview.status_code == 200
        extra = await http.get("/api/preview", params={"title": "Run daily", "kind": "task"}, headers=_auth(reader))
        assert extra.status_code == 422 and _named(extra.json()) == ["kind"]
        bad_limit = await http.get("/api/completions", params={"limit": 0}, headers=_auth(reader))
        assert bad_limit.status_code == 422 and bad_limit.json()["error"] == "Invalid query"
        assert bad_limit.json()["detail"]

        # No credential is still 401, even when the query would also be rejected.
        assert (await http.get("/api/completions", params={"nope": "1"})).status_code == 401


@pytest.mark.asyncio
async def test_bridge_whoop_records_honor_stream(clean_db, bridge):
    clean_db.query(
        "insert into plugin_records (owner_id, plugin_id, stream, external_id, record_type, "
        "observed_at, normalized, raw, content_hash) values "
        "(1, 'whoop', 'cycles', 'cycle:1', 'daily_hr', '2026-07-29T08:00:00Z', '{}', '{}', 'sha256:cycle'), "
        "(1, 'whoop', 'workouts', 'workout:1', 'workout', '2026-07-29T14:00:00Z', '{}', '{}', 'sha256:workout')"
    )
    _, reader = connections.issue("observer", ["read"])
    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        cycles = await http.get("/api/plugins/whoop/records", params={"stream": "cycles"}, headers=_auth(reader))
        assert cycles.status_code == 200, cycles.text
        assert [row["stream"] for row in cycles.json()] == ["cycles"]
        assert cycles.json()[0]["record_type"] == "daily_hr"

        workouts = await http.get(
            "/api/plugins/whoop/records", params={"stream": "workouts"}, headers=_auth(reader),
        )
        assert [row["external_id"] for row in workouts.json()] == ["workout:1"]

        # record_type stays an exact column filter. stream does not rename it.
        by_type = await http.get(
            "/api/plugins/whoop/records", params={"record_type": "workout"}, headers=_auth(reader),
        )
        assert [row["stream"] for row in by_type.json()] == ["workouts"]

        both = await http.get("/api/plugins/whoop/records", headers=_auth(reader))
        assert {row["stream"] for row in both.json()} == {"cycles", "workouts"}

        unknown = await http.get("/api/plugins/whoop/records", params={"sport": "running"}, headers=_auth(reader))
        assert unknown.status_code == 422
        assert unknown.json()["error"] == "Unrecognized query parameter: sport"

        blank = await http.get("/api/plugins/whoop/records", params={"stream": "  "}, headers=_auth(reader))
        assert blank.status_code == 422 and blank.json()["detail"]

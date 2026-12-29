"""Tests for Atma Compass and Dharma Goals REST bridge + MCP tools (OMNI-422)."""
from __future__ import annotations

from pathlib import Path
import sys

import httpx
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate as validate_openapi
import pytest

from utils import connections, dharma, goals
from utils.db import db

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    monkeypatch.setenv("ATMA_COMPASS_CACHE_DIR", str(tmp_path / "compass_cache"))
    monkeypatch.delenv("ATMA_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_TEST_NLP_DIR", raising=False)
    monkeypatch.syspath_prepend(str(MCP))
    import compass_routes
    import local_server

    compass_routes.reset_engine_cache()
    yield local_server
    compass_routes.reset_engine_cache()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _conforms(doc: dict, name: str, value) -> None:
    schema = {"$ref": f"#/components/schemas/{name}", "components": doc["components"]}
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=str)
    assert not errors, (name, [e.message for e in errors[:3]])


@pytest.mark.asyncio
async def test_compass_and_goals_openapi_schema_valid(bridge):
    doc = bridge.openapi_document()
    validate_openapi(doc)
    for path in (
        "/api/compass/search",
        "/api/compass/explore",
        "/api/compass/bridge",
        "/api/goals",
        "/api/goals/{goal_id}",
        "/api/goals/{goal_id}/anchors",
    ):
        assert path in doc["paths"], f"Missing OpenAPI path: {path}"


@pytest.mark.asyncio
async def test_compass_rest_endpoints_and_default_completed_nodes(bridge, clean_db, tmp_path):
    _, read_token = connections.issue("compass-reader", ["read"])
    doc = bridge.openapi_document()

    # Seed a completed task with points > 0 on single-variable-calculus
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.tags (name, category, tree_id, node_id)
            VALUES ('Single-Variable Calculus', 'mental', 'omni-soul-tree',
                    'mental/mathematics/calculus/single-variable-calculus')
            RETURNING id
            """
        )
        tag_id = int(cur.fetchone()["id"])
        cur.execute(
            """
            INSERT INTO public.tasks (title, category, assigned_to, created_by)
            VALUES ('Practice chain rule', 'mental', 1, 1)
            RETURNING id
            """
        )
        task_id = int(cur.fetchone()["id"])
        cur.execute(
            """
            INSERT INTO public.task_tags (task_id, tag_id, tree_id, node_id)
            VALUES (%s, %s, 'omni-soul-tree', 'mental/mathematics/calculus/single-variable-calculus')
            """,
            (task_id, tag_id),
        )
        cur.execute(
            """
            INSERT INTO public.task_completions (task_id, points, credit_state, source)
            VALUES (%s, 30, 'self_verified', 'self_report')
            """,
            (task_id,),
        )

    # Seed an active goal anchored to machine-learning
    created_goal = goals.create_goal(1, "Build neural networks from scratch", priority="primary")
    goals.anchor_goal(
        1,
        int(created_goal["id"]),
        "omni-soul-tree",
        "mental/computer-science/machine-learning",
        role="target",
        source="manual",
    )

    server = bridge.build_server()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
    ) as client:
        # Unauthenticated -> 401
        unauth = await client.get("/api/compass/search", params={"q": "calculus"})
        assert unauth.status_code == 401

        # GET /api/compass/search
        sres = await client.get(
            "/api/compass/search",
            params={"q": "single variable calculus", "limit": 5, "category": "mental"},
            headers=_auth(read_token),
        )
        assert sres.status_code == 200
        sbody = sres.json()
        _conforms(doc, "CompassSearchResponse", sbody)
        assert len(sbody["results"]) >= 1

        # POST /api/compass/explore with empty body -> defaults to owner's completed nodes + active goals
        eres = await client.post("/api/compass/explore", json={}, headers=_auth(read_token))
        assert eres.status_code == 200
        ebody = eres.json()
        _conforms(doc, "CompassExploreResponse", ebody)
        assert "mental/mathematics/calculus/single-variable-calculus" in ebody["source_nodes"]
        assert "mental/computer-science/machine-learning" in ebody["goal_nodes"]
        assert len(ebody["progression"]) >= 1
        assert len(ebody["cross_domain_sparks"]) >= 1
        assert len(ebody["goal_bridges"]) >= 1

        # POST /api/compass/explore with explicit node_ids
        eres2 = await client.post(
            "/api/compass/explore",
            json={"node_ids": ["mental/mathematics/linear-algebra"], "limit": 4},
            headers=_auth(read_token),
        )
        assert eres2.status_code == 200
        ebody2 = eres2.json()
        _conforms(doc, "CompassExploreResponse", ebody2)
        assert ebody2["source_nodes"] == ["mental/mathematics/linear-algebra"]

        # POST /api/compass/bridge
        bres = await client.post(
            "/api/compass/bridge",
            json={
                "from_node_ids": ["mental/mathematics/calculus/single-variable-calculus"],
                "to_node_ids": ["mental/computer-science/machine-learning"],
                "limit": 5,
            },
            headers=_auth(read_token),
        )
        assert bres.status_code == 200
        bbody = bres.json()
        _conforms(doc, "CompassBridgeResponse", bbody)
        assert len(bbody["bridges"]) >= 1

        # Never auto-creates Dharma tasks
        assert len(dharma.fetch_tasks(owner_id=1)) == 1


@pytest.mark.asyncio
async def test_goals_rest_lifecycle_scope_boundaries_and_tree_swap_safety(bridge, clean_db):
    _, read_token = connections.issue("goals-reader", ["read"])
    _, manage_token = connections.issue("goals-manager", ["read", "manage"])
    doc = bridge.openapi_document()

    server = bridge.build_server()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
    ) as client:
        # Read-only token cannot mutate goals
        forbidden = await client.post(
            "/api/goals",
            json={"title": "Learn jazz piano"},
            headers=_auth(read_token),
        )
        assert forbidden.status_code == 403

        # Create goal with initial anchor
        cres = await client.post(
            "/api/goals",
            json={
                "title": "Learn jazz piano",
                "description": "Play standards by ear",
                "priority": "primary",
                "anchors": [
                    {
                        "node_id": "mental/music/jazz-and-improvisation",
                        "role": "target",
                        "source": "search",
                    }
                ],
            },
            headers=_auth(manage_token),
        )
        assert cres.status_code == 201
        created = cres.json()
        _conforms(doc, "Goal", created)
        gid = created["id"]
        assert len(created["anchors"]) == 1

        # Read-only token can list and get goals
        lres = await client.get("/api/goals", headers=_auth(read_token))
        assert lres.status_code == 200
        _conforms(doc, "GoalListResponse", lres.json())
        assert len(lres.json()["goals"]) == 1

        gres = await client.get(f"/api/goals/{gid}", headers=_auth(read_token))
        assert gres.status_code == 200
        _conforms(doc, "Goal", gres.json())

        # Patch goal
        pres = await client.patch(
            f"/api/goals/{gid}",
            json={"status": "paused", "priority": "exploring"},
            headers=_auth(manage_token),
        )
        assert pres.status_code == 200
        patched = pres.json()
        _conforms(doc, "Goal", patched)
        assert patched["status"] == "paused"
        assert patched["priority"] == "exploring"

        # Add anchor on a second tree_id, then replace anchors on omni-soul-tree -> second tree preserved!
        ares_other = await client.put(
            f"/api/goals/{gid}/anchors",
            json={
                "tree_id": "custom-music-tree",
                "anchors": [{"node_id": "music/jazz", "role": "target", "source": "manual"}],
            },
            headers=_auth(manage_token),
        )
        assert ares_other.status_code == 200

        ares_main = await client.put(
            f"/api/goals/{gid}/anchors",
            json={
                "tree_id": "omni-soul-tree",
                "anchors": [
                    {
                        "node_id": "mental/music/ear-training-and-sight-reading",
                        "role": "supporting",
                        "source": "search",
                    }
                ],
            },
            headers=_auth(manage_token),
        )
        assert ares_main.status_code == 200
        updated_anchors = ares_main.json()["anchors"]
        _conforms(doc, "Goal", ares_main.json())
        by_tree = {a["tree_id"]: a["node_id"] for a in updated_anchors}
        assert by_tree == {
            "custom-music-tree": "music/jazz",
            "omni-soul-tree": "mental/music/ear-training-and-sight-reading",
        }

        # Delete goal
        dres = await client.delete(f"/api/goals/{gid}", headers=_auth(manage_token))
        assert dres.status_code == 200
        _conforms(doc, "Goal", dres.json())

        missing = await client.get(f"/api/goals/{gid}", headers=_auth(read_token))
        assert missing.status_code == 404

        # Never auto-creates Dharma tasks
        assert dharma.fetch_tasks(owner_id=1) == []


@pytest.mark.asyncio
async def test_compass_and_goals_mcp_tools_registered_and_callable(bridge, clean_db, monkeypatch):
    _, token = connections.issue("hermes-guide", ["read", "manage"])
    monkeypatch.setenv("ATMA_TOKEN", token)
    server = bridge.build_server()
    tools = await server.list_tools()
    tool_names = {t.name for t in tools}
    expected = {
        "compass_search",
        "compass_explore",
        "compass_bridge",
        "goals_list",
        "goals_get",
        "goals_create",
        "goals_update",
        "goals_set_anchors",
        "goals_delete",
    }
    assert expected.issubset(tool_names)

    # Call MCP tools directly through FastMCP
    _, created_payload = await server.call_tool(
        "goals_create",
        {"title": "Master linear algebra", "priority": "primary"},
    )
    gid = created_payload["id"]
    _, listed_payload = await server.call_tool("goals_list", {})
    assert any(g["id"] == gid for g in listed_payload["goals"])

    _, search_payload = await server.call_tool("compass_search", {"q": "linear algebra", "limit": 3})
    assert len(search_payload["results"]) >= 1
    assert dharma.fetch_tasks(owner_id=1) == []


@pytest.mark.parametrize("operation", ["create", "replace", "mixed_tree"])
def test_invalid_anchor_batch_leaves_all_goals_unchanged(bridge, owner_app, operation):
    gid = goals.create_goal(1, "Original")["id"]
    for tree in ("one", "two"):
        goals.anchor_goal(1, gid, tree, "shared")
    before = goals.list_goals(1)
    anchors = [{"node_id": "valid"}, {"node_id": " "}]
    if operation == "create":
        response = owner_app.post("/api/goals", json={"title": "Partial", "anchors": anchors})
    else:
        if operation == "mixed_tree":
            anchors[1] = {"tree_id": "two", "node_id": "shared", "role": "supporting"}
        response = owner_app.put(f"/api/goals/{gid}/anchors", json={"tree_id": "one", "anchors": anchors})
    assert response.status_code in (400, 422)
    assert goals.list_goals(1) == before

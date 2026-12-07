"""Tests for credit-segmented Soul Tree rollups across API, MCP/REST, CLI, desktop.py, and mindmap.py (OMNI-133)."""
from __future__ import annotations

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
import pytest
from fastapi.testclient import TestClient
from psycopg2.extras import Json

from atma import cli as atma_cli
from main import app as fastapi_app
from utils import connections

MCP = ROOT / "atma" / "mcp"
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


def _seed_credit_tree(db):
    """Seed Physical -> Movement -> Strength and Mental -> Study with mixed credit states + verified_only."""
    move_id = db.query("INSERT INTO public.tags (name, category) VALUES ('Movement', 'physical') RETURNING id")[0]["id"]
    strength_id = db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id) VALUES ('Strength', 'physical', %s) RETURNING id",
        (move_id,),
    )[0]["id"]
    study_id = db.query("INSERT INTO public.tags (name, category) VALUES ('Study', 'mental') RETURNING id")[0]["id"]

    # Task 1: standard physical/movement/strength — verified (10 pts) + unverified (10 pts)
    t_std = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) VALUES ('Lift', 'physical', true, 1) RETURNING id"
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_std, strength_id))
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source) VALUES "
        "(%s, 10, 'verified', 'verifier'), (%s, 10, 'unverified', 'mcp')",
        (t_std, t_std),
    )

    # Task 2: verified_only physical/movement — self_verified (15 pts) -> gated to 0 effective until verified!
    t_gated = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to, verification) "
        "VALUES ('Strict Gym', 'physical', true, 1, %s) RETURNING id",
        (Json({"credit_mode": "verified_only"}),),
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_gated, move_id))
    c_gated = db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source) "
        "VALUES (%s, 15, 'self_verified', 'self_report') RETURNING id",
        (t_gated,),
    )[0]["id"]

    # Task 3: standard mental/study — self_verified (20 pts)
    t_mental = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) VALUES ('Read paper', 'mental', true, 1) RETURNING id"
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_mental, study_id))
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source) "
        "VALUES (%s, 20, 'self_verified', 'self_report')",
        (t_mental,),
    )
    return {
        "move_id": move_id,
        "strength_id": strength_id,
        "study_id": study_id,
        "t_std": t_std,
        "t_gated": t_gated,
        "c_gated": c_gated,
        "t_mental": t_mental,
    }


def _find_child(node, name):
    return next(c for c in node["children"] if c["name"] == name)


def test_skill_tree_credit_filters_rollups_and_verified_only_gating(clean_db):
    ids = _seed_credit_tree(clean_db)
    client = TestClient(fastapi_app)

    # credit=all: t_gated (15 self_verified) contributes 0 effective points due to verified_only,
    # while still appearing in self_verified_points!
    r_all = client.get("/api/skill-tree")
    assert r_all.status_code == 200
    root_all = r_all.json()
    assert root_all["credit"] == "all"
    assert root_all["points"] == 40               # 10 (verified) + 10 (unverified) + 0 (gated) + 20 (self_verified)
    assert root_all["verified_points"] == 10
    assert root_all["self_verified_points"] == 35  # 15 + 20
    assert root_all["unverified_points"] == 10
    assert root_all["completed_tasks"] == 4
    assert root_all["verified_completions"] == 1

    phys = _find_child(root_all, "Physical")
    assert phys["points"] == 20
    assert phys["verified_points"] == 10
    assert phys["self_verified_points"] == 15
    assert phys["unverified_points"] == 10
    assert phys["verified_completions"] == 1

    move = _find_child(phys, "Movement")
    # Movement rolls up direct (t_gated: 0 eff, 15 self_verified) + child Strength (20 eff, 10 verified, 10 unverified)
    assert move["points"] == 20
    assert move["verified_points"] == 10
    assert move["self_verified_points"] == 15
    assert move["unverified_points"] == 10
    assert move["verified_completions"] == 1

    # credit=trusted: verified + self_verified (excluding unverified and verified_only non-verified)
    root_trusted = client.get("/api/skill-tree", params={"credit": "trusted"}).json()
    assert root_trusted["credit"] == "trusted"
    assert root_trusted["points"] == 30           # 10 (verified) + 20 (mental self_verified)
    assert root_trusted["verified_points"] == 10
    assert root_trusted["unverified_points"] == 10

    # credit=verified: verified only
    root_ver = client.get("/api/skill-tree", params={"credit": "verified"}).json()
    assert root_ver["credit"] == "verified"
    assert root_ver["points"] == 10
    assert root_ver["verified_points"] == 10

    # Upgrading the gated completion to 'verified' unlocks its 15 points without changing task_completions.points
    clean_db.query("UPDATE public.task_completions SET credit_state = 'verified' WHERE id = %s", (ids["c_gated"],))
    root_after = client.get("/api/skill-tree", params={"credit": "verified"}).json()
    assert root_after["points"] == 25             # 10 + 15
    assert root_after["verified_points"] == 25
    assert root_after["verified_completions"] == 2

    # Domain summary & maintenance snapshot carry credit breakdowns too
    dom = client.get("/api/summary/domains", params={"credit": "verified"}).json()
    assert dom["totals"]["total_points"] == 25
    assert dom["totals"]["verified_points"] == 25
    assert dom["totals"]["self_verified_points"] == 20
    assert dom["totals"]["unverified_points"] == 10
    assert dom["totals"]["verified_completions"] == 2

    maint = client.get("/api/summary/maintenance", params={"credit": "verified"}).json()
    assert maint["points_by_category"]["physical"] == 25
    assert maint["verified_points_by_category"]["physical"] == 25
    assert maint["unverified_points_by_category"]["physical"] == 10
    assert maint["counts"]["verified_completions"] == 2


@pytest.mark.parametrize(
    ("credit", "total", "physical_total", "physical_focus", "balance", "mental_total"),
    [
        ("all", 40, 20, 16, 4, 20),
        ("trusted", 32, 12, 12, 0, 20),
        ("verified", 12, 12, 12, 0, 0),
    ],
)
def test_skill_tree_rolls_up_distinct_tags_with_the_same_path(
    clean_db, credit, total, physical_total, physical_focus, balance, mental_total,
):
    leaves = {}
    for category in ("physical", "mental"):
        parent = clean_db.query(
            "INSERT INTO tags (name, category) VALUES ('Practice', %s) RETURNING id", (category,)
        )[0]["id"]
        leaves[category] = clean_db.query(
            "INSERT INTO tags (name, category, parent_tag_id) VALUES ('Focus', %s, %s) RETURNING id",
            (category, parent),
        )[0]["id"]
    balance_id = clean_db.query(
        "INSERT INTO tags (name, category) VALUES ('Balance', 'physical') RETURNING id"
    )[0]["id"]

    for category, points, state, tag_ids in (
        ("physical", 12, "verified", [leaves["physical"]]),
        ("mental", 20, "self_verified", [leaves["mental"]]),
        ("physical", 8, "unverified", [leaves["physical"], balance_id]),
    ):
        task_id = clean_db.query(
            "INSERT INTO tasks (title, category) VALUES ('Practice session', %s) RETURNING id",
            (category,),
        )[0]["id"]
        for tag_id in tag_ids:
            clean_db.query("INSERT INTO task_tags (task_id, tag_id) VALUES (%s, %s)", (task_id, tag_id))
        clean_db.query(
            "INSERT INTO task_completions (task_id, points, credit_state) VALUES (%s, %s, %s)",
            (task_id, points, state),
        )

    response = TestClient(fastapi_app).get("/api/skill-tree", params={"credit": credit})
    assert response.status_code == 200
    root = response.json()
    physical = _find_child(root, "Physical")
    mental = _find_child(root, "Mental")
    physical_parent = _find_child(physical, "Practice")
    mental_parent = _find_child(mental, "Practice")
    physical_leaf = _find_child(physical_parent, "Focus")
    mental_leaf = _find_child(mental_parent, "Focus")
    balance_node = _find_child(physical, "Balance")

    assert physical_leaf["path"] == mental_leaf["path"] == "Practice/Focus"
    assert physical_leaf["points"] == physical_parent["points"] == physical_focus
    assert balance_node["points"] == balance
    assert physical["points"] == physical_total == physical_parent["points"] + balance_node["points"]
    assert mental_leaf["points"] == mental_parent["points"] == mental["points"] == mental_total
    assert root["points"] == total == physical["points"] + mental["points"]
    assert (physical_leaf["verified_points"], physical_leaf["unverified_points"]) == (12, 4)
    assert (physical_leaf["completed_tasks"], physical_leaf["verified_completions"]) == (2, 1)
    assert (mental_leaf["verified_points"], mental_leaf["self_verified_points"]) == (0, 20)
    assert (mental_leaf["completed_tasks"], mental_leaf["verified_completions"]) == (1, 0)
    assert root["completed_tasks"] == 3


@pytest.mark.asyncio
async def test_mcp_and_rest_skill_tree_parity(clean_db, bridge):
    _seed_credit_tree(clean_db)
    _, read_tok = connections.issue("observer", ["read"])
    server, client = _connect(bridge)

    async with server.session_manager.run(), client as http:
        r_rest = await http.get("/api/skill-tree", params={"credit": "verified"}, headers=_auth(read_tok))
        assert r_rest.status_code == 200
        assert r_rest.json()["points"] == 10 and r_rest.json()["verified_points"] == 10

        r_bad = await http.get("/api/skill-tree", params={"credit": "bogus"}, headers=_auth(read_tok))
        assert r_bad.status_code == 422

        r_mcp = await http.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "atma_get_skill_tree", "arguments": {"credit": "verified"}},
            },
            headers={"Accept": "application/json, text/event-stream", **_auth(read_tok)},
        )
        res = r_mcp.json()["result"]
        assert not res["isError"], res
        assert res["structuredContent"] == r_rest.json()


def test_cli_tree_points_desktop_tree_and_mindmap_stats(clean_db):
    ids = _seed_credit_tree(clean_db)

    # 1. CLI `atma tree points --credit verified --json`
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = atma_cli.main(["tree", "points", "--credit", "verified", "--json"])
    assert rc == 0
    cli_tree = json.loads(buf.getvalue())
    assert cli_tree["points"] == 10 and cli_tree["verified_points"] == 10 and cli_tree["unverified_points"] == 10

    # 2. scripts/desktop.py:tree() credit rollup
    import desktop as desktop_mod

    tasks = [
        {"id": 1, "title": "Lift", "category": "physical", "points": 20, "verified_points": 10, "self_verified_points": 0, "unverified_points": 10},
        {"id": 2, "title": "Strict Gym", "category": "physical", "points": 15, "verified_points": 0, "self_verified_points": 15, "unverified_points": 0},
    ]
    tags = [
        {"id": 10, "parent_tag_id": None, "name": "Movement", "category": "physical"},
        {"id": 11, "parent_tag_id": 10, "name": "Strength", "category": "physical"},
    ]
    links = [{"task_id": 1, "tag_id": 11}, {"task_id": 2, "tag_id": 10}]
    roots = desktop_mod.tree(tasks, tags, links)
    phys = next(r for r in roots if r["id"] == "physical")
    assert phys["points"] == 35
    assert phys["verified_points"] == 10
    assert phys["self_verified_points"] == 15
    assert phys["unverified_points"] == 10

    # 3. mindmap.py:fetch_atma() returns credit-segmented completion stats
    import mindmap as mindmap_mod

    _, _, _, stats, _ = mindmap_mod.fetch_atma()
    assert stats[ids["t_std"]]["verified_points"] == 10
    assert stats[ids["t_std"]]["unverified_points"] == 10
    assert stats[ids["t_std"]]["verified_completions"] == 1
    assert stats[ids["t_gated"]]["self_verified_points"] == 15

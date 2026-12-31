"""Tests for credit-segmented Soul Tree rollups across API, MCP/REST, CLI, and desktop.py (OMNI-133)."""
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
from psycopg2.extras import Json

from atma import cli as atma_cli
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


def test_skill_tree_credit_filters_rollups_and_verified_only_gating(clean_db, owner_app):
    ids = _seed_credit_tree(clean_db)
    client = owner_app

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
    clean_db, owner_app, credit, total, physical_total, physical_focus, balance, mental_total,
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

    response = owner_app.get("/api/skill-tree", params={"credit": credit})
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


def test_cli_tree_points_and_desktop_tree_stats(clean_db):
    _seed_credit_tree(clean_db)

    # 1. CLI `atma tree points --credit verified --json`
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = atma_cli.main(["tree", "points", "--credit", "verified", "--json"])
    assert rc == 0
    cli_tree = json.loads(buf.getvalue())
    assert cli_tree["points"] == 10 and cli_tree["verified_points"] == 10 and cli_tree["unverified_points"] == 10

    # 2. scripts/desktop.py:tree() draws the same rollup, with each task as a leaf
    import desktop as desktop_mod
    from utils.dharma import fetch_completion_rows, fetch_tasks
    from utils.skill_tree import build_skill_tree_payload, task_point_totals

    # A third tag makes the first task's points split unevenly: the native app reads whole numbers.
    lift = clean_db.query("select id from tasks where title='Lift'")[0]["id"]
    for name in ("Balance", "Grip"):
        tag = clean_db.query("INSERT INTO tags (name, category) VALUES (%s, 'physical') RETURNING id", (name,))[0]["id"]
        clean_db.query("INSERT INTO task_tags (task_id, tag_id) VALUES (%s, %s)", (lift, tag))
    tasks = fetch_tasks(owner_id=1)
    payload = build_skill_tree_payload(owner_id=1)
    roots = desktop_mod.tree(payload, tasks, clean_db.query("select task_id,tag_id from task_tags"),
                             task_point_totals(tasks, fetch_completion_rows(owner_id=1)))
    assert [r["id"] for r in roots] == ["physical", "mental", "financial", "social"]
    fields = ("points", "verified_points", "self_verified_points", "unverified_points")
    for root in roots:
        shared = next((c for c in payload["children"] if c["category"] == root["id"]), None)
        assert [root[f] for f in fields] == [shared[f] if shared else 0 for f in fields]
    phys = roots[0]
    # 20 once, not once per tag; the verified_only 15 waits for proof, as it does on the bridge.
    assert [phys[f] for f in fields] == [20, 10, 15, 10]
    assert [c["title"] for c in phys["children"]] == ["Balance", "Grip", "Movement"]
    balance = phys["children"][0]
    assert balance["points"] == 7 and balance["children"][0]["title"] == "Lift"
    assert balance["children"][0]["points"] == 7 and type(balance["points"]) is int


def test_completion_earns_points_uses_book_credit_sign():
    """Counters key off the sign of stored points, not the credit-filter total."""
    from utils.dharma import _completion_earns_points

    assert _completion_earns_points(1)
    assert _completion_earns_points(10)
    assert _completion_earns_points(0.5)
    assert _completion_earns_points("8")
    assert not _completion_earns_points(0)
    assert not _completion_earns_points(0.0)
    assert not _completion_earns_points(None)
    assert not _completion_earns_points("")
    assert not _completion_earns_points(-1)
    assert not _completion_earns_points("-3")
    assert not _completion_earns_points("nope")


def test_zero_point_completions_are_excluded_from_counters(clean_db, owner_app):
    """Errands, test tasks, and penalties do not move completed_tasks or verified_completions.

    A completion counts when its stored points are strictly positive. That is the
    book credit from check-in, so a verified_only award still counts while its
    effective points are 0, and a credit filter does not change the counters.
    Point totals still include penalties and still omit nothing they included before.
    """
    db = clean_db
    move_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Movement', 'physical') RETURNING id"
    )[0]["id"]
    strength_id = db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id) VALUES ('Strength', 'physical', %s) RETURNING id",
        (move_id,),
    )[0]["id"]
    form_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Form', 'physical') RETURNING id"
    )[0]["id"]
    study_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Study', 'mental') RETURNING id"
    )[0]["id"]

    def task(title, category, verification=None):
        if verification is None:
            return db.query(
                "INSERT INTO public.tasks (title, category, is_active, assigned_to)"
                " VALUES (%s, %s, true, 1) RETURNING id",
                (title, category),
            )[0]["id"]
        return db.query(
            "INSERT INTO public.tasks (title, category, is_active, assigned_to, verification)"
            " VALUES (%s, %s, true, 1, %s) RETURNING id",
            (title, category, Json(verification)),
        )[0]["id"]

    def complete(task_id, points, state, *tag_ids):
        db.query(
            "INSERT INTO public.task_completions (task_id, points, credit_state, source)"
            " VALUES (%s, %s, %s, 'mcp')",
            (task_id, points, state),
        )
        for tag_id in tag_ids:
            db.query(
                "INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)",
                (task_id, tag_id),
            )

    complete(task("Lift", "physical"), 10, "verified", strength_id)
    complete(task("Drill", "physical"), 4, "unverified", strength_id)
    # Verified test task with no award, linked to two tags. Must increment neither.
    complete(task("Empty test set", "physical"), 0, "verified", strength_id, form_id)
    # Late penalty: changes points, does not count as points earned.
    complete(task("Missed session", "physical"), -8, "verified", strength_id)
    complete(task("Read paper", "mental"), 20, "self_verified", study_id)
    # Booked 15, but verified_only keeps effective points at 0 until verified.
    complete(
        task("Gated study", "mental", {"credit_mode": "verified_only"}),
        15,
        "self_verified",
        study_id,
    )
    complete(task("Return the library books", "errand"), 0, "verified")
    complete(task("Pick up the dry cleaning", "errand"), 0, "unverified")

    client = owner_app

    def counters(node):
        return node["completed_tasks"], node["verified_completions"]

    for credit in ("all", "trusted", "verified"):
        root = client.get("/api/skill-tree", params={"credit": credit}).json()
        assert root["credit"] == credit
        # 8 completion rows; only the four with points > 0 count. One of those is verified.
        assert counters(root) == (4, 1)
        physical = _find_child(root, "Physical")
        mental = _find_child(root, "Mental")
        errand = _find_child(root, "Errand")
        movement = _find_child(physical, "Movement")
        strength = _find_child(movement, "Strength")
        form = _find_child(physical, "Form")
        study = _find_child(mental, "Study")
        assert counters(physical) == (2, 1)
        assert counters(movement) == (2, 1)
        assert counters(strength) == (2, 1)
        assert counters(form) == (0, 0)
        assert counters(mental) == (2, 0)
        assert counters(study) == (2, 0)
        assert counters(errand) == (0, 0)
        # Raw credit buckets ignore the filter. The penalty stays in verified points,
        # and verified_only's 15 stays in the self-verified bucket.
        assert root["verified_points"] == 2          # 10 + -8
        assert root["self_verified_points"] == 35    # 20 + 15
        assert root["unverified_points"] == 4
        assert form["points"] == 0
        assert study["self_verified_points"] == 35

    root_all = client.get("/api/skill-tree").json()
    assert root_all["points"] == 26                  # 6 physical + 20 mental
    strength_all = _find_child(_find_child(_find_child(root_all, "Physical"), "Movement"), "Strength")
    study_all = _find_child(_find_child(root_all, "Mental"), "Study")
    assert strength_all["points"] == 6               # 10 + 4 + -8
    assert study_all["points"] == 20                 # gated 15 is not effective yet
    root_trusted = client.get("/api/skill-tree", params={"credit": "trusted"}).json()
    assert root_trusted["points"] == 22              # drops the unverified 4; gated stays 0
    root_verified = client.get("/api/skill-tree", params={"credit": "verified"}).json()
    assert root_verified["points"] == 2              # 10 + -8

    from utils.skill_tree import build_skill_tree_payload

    owned = build_skill_tree_payload(owner_id=1)
    assert (owned["completed_tasks"], owned["verified_completions"]) == (4, 1)
    assert owned["points"] == 26

    domains = client.get("/api/summary/domains").json()
    assert (domains["totals"]["completed_tasks"], domains["totals"]["verified_completions"]) == (4, 1)
    assert domains["totals"]["total_points"] == 26
    assert domains["totals"]["verified_points"] == 2
    assert domains["totals"]["self_verified_points"] == 35
    assert domains["totals"]["unverified_points"] == 4

    def domain(category):
        return next(item for item in domains["domains"] if item["category"] == category)

    assert (domain("physical")["completed_tasks"], domain("physical")["verified_completions"]) == (2, 1)
    assert domain("physical")["total_points"] == 6
    assert domain("physical")["verified_points"] == 2
    assert (domain("mental")["completed_tasks"], domain("mental")["verified_completions"]) == (2, 0)
    assert domain("mental")["total_points"] == 20
    assert domain("mental")["self_verified_points"] == 35
    assert (domain("errand")["completed_tasks"], domain("errand")["verified_completions"]) == (0, 0)
    assert domain("errand")["total_points"] == 0
    recent = domains["recent_completions"]
    assert len(recent) == 8
    assert any(row["points"] == 0 and row["task_title"] == "Return the library books" for row in recent)
    assert sum(row["points"] for row in recent) == 41  # book credits, including zeros and the penalty

    domains_verified = client.get("/api/summary/domains", params={"credit": "verified"}).json()
    assert (domains_verified["totals"]["completed_tasks"], domains_verified["totals"]["verified_completions"]) == (4, 1)
    assert domains_verified["totals"]["total_points"] == 2
    assert domains_verified["totals"]["verified_points"] == 2

    maintenance = client.get("/api/summary/maintenance").json()
    assert (maintenance["counts"]["completed_tasks"], maintenance["counts"]["verified_completions"]) == (4, 1)
    assert maintenance["points_by_category"]["physical"] == 6
    assert maintenance["points_by_category"]["mental"] == 20
    assert maintenance["verified_points_by_category"]["physical"] == 2
    assert maintenance["self_verified_points_by_category"]["mental"] == 35
    assert len(maintenance["recent_completions"]) == 8

    maintenance_verified = client.get("/api/summary/maintenance", params={"credit": "verified"}).json()
    assert (maintenance_verified["counts"]["completed_tasks"], maintenance_verified["counts"]["verified_completions"]) == (4, 1)
    assert maintenance_verified["points_by_category"]["physical"] == 2
    assert maintenance_verified["points_by_category"]["mental"] == 0


def test_repeated_completions_are_each_counted_in_the_tree_and_node_detail(clean_db, owner_app):
    """Totals are summed per task and credit state, so every row in a group must still count."""
    db = clean_db
    lift_id, form_id = (
        db.query("INSERT INTO public.tags (name, category) VALUES (%s, 'physical') RETURNING id", (name,))[0]["id"]
        for name in ("Lifting", "Form")
    )
    task_id = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) VALUES ('Lift', 'physical', true, 1)"
        " RETURNING id"
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s), (%s, %s)",
             (task_id, lift_id, task_id, form_id))
    for day, points, state in ((1, 10, "verified"), (2, 10, "verified"), (3, 5, "verified"),
                               (4, 3, "unverified"), (5, -4, "verified"), (6, 0, "verified")):
        db.query(
            "INSERT INTO public.task_completions (task_id, points, credit_state, completed_at, source)"
            " VALUES (%s, %s, %s, make_timestamptz(2026, 1, %s, 12, 0, 0, 'UTC'), 'mcp')",
            (task_id, points, state, day),
        )

    root = owner_app.get("/api/skill-tree").json()
    physical = _find_child(root, "Physical")
    lifting = _find_child(physical, "Lifting")
    detail = owner_app.get(f"/api/skill-tree/nodes/{lift_id}").json()

    for node, share in ((root, 1), (physical, 1), (lifting, 0.5), (detail, 0.5)):
        assert node["points"] == 24 * share
        assert node["verified_points"] == 21 * share
        assert node["unverified_points"] == 3 * share
        assert (node["completed_tasks"], node["verified_completions"]) == (4, 3)
        # Neither the later penalty nor the later zero-point check-in moves recency.
        assert node["last_completed_at"].startswith("2026-01-04")

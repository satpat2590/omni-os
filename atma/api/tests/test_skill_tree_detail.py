"""Tests for enriched /api/skill-tree rollups and node/category drill-down endpoints (OMNI-256)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from psycopg2.extras import Json

from utils.dharma import build_domain_summary_payload, build_maintenance_snapshot_payload
from utils.skill_tree import build_skill_tree_node_detail, build_skill_tree_payload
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


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _find_child(node: dict, name: str) -> dict:
    return next(child for child in node["children"] if child["name"] == name)


def _conforms(document: dict, name: str, value: dict) -> None:
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=str)
    assert not errors, (name, [err.message for err in errors[:3]])


def _seed_tree_hierarchy(db):
    """Create a rich hierarchy with timestamps, multi-tag active tasks, routines, errands, and another owner."""
    strength_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Strength Training', 'physical') RETURNING id"
    )[0]["id"]
    squats_id = db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id) VALUES ('Squats', 'physical', %s) RETURNING id",
        (strength_id,),
    )[0]["id"]
    deadlift_id = db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id) VALUES ('Deadlift', 'physical', %s) RETURNING id",
        (strength_id,),
    )[0]["id"]
    cardio_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Cardio', 'physical') RETURNING id"
    )[0]["id"]
    reading_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Reading', 'mental') RETURNING id"
    )[0]["id"]
    dormant_id = db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Dormant', 'mental') RETURNING id"
    )[0]["id"]

    t0 = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 5, 2, 12, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 5, 3, 15, 30, tzinfo=timezone.utc)
    t3 = datetime(2026, 5, 4, 18, 45, tzinfo=timezone.utc)
    t_future_zero = datetime(2026, 5, 10, 9, 0, tzinfo=timezone.utc)

    # Active routine linked to BOTH Squats and Deadlift (must count once on Strength Training & Physical!)
    t_combo = db.query(
        "INSERT INTO public.tasks (title, category, is_active, is_recurring, routine, assigned_to) "
        "VALUES ('Lower body session', 'physical', true, true, %s, 1) RETURNING id",
        (Json({"kind": "weekly", "count": 3, "timezone": "UTC"}),),
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s), (%s, %s)", (t_combo, squats_id, t_combo, deadlift_id))

    # Active one-off linked to Squats (standard)
    t_squat_active = db.query(
        "INSERT INTO public.tasks (title, category, is_active, due_date, assigned_to) "
        "VALUES ('Squat PR attempt', 'physical', true, %s, 1) RETURNING id",
        (datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc),),
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_squat_active, squats_id))

    # Archived task under Squats with verified (10 pts at t2) and unverified (6 pts at t0) completions
    t_squat_done = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Volume squats', 'physical', false, 1) RETURNING id"
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_squat_done, squats_id))
    c_squat_old = db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at, notes) "
        "VALUES (%s, 6, 'unverified', 'mcp', %s, 'warm up') RETURNING id",
        (t_squat_done, t0),
    )[0]["id"]
    c_squat_ver = db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at, notes) "
        "VALUES (%s, 10, 'verified', 'verifier', %s, 'whoop match') RETURNING id",
        (t_squat_done, t2),
    )[0]["id"]

    # Verified_only task directly under Strength Training with self_verified 12 pts at t1
    t_gated = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to, verification) "
        "VALUES ('Heavy pulls', 'physical', false, 1, %s) RETURNING id",
        (Json({"credit_mode": "verified_only"}),),
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_gated, strength_id))
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at) "
        "VALUES (%s, 12, 'self_verified', 'self_report', %s)",
        (t_gated, t1),
    )

    # Untagged active task in physical + earning completion at t3 (newest in physical & root!)
    t_untagged_phys = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Stretch mobility', 'physical', true, 1) RETURNING id"
    )[0]["id"]
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at) "
        "VALUES (%s, 8, 'self_verified', 'self_report', %s)",
        (t_untagged_phys, t3),
    )

    # Zero-point completion on Dormant at a newer timestamp — must NOT set last_completed_at!
    t_dormant_zero = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Zero check-in', 'mental', false, 1) RETURNING id"
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_dormant_zero, dormant_id))
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at) "
        "VALUES (%s, 0, 'verified', 'self_report', %s)",
        (t_dormant_zero, t_future_zero),
    )

    # Active mental task under Reading (no completions yet)
    t_read = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Read philosophy', 'mental', true, 1) RETURNING id"
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_read, reading_id))

    # Active errand — must NOT count toward root active_tasks or last_completed_at
    t_errand = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Buy groceries', 'errand', true, 1) RETURNING id"
    )[0]["id"]
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at) "
        "VALUES (%s, 0, 'verified', 'self_report', %s)",
        (t_errand, t_future_zero),
    )

    # Another user's task in physical/Squats — must be excluded when owner_id=1!
    other_user = db.query("INSERT INTO public.users (name) VALUES ('other-agent') RETURNING id")[0]["id"]
    t_other = db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Other user squat', 'physical', true, %s) RETURNING id",
        (other_user,),
    )[0]["id"]
    db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (t_other, squats_id))
    db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source, completed_at) "
        "VALUES (%s, 50, 'verified', 'verifier', %s)",
        (t_other, datetime(2026, 5, 9, 0, 0, tzinfo=timezone.utc)),
    )

    return {
        "strength_id": strength_id,
        "squats_id": squats_id,
        "deadlift_id": deadlift_id,
        "cardio_id": cardio_id,
        "reading_id": reading_id,
        "dormant_id": dormant_id,
        "t_combo": t_combo,
        "t_squat_active": t_squat_active,
        "t_squat_done": t_squat_done,
        "t_gated": t_gated,
        "t_untagged_phys": t_untagged_phys,
        "t_read": t_read,
        "t_errand": t_errand,
        "t_other": t_other,
        "c_squat_old": c_squat_old,
        "c_squat_ver": c_squat_ver,
        "t0": t0,
        "t1": t1,
        "t2": t2,
        "t3": t3,
    }


def test_skill_tree_enrichment_rollups_and_active_dedup(clean_db):
    ids = _seed_tree_hierarchy(clean_db)
    tree = build_skill_tree_payload(credit="all", owner_id=1)

    # Root: 4 active non-errand owner tasks (t_combo, t_squat_active, t_untagged_phys, t_read);
    # excludes t_errand and excludes other-agent's t_other.
    assert tree["active_tasks"] == 4
    assert tree["last_completed_at"] == ids["t3"].isoformat()

    phys = _find_child(tree, "Physical")
    assert phys["tag_id"] is None
    assert phys["category"] == "physical"
    # Physical active tasks: t_combo (counted ONCE despite 2 tags), t_squat_active, t_untagged_phys = 3
    assert phys["active_tasks"] == 3
    assert phys["last_completed_at"] == ids["t3"].isoformat()

    strength = _find_child(phys, "Strength Training")
    assert strength["tag_id"] == ids["strength_id"]
    assert strength["category"] == "physical"
    assert strength["path"] == "Strength Training"
    # Strength active tasks: t_combo (linked to Squats + Deadlift -> deduplicated to 1) + t_squat_active = 2
    assert strength["active_tasks"] == 2
    # Strength direct completion at t1, child Squats completion at t2 -> max is t2
    assert strength["last_completed_at"] == ids["t2"].isoformat()

    squats = _find_child(strength, "Squats")
    assert squats["tag_id"] == ids["squats_id"]
    assert squats["category"] == "physical"
    assert squats["path"] == "Strength Training/Squats"
    assert squats["active_tasks"] == 2  # t_combo + t_squat_active
    assert squats["last_completed_at"] == ids["t2"].isoformat()

    deadlift = _find_child(strength, "Deadlift")
    assert deadlift["tag_id"] == ids["deadlift_id"]
    assert deadlift["category"] == "physical"
    assert deadlift["active_tasks"] == 1  # t_combo
    assert deadlift["last_completed_at"] is None

    cardio = _find_child(phys, "Cardio")
    assert cardio["tag_id"] == ids["cardio_id"]
    assert cardio["category"] == "physical"
    assert cardio["active_tasks"] == 0
    assert cardio["last_completed_at"] is None

    mental = _find_child(tree, "Mental")
    assert mental["tag_id"] is None
    assert mental["active_tasks"] == 1  # t_read
    # Zero-point completion on Dormant does not set last_completed_at
    assert mental["last_completed_at"] is None
    dormant = _find_child(mental, "Dormant")
    assert dormant["completed_tasks"] == 0
    assert dormant["last_completed_at"] is None

    errand = _find_child(tree, "Errand")
    assert errand["tag_id"] is None
    assert errand["active_tasks"] == 1
    assert errand["completed_tasks"] == 0
    assert errand["last_completed_at"] is None


def test_skill_tree_node_and_category_detail_rollups_credit_and_owner_scope(clean_db):
    ids = _seed_tree_hierarchy(clean_db)

    # Leaf node detail: Squats (owner_id=1 excludes other-agent's 50-pt task!)
    squats_all = build_skill_tree_node_detail(tag_id=ids["squats_id"], credit="all", owner_id=1)
    assert squats_all is not None
    assert squats_all["kind"] == "tag"
    assert squats_all["tag_id"] == ids["squats_id"]
    assert squats_all["name"] == "Squats"
    assert squats_all["category"] == "physical"
    assert squats_all["path"] == "Strength Training/Squats"
    assert squats_all["points"] == 16  # 10 verified + 6 unverified
    assert squats_all["verified_points"] == 10
    assert squats_all["self_verified_points"] == 0
    assert squats_all["unverified_points"] == 6
    assert squats_all["completed_tasks"] == 2
    assert squats_all["verified_completions"] == 1
    assert squats_all["last_completed_at"] == ids["t2"].isoformat()
    assert {t["id"] for t in squats_all["active_tasks"]} == {ids["t_combo"], ids["t_squat_active"]}
    combo_summary = next(t for t in squats_all["active_tasks"] if t["id"] == ids["t_combo"])
    assert combo_summary["kind"] == "routine"
    assert combo_summary["is_active"] is True
    assert combo_summary["progress"] is not None
    assert combo_summary["progress"]["target"] == 3
    assert len(combo_summary["soul_tree_paths"]) == 2
    squat_summary = next(t for t in squats_all["active_tasks"] if t["id"] == ids["t_squat_active"])
    assert squat_summary["kind"] == "task"
    assert squat_summary["progress"] is None
    assert squat_summary["due_date"] == "2026-05-20T12:00:00+00:00"
    assert [c["id"] for c in squats_all["recent_completions"]] == [ids["c_squat_ver"], ids["c_squat_old"]]
    assert squats_all["recent_completions"][0]["task_title"] == "Volume squats"
    assert squats_all["recent_completions"][0]["source"] == "verifier"

    # Parent node detail: Strength Training rolls up direct (t_gated) + Squats + Deadlift
    strength_all = build_skill_tree_node_detail(tag_id=ids["strength_id"], credit="all", owner_id=1)
    assert strength_all is not None
    assert strength_all["kind"] == "tag"
    assert strength_all["path"] == "Strength Training"
    # t_gated (12 self_verified, verified_only -> 0 eff) + Squats (10 ver + 6 unver) = 16 eff
    assert strength_all["points"] == 16
    assert strength_all["verified_points"] == 10
    assert strength_all["self_verified_points"] == 12
    assert strength_all["unverified_points"] == 6
    assert strength_all["completed_tasks"] == 3
    assert strength_all["verified_completions"] == 1
    assert strength_all["last_completed_at"] == ids["t2"].isoformat()
    # Active tasks deduplicated across Squats + Deadlift
    assert [t["id"] for t in strength_all["active_tasks"]] == [ids["t_squat_active"], ids["t_combo"]]
    assert len(strength_all["recent_completions"]) == 3

    # Credit filters on node detail
    strength_trusted = build_skill_tree_node_detail(tag_id=ids["strength_id"], credit="trusted", owner_id=1)
    assert strength_trusted["points"] == 10  # drops unverified 6; gated 12 stays 0
    assert strength_trusted["unverified_points"] == 6
    strength_verified = build_skill_tree_node_detail(tag_id=ids["strength_id"], credit="verified", owner_id=1)
    assert strength_verified["points"] == 10

    # Limit parameter caps recent_completions without affecting rollups
    limited = build_skill_tree_node_detail(tag_id=ids["strength_id"], credit="all", owner_id=1, limit=1)
    assert len(limited["recent_completions"]) == 1
    assert limited["recent_completions"][0]["id"] == ids["c_squat_ver"]
    assert limited["points"] == 16
    assert limited["completed_tasks"] == 3

    # Category detail: Physical includes untagged task (t_untagged_phys) + Strength subtree
    phys_all = build_skill_tree_node_detail(category="physical", credit="all", owner_id=1)
    assert phys_all is not None
    assert phys_all["kind"] == "category"
    assert phys_all["tag_id"] is None
    assert phys_all["name"] == "Physical"
    assert phys_all["category"] == "physical"
    assert phys_all["path"] == ""
    assert phys_all["points"] == 24  # 10 ver + 6 unver + 0 gated + 8 untagged self_verified
    assert phys_all["verified_points"] == 10
    assert phys_all["self_verified_points"] == 20  # 12 gated + 8 untagged
    assert phys_all["unverified_points"] == 6
    assert phys_all["completed_tasks"] == 4
    assert phys_all["verified_completions"] == 1
    assert phys_all["last_completed_at"] == ids["t3"].isoformat()
    assert {t["id"] for t in phys_all["active_tasks"]} == {
        ids["t_combo"],
        ids["t_squat_active"],
        ids["t_untagged_phys"],
    }
    assert len(phys_all["recent_completions"]) == 4

    phys_trusted = build_skill_tree_node_detail(category="physical", credit="trusted", owner_id=1)
    assert phys_trusted["points"] == 18  # 10 ver + 8 untagged self_verified
    phys_verified = build_skill_tree_node_detail(category="physical", credit="verified", owner_id=1)
    assert phys_verified["points"] == 10

    # Unknown tag returns None
    assert build_skill_tree_node_detail(tag_id=999999, owner_id=1) is None


def test_multi_tag_split_matches_skill_tree_rollup(clean_db):
    """A task linked across two sibling branches splits points identically in tree and detail."""
    a_id = clean_db.query("INSERT INTO public.tags (name, category) VALUES ('Alpha', 'physical') RETURNING id")[0]["id"]
    b_id = clean_db.query("INSERT INTO public.tags (name, category) VALUES ('Beta', 'physical') RETURNING id")[0]["id"]
    tid = clean_db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) VALUES ('Split drill', 'physical', true, 1) RETURNING id"
    )[0]["id"]
    clean_db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s), (%s, %s)", (tid, a_id, tid, b_id))
    clean_db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source) VALUES (%s, 10, 'verified', 'verifier')",
        (tid,),
    )

    tree = build_skill_tree_payload(owner_id=1)
    phys = _find_child(tree, "Physical")
    alpha_node = _find_child(phys, "Alpha")
    alpha_detail = build_skill_tree_node_detail(tag_id=a_id, owner_id=1)
    assert alpha_node["points"] == alpha_detail["points"] == 5
    assert alpha_node["verified_points"] == alpha_detail["verified_points"] == 5
    assert alpha_node["completed_tasks"] == alpha_detail["completed_tasks"] == 1
    assert alpha_node["active_tasks"] == len(alpha_detail["active_tasks"]) == 1


def test_two_category_check_in_shares_points_and_every_view_agrees(clean_db):
    """Yoga sits in Physical with a second home in Mental: each gets half, and the total stays the same."""
    tag = lambda name, category: clean_db.query(
        "INSERT INTO public.tags (name, category) VALUES (%s, %s) RETURNING id", (name, category))[0]["id"]
    move, calm, run = tag("Movement", "physical"), tag("Mindfulness", "mental"), tag("Running", "physical")

    def task(title, tag_ids, *points):
        tid = clean_db.query("INSERT INTO public.tasks (title, category, is_active, assigned_to)"
                             " VALUES (%s, 'physical', true, 1) RETURNING id", (title,))[0]["id"]
        for tag_id in tag_ids:
            clean_db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (tid, tag_id))
        for value, state in points:
            clean_db.query("INSERT INTO public.task_completions (task_id, points, credit_state, source)"
                           " VALUES (%s, %s, %s, 'self_report')", (tid, value, state))
        return tid

    yoga = task("Yoga", [move, calm], (10, "verified"), (5, "unverified"))
    task("Beach run with breathing", [move, run, calm], (10, "self_verified"))
    task("Stretch", [], (4, "unverified"))

    tree = build_skill_tree_payload(owner_id=1)
    physical, mental = _find_child(tree, "Physical"), _find_child(tree, "Mental")
    assert tree["points"] == 29 and tree["completed_tasks"] == 4 and tree["verified_completions"] == 1
    assert physical["points"] == 18.17 and mental["points"] == 10.83  # 7.5 + 6.67 + 4 untagged; 7.5 + 3.33
    assert mental["points"] == sum(child["points"] for child in mental["children"])
    assert mental["completed_tasks"] == 3 and mental["verified_points"] == 5

    summary = build_domain_summary_payload(owner_id=1)
    domains = {row["category"]: row for row in summary["domains"]}
    snapshot = build_maintenance_snapshot_payload(owner_id=1)
    for category, node in (("physical", physical), ("mental", mental)):
        detail = build_skill_tree_node_detail(category=category, owner_id=1)
        for key in ("points", "verified_points", "self_verified_points", "unverified_points"):
            assert detail[key] == node[key]
            assert domains[category]["total_points" if key == "points" else key] == node[key]
            assert snapshot[f"{key}_by_category"][category] == node[key]
        for key in ("completed_tasks", "verified_completions", "last_completed_at"):
            assert detail[key] == node[key]
        assert domains[category]["completed_tasks"] == node["completed_tasks"]
        assert yoga in [row["id"] for row in detail["active_tasks"]]
    assert summary["totals"]["total_points"] == 29
    assert summary["totals"]["completed_tasks"] == 4 and summary["totals"]["verified_completions"] == 1
    assert snapshot["counts"]["verified_completions"] == 1


def _find_path(node, *names):
    for name in names:
        node = _find_child(node, name)
    return node


@pytest.mark.asyncio
async def test_a_two_home_node_shows_in_both_places_without_counting_twice(clean_db, bridge):
    """Yoga is one node: Physical holds it, Mindfulness lists it as linked, and the totals count it once."""
    from utils import governance
    from utils.data import TaskCreate

    yoga = governance.create(TaskCreate(title="Yoga", priority=2), 1, 1)
    # A style of yoga made later gets a lower place in tag order than its second home: order must not matter.
    with clean_db.cursor() as cur:
        from utils import router
        flow_tag = router.resolve_tree_tag(cur, "physical", ["Movement", "Yoga", "Vinyasa and Power Yoga"])
    flow = governance.create(TaskCreate(title="Flow hour", tag_id=flow_tag, priority=2), 1, 1)
    once = governance.create(TaskCreate(title="Yoga for the back", tag_id=yoga["classification"]["tag_id"], priority=2), 1, 1)
    governance.reclassify(once["id"], "set", tag_id=once["classification"]["tag_id"], second_home=False)
    for row in (yoga, flow, once):
        clean_db.query("INSERT INTO public.task_completions (task_id, points, credit_state, source)"
                       " VALUES (%s, 10, 'verified', 'verifier')", (row["id"],))

    tree = build_skill_tree_payload(owner_id=1)
    node = _find_path(tree, "Physical", "Movement", "Yoga")
    focus = _find_path(tree, "Mental", "Mindfulness and Focus")
    assert tree["points"] == 30 and node["points"] == 20 and focus["points"] == 10
    assert sum(child["points"] for child in tree["children"]) == 30
    assert focus["children"] == []  # a linked node is not a child: nothing is added twice
    home = node["second_home"]
    assert (home["category"], home["path"], home["tag_id"]) == ("mental", ["Mindfulness and Focus"], focus["tag_id"])
    assert home["points"] == home["verified_points"] == 10 and home["unverified_points"] == 0
    [linked] = focus["linked"]
    assert (linked["tag_id"], linked["name"], linked["category"]) == (node["tag_id"], "Yoga", "physical")
    assert linked["points"] == 10 and linked["completed_tasks"] == 2 and linked["active_tasks"] == 2
    assert linked["last_completed_at"] and linked["path"] == "Movement/Yoga"
    # A style inherits the second home and shows its own share; the parent that has none shows nothing.
    style = _find_path(node, "Vinyasa and Power Yoga")
    assert style["second_home"]["points"] == 5 and "linked" not in style
    assert "second_home" not in _find_path(tree, "Physical", "Movement")

    detail = build_skill_tree_node_detail(tag_id=node["tag_id"], owner_id=1)
    assert detail["second_home"] == home and detail["points"] == node["points"]
    assert build_skill_tree_node_detail(tag_id=focus["tag_id"], owner_id=1)["second_home"] is None
    shown = {t["id"]: t["soul_tree_paths"] for t in detail["active_tasks"]}
    assert [p["category"] for p in shown[flow["id"]]] == ["physical", "mental"]
    assert shown[flow["id"]][0]["second_home"] == {"category": "mental", "path": ["Mindfulness and Focus"], "linked": True}
    assert len(shown[once["id"]]) == 1 and shown[once["id"]][0]["second_home"]["linked"] is False

    # The bridge: lists carry the paths too, and every shape matches the API document.
    _, token = connections.issue("observer", ["read"])
    headers = {"Authorization": f"Bearer {token}"}
    schema = bridge.openapi_document()
    def check(name, value):
        Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": schema["components"]}).validate(value)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(bridge.build_server(), {})),
                               base_url="http://127.0.0.1:8765", headers=headers)
    async with client as http:
        tasks = {t["id"]: t for t in (await http.get("/api/tasks")).json()}
        for row in tasks.values():
            check("Task", row)
        assert tasks[flow["id"]]["soul_tree_paths"] == shown[flow["id"]]
        assert (await http.get(f"/api/tasks/{once['id']}")).json()["soul_tree_paths"] == shown[once["id"]]
        history = {c["task_id"]: c for c in (await http.get("/api/completions")).json()}
        for row in history.values():
            check("Completion", row)
        assert history[flow["id"]]["task_categories"] == ["physical", "mental"]
        assert history[once["id"]]["task_categories"] == ["physical"]
        check("SkillTree", (await http.get("/api/skill-tree")).json())
        check("SkillTreeNodeDetail", (await http.get(f"/api/skill-tree/nodes/{node['tag_id']}")).json())


def test_rest_skill_tree_detail_endpoints(clean_db, owner_app):
    ids = _seed_tree_hierarchy(clean_db)
    client = owner_app

    r_node = client.get(f"/api/skill-tree/nodes/{ids['squats_id']}", params={"credit": "verified", "limit": 2})
    assert r_node.status_code == 200
    body = r_node.json()
    assert body["kind"] == "tag"
    assert body["tag_id"] == ids["squats_id"]
    assert body["points"] == 10  # the owner's, without the 50 from another user's task
    assert len(body["recent_completions"]) == 2

    r_cat = client.get("/api/skill-tree/categories/physical", params={"credit": "trusted"})
    assert r_cat.status_code == 200
    assert r_cat.json()["kind"] == "category"
    assert r_cat.json()["category"] == "physical"

    assert client.get("/api/skill-tree/nodes/999999").status_code == 404
    assert client.get(f"/api/skill-tree/nodes/{ids['squats_id']}", params={"limit": 0}).status_code == 422
    assert client.get(f"/api/skill-tree/nodes/{ids['squats_id']}", params={"bogus": "1"}).status_code == 422


@pytest.mark.asyncio
async def test_bridge_rest_mcp_attribution_verdict_and_openapi_conformance(clean_db, bridge):
    """Bridge REST & MCP detail endpoints enforce auth, owner scope, attribution (connection_name), and OpenAPI schema."""
    parent_id = clean_db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Strength Training', 'physical') RETURNING id"
    )[0]["id"]
    leaf_id = clean_db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id) VALUES ('Squats', 'physical', %s) RETURNING id",
        (parent_id,),
    )[0]["id"]
    policy = {"accept": ["owner", "agent"], "agent": {"sources": ["whoop"], "min_duration": 20}}
    task_id = clean_db.query(
        "INSERT INTO public.tasks (title, category, priority, is_active, assigned_to, verification) "
        "VALUES ('Back squats', 'physical', 3, true, 1, %s) RETURNING id",
        (Json(policy),),
    )[0]["id"]
    clean_db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (task_id, leaf_id))

    # Other owner's task must never leak on the bridge
    other_id = clean_db.query("INSERT INTO public.users (name) VALUES ('someone-else') RETURNING id")[0]["id"]
    other_task = clean_db.query(
        "INSERT INTO public.tasks (title, category, is_active, assigned_to) "
        "VALUES ('Private squat', 'physical', true, %s) RETURNING id",
        (other_id,),
    )[0]["id"]
    clean_db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (other_task, leaf_id))
    clean_db.query(
        "INSERT INTO public.task_completions (task_id, points, credit_state, source) VALUES (%s, 99, 'verified', 'verifier')",
        (other_task,),
    )

    _, read_tok = connections.issue("observer", ["read"])
    _, bot_tok = connections.issue("grok-bot", ["check_in"])
    _, owner_tok = connections.issue("owner-app", ["confirm"])

    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        # Requires auth
        assert (await http.get(f"/api/skill-tree/nodes/{leaf_id}")).status_code == 401
        assert (await http.get("/api/skill-tree/categories/physical")).status_code == 401

        # Complete via grok-bot connection -> verdict needs_owner, connection_name='grok-bot'
        done = await http.post(
            f"/api/tasks/{task_id}/complete",
            json={"notes": "3x5 solid"},
            headers=_auth(bot_tok),
        )
        assert done.status_code == 200, done.text
        cid = done.json()["completion_id"]

        # /api/completions exposes source + connection_name
        completions = (await http.get("/api/completions", headers=_auth(read_tok))).json()
        assert len(completions) == 1
        assert completions[0]["source"] == "rest"
        assert completions[0]["connection_name"] == "grok-bot"

        # Node detail on parent rolls up leaf completion with verdict + connection_name, excluding other owner
        r_node = await http.get(f"/api/skill-tree/nodes/{parent_id}", headers=_auth(read_tok))
        assert r_node.status_code == 200, r_node.text
        detail = r_node.json()
        assert detail["kind"] == "tag"
        assert detail["tag_id"] == parent_id
        assert detail["points"] == 10  # excludes other owner's 99
        assert detail["active_tasks"] == []  # one-off archived on completion; other owner excluded
        assert len(detail["recent_completions"]) == 1
        rec = detail["recent_completions"][0]
        assert rec["id"] == cid
        assert rec["source"] == "rest"
        assert rec["connection_name"] == "grok-bot"
        assert rec["verdict"] == "needs_owner"
        assert rec["credit_state"] == "unverified"

        # Confirm completion -> verdict becomes accepted, credit_state self_verified
        confirmed = await http.post(f"/api/completions/{cid}/confirm", headers=_auth(owner_tok))
        assert confirmed.status_code == 200
        r_cat = await http.get(
            "/api/skill-tree/categories/physical",
            params={"credit": "trusted", "limit": 10},
            headers=_auth(read_tok),
        )
        assert r_cat.status_code == 200, r_cat.text
        cat_detail = r_cat.json()
        assert cat_detail["points"] == 10
        assert cat_detail["recent_completions"][0]["verdict"] == "accepted"
        assert cat_detail["recent_completions"][0]["credit_state"] == "self_verified"
        assert cat_detail["recent_completions"][0]["connection_name"] == "grok-bot"

        # 404 and 422 checks
        assert (await http.get("/api/skill-tree/nodes/999999", headers=_auth(read_tok))).status_code == 404
        assert (
            await http.get(f"/api/skill-tree/nodes/{parent_id}", params={"limit": 101}, headers=_auth(read_tok))
        ).status_code == 422
        assert (
            await http.get("/api/skill-tree/categories/physical", params={"credit": "bad"}, headers=_auth(read_tok))
        ).status_code == 422
        assert (
            await http.get("/api/skill-tree/categories/physical", params={"extra": "x"}, headers=_auth(read_tok))
        ).status_code == 422

        # MCP twins return identical payloads
        for tool_name, args, expected in (
            ("atma_get_skill_tree_node", {"tag_id": parent_id, "credit": "trusted", "limit": 10}, (await http.get(f"/api/skill-tree/nodes/{parent_id}", params={"credit": "trusted", "limit": 10}, headers=_auth(read_tok))).json()),
            ("atma_get_skill_tree_category", {"category": "physical", "credit": "trusted", "limit": 10}, cat_detail),
        ):
            r_mcp = await http.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}},
                headers={"Accept": "application/json, text/event-stream", **_auth(read_tok)},
            )
            res = r_mcp.json()["result"]
            assert not res["isError"], res
            assert res["structuredContent"] == expected

        # OpenAPI schema conformance
        document = (await http.get("/api/openapi.json")).json()
        _conforms(document, "SkillTree", (await http.get("/api/skill-tree", headers=_auth(read_tok))).json())
        _conforms(document, "SkillTreeNodeDetail", detail)
        _conforms(document, "SkillTreeNodeDetail", cat_detail)
        _conforms(document, "Completion", completions[0])

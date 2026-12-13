"""Unit and real-Postgres integration tests for the Omni board dependency DAG."""
import argparse
import io
import json
import os
import uuid
from contextlib import redirect_stderr, redirect_stdout

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from omni_core import board as board_mod
from omni_core import board_graph
from omni_core.board import Board, BoardError

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")


# ---------------------------------------------------------------- pure graph unit tests


def _card(cid: int, *, status: str = "ready", priority: int = 3, assignee=None,
          title: str = "", scope: str = "base") -> dict:
    return {
        "id": cid,
        "title": title or f"Card {cid}",
        "status": status,
        "priority": priority,
        "assignee": assignee,
        "scope": scope,
    }


def test_would_create_cycle_self_direct_and_transitive():
    assert board_graph.would_create_cycle([], 1, 1) is True

    # 2 depends on 1; adding 1 depends on 2 is a direct cycle.
    edges = [(2, 1)]
    assert board_graph.would_create_cycle(edges, 1, 2) is True
    assert board_graph.would_create_cycle(edges, 2, 1) is False  # idempotent re-add

    # 3 -> 2 -> 1; adding 1 -> 3 is a 3-node transitive cycle, while 3 -> 1 is a valid shortcut.
    chain = [(2, 1), (3, 2)]
    assert board_graph.would_create_cycle(chain, 1, 3) is True
    assert board_graph.would_create_cycle(chain, 3, 1) is False

    # Diamond: 2 -> 1, 3 -> 1, 4 -> 2; adding 4 -> 3 is valid, adding 1 -> 4 cycles.
    diamond = [(2, 1), (3, 1), (4, 2)]
    assert board_graph.would_create_cycle(diamond, 4, 3) is False
    assert board_graph.would_create_cycle(diamond + [(4, 3)], 1, 4) is True


def test_topological_order_kahn_tie_breaking_and_cycle_error():
    cards = [
        _card(1, priority=3),
        _card(2, priority=1),
        _card(3, priority=2),
        _card(4, priority=2),
        _card(5, priority=1),
    ]
    # 2 depends on 1; 4 depends on 3; 5 depends on 1 and 4; 99 is out-of-set and ignored.
    edges = [(2, 1), (4, 3), (5, 1), (5, 4), (1, 99)]
    # Zero in-degree initially: 3 (p2) before 1 (p3).
    # Pop 3 -> unlocks 4 (p2); heap has (p2, 4), (p3, 1) -> pop 4.
    # Pop 1 -> unlocks 2 (p1) and 5 (p1); tie-break by id: 2 before 5.
    assert board_graph.topological_order(cards, edges) == [3, 4, 1, 2, 5]

    with pytest.raises(ValueError, match="cycle"):
        board_graph.topological_order(cards[:3], [(2, 1), (3, 2), (1, 3)])

    with pytest.raises(ValueError, match="cycle"):
        board_graph.topological_order(cards[:1], [(1, 1)])


def test_downstream_counts_transitive_diamond_and_closed_cards():
    # Diamond: 1 <- 2, 1 <- 3, {2, 3} <- 4, 4 <- 5 (done), 1 <- 6 (dropped)
    cards = [
        _card(1, status="ready"),
        _card(2, status="ready"),
        _card(3, status="backlog"),
        _card(4, status="blocked"),
        _card(5, status="done"),
        _card(6, status="dropped"),
    ]
    edges = [(2, 1), (3, 1), (4, 2), (4, 3), (5, 4), (6, 1)]
    counts = board_graph.downstream_counts(cards, edges)
    # 1 transitively unblocks {2, 3, 4} (deduplicated; excludes done 5 and dropped 6)
    assert counts == {1: 3, 2: 1, 3: 1, 4: 0, 5: 0, 6: 0}


def test_blocking_deps_and_runnable_cards_ranking():
    cards = [
        _card(1, status="done", priority=1),
        _card(2, status="ready", priority=4),            # unblocks 3, 4 -> count 2
        _card(3, status="ready", priority=1),            # blocked by 2
        _card(4, status="backlog", priority=1),          # blocked by 3
        _card(5, status="ready", priority=1),            # unblocks 0, p1
        _card(6, status="ready", priority=2),            # depends on done 1 -> runnable, unblocks 0, p2
        _card(7, status="ready", priority=2),            # tie with 6 -> higher id
        _card(8, status="ready", priority=1, assignee="codex"),  # claimed -> not runnable
        _card(9, status="in_progress", priority=1),      # not ready -> not runnable
    ]
    edges = [(3, 2), (4, 3), (6, 1)]
    by_id = {c["id"]: c for c in cards}

    assert board_graph.blocking_deps(6, by_id, edges) == []
    assert board_graph.blocking_deps(3, by_id, edges) == [2]

    runnable = board_graph.runnable_cards(cards, edges)
    assert [c["id"] for c in runnable] == [2, 5, 6, 7]
    assert [c["unblocks"] for c in runnable] == [2, 0, 0, 0]


def test_render_text_and_dot():
    assert board_graph.render_text([], []) == "(no cards)"

    cards = [
        _card(1, status="ready", priority=2, title='Foundation "core"'),
        _card(2, status="ready", priority=1, title="Downstream feature"),
    ]
    edges = [(2, 1)]

    text = board_graph.render_text(cards, edges)
    assert "OMNI-1" in text and "OMNI-2" in text
    assert text.index("OMNI-1") < text.index("OMNI-2")
    assert "[unblocks 1]" in text
    assert "[blocked by OMNI-1]" in text
    assert "depends_on: OMNI-1" in text
    assert "blocks:     OMNI-2" in text

    dot = board_graph.render_dot(cards, edges)
    assert dot.startswith("digraph omni_board {")
    assert '"OMNI-1" -> "OMNI-2";' in dot
    assert 'Foundation \\"core\\"' in dot
    assert dot.endswith("}")


def test_render_text_includes_domain_and_blocker_owner_details():
    cards = [
        {**_card(10, status="in_progress", priority=1, assignee="codex", title="Upstream blocker"), "domain": "soul-tree"},
        {**_card(11, status="ready", priority=2, title="Domain-only blocker"), "domain": "odin"},
        _card(12, status="ready", priority=2, assignee="pi", title="Assignee-only blocker"),
        {**_card(13, status="ready", priority=1, title="Waiting task"), "domain": "atma"},
    ]
    edges = [(13, 10), (13, 11), (13, 12)]

    text = board_graph.render_text(cards, edges)
    assert "soul-tree" in text
    assert "odin" in text
    assert "atma" in text
    assert "[blocked by OMNI-10 (soul-tree @codex), OMNI-11 (odin), OMNI-12 (@pi)]" in text


# ---------------------------------------------------------------- real Postgres integration tests


def _create_temp_db():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"omni_board_graph_test_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    return admin, name, dsn


def _drop_temp_db(admin, name):
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


@pytest.fixture()
def board_url():
    admin, name, dsn = _create_temp_db()
    try:
        Board(dsn, actor="test").migrate()
        yield dsn
    finally:
        _drop_temp_db(admin, name)


def test_migration_upgrades_existing_001_db_and_is_idempotent_with_empty_search_path():
    admin, name, dsn = _create_temp_db()
    try:
        sql_001 = (board_mod.MIGRATIONS / "001_board.sql").read_text()
        sql_002 = (board_mod.MIGRATIONS / "002_dependencies.sql").read_text()
        con = psycopg2.connect(dsn)
        with con:
            with con.cursor() as cur:
                cur.execute("create schema if not exists board")
                cur.execute(
                    "create table if not exists board.schema_migrations ("
                    "version text primary key, applied_at timestamptz not null default now())"
                )
                cur.execute(sql_001)
                cur.execute("insert into board.schema_migrations (version) values ('001_board')")
                cur.execute(
                    "insert into board.cards (title, created_by) values ('Existing card', 'test') returning id"
                )
                existing_id = cur.fetchone()[0]
        con.close()

        # Applying migrate() upgrades existing 001 DB cleanly (including any later migrations).
        applied = Board(dsn, actor="test").migrate()
        expected = sorted(p.name for p in board_mod.MIGRATIONS.glob("*.sql") if p.name != "001_board.sql")
        assert applied == expected
        assert "002_dependencies.sql" in applied
        assert Board(dsn, actor="test").migrate() == []

        # Re-running 002 raw SQL under empty search_path must be completely idempotent,
        # and the updated kind constraint must accept dep_added, dep_removed, and delegated.
        con = psycopg2.connect(dsn)
        with con:
            with con.cursor() as cur:
                cur.execute("set local search_path = ''")
                cur.execute(sql_002)
                for kind in ("dep_added", "dep_removed", "delegated"):
                    cur.execute(
                        "insert into board.events (card_id, os_user, actor, kind) values (%s, 'u', 'test', %s)",
                        (existing_id, kind),
                    )
        con.close()
    finally:
        _drop_temp_db(admin, name)


def test_depend_undepend_show_and_cycle_rejection(board_url):
    b = Board(board_url, actor="antigravity")
    c1 = b.add("Schema", status="ready", priority=2)
    c2 = b.add("Graph module", status="ready", priority=2)
    c3 = b.add("CLI wiring", status="ready", priority=2)
    c4 = b.add("Integration", status="ready", priority=2)

    # Self-loop rejected.
    with pytest.raises(BoardError, match="cannot depend on itself"):
        b.depend(c1["id"], c1["id"])

    # Missing card rejected.
    with pytest.raises(BoardError, match="no card OMNI-9999"):
        b.depend(c1["id"], 9999)
    with pytest.raises(BoardError, match="no card OMNI-9999"):
        b.depend(9999, c1["id"])

    # Add edges & verify idempotency.
    res = b.depend(c2["id"], c1["id"])
    assert res == {"card_id": c2["id"], "depends_on_id": c1["id"], "added": True}
    res_dup = b.depend(f"OMNI-{c2['id']}", f"OMNI-{c1['id']}")
    assert res_dup == {"card_id": c2["id"], "depends_on_id": c1["id"], "added": False}

    b.depend(c3["id"], c2["id"])
    b.depend(c4["id"], c2["id"])
    b.depend(c4["id"], c3["id"])  # diamond / transitive edge is valid

    # Direct 2-node cycle rejected.
    with pytest.raises(BoardError, match="cycle"):
        b.depend(c1["id"], c2["id"])

    # 3-node transitive cycle rejected.
    with pytest.raises(BoardError, match="cycle"):
        b.depend(c1["id"], c3["id"])

    # show() and dependencies() expose depends_on and blocks.
    shown_2 = b.show(c2["id"])
    assert shown_2["depends_on"] == [c1["id"]]
    assert shown_2["blocks"] == [c3["id"], c4["id"]]
    assert [e["kind"] for e in shown_2["events"]] == ["created", "dep_added"]

    deps_4 = b.dependencies(c4["id"])
    assert deps_4 == {
        "card_id": c4["id"],
        "depends_on": [c2["id"], c3["id"]],
        "blocks": [],
        "blocked_by": [c2["id"], c3["id"]],
    }

    # Undepend removes edge and records dep_removed; second call is idempotent.
    rem = b.undepend(c4["id"], c2["id"])
    assert rem == {"card_id": c4["id"], "depends_on_id": c2["id"], "removed": True}
    rem_again = b.undepend(c4["id"], c2["id"])
    assert rem_again == {"card_id": c4["id"], "depends_on_id": c2["id"], "removed": False}
    assert b.show(c4["id"])["depends_on"] == [c3["id"]]
    assert [e["kind"] for e in b.show(c4["id"])["events"]] == ["created", "dep_added", "dep_added", "dep_removed"]


def test_claim_blocks_unfinished_deps_force_override_and_unblocks_on_done(board_url):
    b = Board(board_url, actor="antigravity")
    upstream = b.add("Upstream prerequisite", status="ready", priority=2)
    downstream = b.add("Downstream task", status="ready", priority=1)
    forced_card = b.add("Urgent override", status="ready", priority=1)

    b.depend(downstream["id"], upstream["id"])
    b.depend(forced_card["id"], upstream["id"])

    # Blocked claim is refused with blocking card key.
    with pytest.raises(BoardError, match=f"OMNI-{upstream['id']}"):
        b.claim(downstream["id"])

    # --force overrides and records forced_deps in the claimed event.
    claimed_forced = b.claim(forced_card["id"], force=True)
    assert claimed_forced["status"] == "in_progress"
    forced_events = b.show(forced_card["id"])["events"]
    assert forced_events[-1]["kind"] == "claimed"
    assert forced_events[-1]["data"]["forced_deps"] == [upstream["id"]]

    # Finishing upstream unblocks downstream for normal claim.
    b.claim(upstream["id"])
    b.move(upstream["id"], "done")
    claimed_downstream = b.claim(downstream["id"], branch="agent/antigravity/downstream")
    assert claimed_downstream["status"] == "in_progress"
    assert "forced_deps" not in b.show(downstream["id"])["events"][-1]["data"]


def test_next_prioritizes_fan_out_unblock_card_and_respects_scope(board_url):
    b = Board(board_url, actor="antigravity")
    leaf_p1 = b.add("High-priority leaf", scope="base", priority=1, status="ready")
    root_p3 = b.add("Low-priority bottleneck", scope="base", priority=3, status="ready")
    child_a = b.add("Child A", scope="base", priority=2, status="ready")
    child_b = b.add("Child B", scope="base", priority=2, status="ready")
    inst_dep = b.add("Instance blocker", scope="instance", priority=2, status="ready")
    base_blocked_by_inst = b.add("Base waiting on instance", scope="base", priority=1, status="ready")

    b.depend(child_a["id"], root_p3["id"])
    b.depend(child_b["id"], root_p3["id"])
    b.depend(base_blocked_by_inst["id"], inst_dep["id"])

    # root_p3 (unblocks 2) ranks ahead of leaf_p1 (unblocks 0) despite lower priority number!
    nxt = b.next_cards(scope="base")
    assert [c["id"] for c in nxt] == [root_p3["id"], leaf_p1["id"]]
    assert nxt[0]["unblocks"] == 2
    # base_blocked_by_inst is excluded because its instance dependency isn't done.
    assert base_blocked_by_inst["id"] not in [c["id"] for c in nxt]

    # Moving root_p3 to done unblocks child_a and child_b.
    b.claim(root_p3["id"])
    b.move(root_p3["id"], "done")
    nxt_after = b.next_cards(scope="base")
    assert [c["id"] for c in nxt_after] == [leaf_p1["id"], child_a["id"], child_b["id"]]


def test_cli_depend_undepend_graph_next_and_claim_force(board_url, monkeypatch):
    monkeypatch.setenv("OMNI_BOARD_URL", board_url)
    monkeypatch.setenv("OMNI_AGENT", "antigravity")
    parser = argparse.ArgumentParser()
    board_mod.add_arguments(parser)

    def cli(*argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = board_mod.run(parser.parse_args(list(argv)))
        return code, out.getvalue(), err.getvalue()

    code, out, _ = cli("add", "Root task", "--ready", "--priority", "3", "--json")
    assert code == 0
    c1 = json.loads(out)["id"]

    code, out, _ = cli("add", "Child task", "--ready", "--priority", "1", "--json")
    assert code == 0
    c2 = json.loads(out)["id"]

    code, out, _ = cli("depend", str(c2), "--on", str(c1))
    assert code == 0 and f"OMNI-{c2} depends on OMNI-{c1}" in out

    # Blocked claim exits 2 with clear message; --force exits 0.
    code, _, err = cli("claim", str(c2))
    assert code == 2 and f"OMNI-{c1}" in err

    # next --json returns only c1 with unblocks == 1.
    code, out, _ = cli("next", "--json")
    assert code == 0
    nxt = json.loads(out)
    assert [c["id"] for c in nxt] == [c1]
    assert nxt[0]["unblocks"] == 1

    # graph text, dot, json formats.
    code, out, _ = cli("graph", "--format", "text")
    assert code == 0 and f"OMNI-{c1}" in out and f"OMNI-{c2}" in out
    assert out.index(f"OMNI-{c1}") < out.index(f"OMNI-{c2}")

    code, out, _ = cli("graph", "--format", "dot")
    assert code == 0 and f'"OMNI-{c1}" -> "OMNI-{c2}";' in out

    code, out, _ = cli("graph", "--format", "json")
    assert code == 0
    g = json.loads(out)
    assert g["order"] == [c1, c2]
    assert g["edges"] == [{"card_id": c2, "depends_on_id": c1}]
    assert g["runnable"] == [c1]

    # show displays dependencies in text mode.
    code, out, _ = cli("show", str(c2))
    assert code == 0 and f"depends on: OMNI-{c1}" in out

    # claim --force succeeds.
    code, out, _ = cli("claim", str(c2), "--force", "--json")
    assert code == 0 and json.loads(out)["status"] == "in_progress"

    # undepend works via CLI.
    code, out, _ = cli("undepend", str(c2), "--on", str(c1))
    assert code == 0 and f"OMNI-{c2} no longer depends on OMNI-{c1}" in out

"""The development board on a real Postgres: one claimant per card, history no agent can forge.

Runs against a brand-new database on OMNI_TEST_SERVER_URL (a local server only) and drops it after.
Skips without one.
"""
import argparse
import io
import json
import os
import threading
import uuid
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from omni_core import board as board_mod
from omni_core.board import Board, BoardError

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")


def test_dsn_requires_omni_board_url(monkeypatch):
    """Every entry point uses OMNI_BOARD_URL. The instance database is not a board."""
    monkeypatch.delenv("OMNI_BOARD_URL", raising=False)
    monkeypatch.delenv("OMNI_BOARD_OWNER_URL", raising=False)
    monkeypatch.setenv("OMNI_DATABASE_URL", "postgresql://localhost/omni")
    with pytest.raises(BoardError, match="^board not configured$"):
        board_mod.dsn()
    with pytest.raises(BoardError, match="^board not configured$"):
        board_mod.owner_dsn()
    monkeypatch.setenv("OMNI_BOARD_URL", "postgresql://localhost/board")
    assert board_mod.dsn() == "postgresql://localhost/board"
    assert board_mod.owner_dsn() == "postgresql://localhost/board"
    monkeypatch.setenv("OMNI_BOARD_OWNER_URL", "postgresql://localhost/board-owner")
    assert board_mod.owner_dsn() == "postgresql://localhost/board-owner"


@pytest.fixture(scope="module")
def url():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"omni_board_test_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    assert Board(dsn, actor="test").migrate() == sorted(p.name for p in board_mod.MIGRATIONS.glob("*.sql"))
    yield dsn
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


def as_(url, who):
    return Board(url, actor=who)


def test_migrate_is_idempotent(url):
    assert as_(url, "test").migrate() == []


def test_a_card_has_one_claimant_and_only_it_moves_the_card(url):
    claude, codex = as_(url, "claude-code"), as_(url, "codex")
    card = claude.add("Fix migration 003 categories", scope="base", priority=2)
    assert card["status"] == "backlog" and card["created_by"] == "claude-code"

    claimed = codex.claim(card["id"], branch="agent/codex/omni-1")
    assert claimed["assignee"] == "codex" and claimed["status"] == "in_progress"
    with pytest.raises(BoardError, match="claimed by codex"):
        claude.claim(card["id"])
    assert codex.claim(f"OMNI-{card['id']}")["assignee"] == "codex"          # re-claim by the holder is fine
    with pytest.raises(BoardError, match="held by codex"):
        claude.move(card["id"], "review")

    codex.move(card["id"], "review", note="PR open")
    forced = claude.move(card["id"], "blocked", note="CI red", force=True)
    assert forced["status"] == "blocked"
    done = codex.move(card["id"], "done")
    assert done["assignee"] is None and done["claimed_at"] is None           # done releases the claim

    events = codex.show(card["id"])["events"]
    assert [e["kind"] for e in events] == ["created", "claimed", "claimed", "moved", "moved", "moved"]
    assert events[4]["actor"] == "claude-code" and events[4]["data"]["forced"] is True
    assert all(e["account"] for e in events)                                  # set by the server, not the agent
    with pytest.raises(BoardError, match="is done"):
        codex.claim(card["id"])


def test_release_returns_an_in_progress_card_to_ready(url):
    pi = as_(url, "pi")
    card = pi.add("Write the omni-test skill", status="ready")
    pi.claim(card["id"])
    released = pi.release(card["id"], note="handing to opencode")
    assert released["status"] == "ready" and released["assignee"] is None
    with pytest.raises(BoardError, match="claim"):
        pi.move(card["id"], "in_progress")


def test_list_filters_and_orders_open_cards(url):
    b = as_(url, "opencode/omni-dev")
    urgent = b.add("Urgent instance fix", scope="instance", priority=1, status="ready")
    b.claim(urgent["id"])
    titles = [c["title"] for c in b.list(scope="instance")]
    assert "Urgent instance fix" in titles
    assert all(c["scope"] == "instance" for c in b.list(scope="instance"))
    assert [c["id"] for c in b.list(mine=True)] == [urgent["id"]]
    assert all(c["status"] not in ("done", "dropped") for c in b.list())


def test_list_orders_actionable_statuses_before_backlog(url):
    b = as_(url, "antigravity")
    c_backlog = b.add("Order test backlog", scope="base", priority=1, status="backlog")
    c_ready_low = b.add("Order test ready p4", scope="base", priority=4, status="ready")
    c_ready_hi = b.add("Order test ready p2", scope="base", priority=2, status="ready")
    c_blocked = b.add("Order test blocked", scope="base", priority=3, status="ready")
    b.claim(c_blocked["id"])
    b.move(c_blocked["id"], "blocked", note="waiting")
    c_review = b.add("Order test review", scope="base", priority=3, status="ready")
    b.claim(c_review["id"])
    b.move(c_review["id"], "review")
    c_active = b.add("Order test in_progress", scope="base", priority=5, status="ready")
    b.claim(c_active["id"])
    c_done = b.add("Order test done", scope="base", priority=1, status="ready")
    b.move(c_done["id"], "done")
    c_dropped = b.add("Order test dropped", scope="base", priority=1, status="ready")
    b.move(c_dropped["id"], "dropped")

    created = {
        c_backlog["id"], c_ready_low["id"], c_ready_hi["id"],
        c_blocked["id"], c_review["id"], c_active["id"],
        c_done["id"], c_dropped["id"],
    }
    open_ids = [c["id"] for c in b.list(scope="base") if c["id"] in created]
    assert open_ids == [
        c_active["id"],
        c_review["id"],
        c_blocked["id"],
        c_ready_hi["id"],
        c_ready_low["id"],
        c_backlog["id"],
    ]
    all_ids = [c["id"] for c in b.list(statuses=board_mod.STATUSES, scope="base") if c["id"] in created]
    assert all_ids == open_ids + [c_done["id"], c_dropped["id"]]


def test_comments_links_and_edits_are_recorded(url):
    b = as_(url, "human")
    card = b.add("Board docs")
    b.comment(card["id"], "see AGENTS.md")
    b.link(card["id"], branch="agent/human/board-docs", pr="https://github.com/example/pr/1")
    edited = b.edit(card["id"], title="Board docs, final", priority=4)
    assert edited["title"] == "Board docs, final" and edited["pr_url"].endswith("/pr/1")
    assert [e["kind"] for e in b.show(card["id"])["events"]] == ["created", "commented", "linked", "edited"]
    with pytest.raises(BoardError, match="give --branch"):
        b.link(card["id"])


def test_writes_need_an_agent_identity(url, monkeypatch):
    monkeypatch.delenv("OMNI_AGENT", raising=False)
    with pytest.raises(BoardError, match="OMNI_AGENT"):
        Board(url).add("anonymous")
    monkeypatch.setenv("OMNI_AGENT", "Not Valid!")
    with pytest.raises(BoardError, match="lowercase"):
        Board(url).add("bad name")
    with pytest.raises(BoardError, match="not a card"):
        Board(url, actor="x").show("OMNI-abc")


def test_cli_json_output_for_agents(url, monkeypatch):
    monkeypatch.setenv("OMNI_BOARD_URL", url)
    monkeypatch.setenv("OMNI_AGENT", "codex")
    parser = argparse.ArgumentParser()
    board_mod.add_arguments(parser)

    def cli(*argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = board_mod.run(parser.parse_args(list(argv)))
        return code, out.getvalue()

    code, out = cli("add", "From the CLI", "--ready", "--json")
    assert code == 0
    cid = json.loads(out)["id"]
    code, out = cli("claim", str(cid), "--branch", "agent/codex/cli", "--json")
    assert code == 0 and json.loads(out)["assignee"] == "codex"
    code, out = cli("list", "--mine", "--json")
    assert cid in [c["id"] for c in json.loads(out)]
    monkeypatch.setenv("OMNI_AGENT", "claude-code")
    code, _ = cli("claim", str(cid))
    assert code == 2                                                          # refused, not a crash


def test_insufficient_privilege_raises_clean_board_error(url, monkeypatch):
    b = as_(url, "antigravity")

    def deny(_cur):
        raise psycopg2.errors.InsufficientPrivilege("permission denied for database omni_board")

    with pytest.raises(BoardError, match="insufficient database privilege"):
        b._run(deny)


def _create_isolated_db():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"omni_board_iso_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    return admin, name, dsn


def _drop_isolated_db(admin, name):
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


def _migrate_through_003(dsn: str) -> int:
    con = psycopg2.connect(dsn)
    try:
        with con:
            with con.cursor() as cur:
                cur.execute("create schema if not exists board")
                cur.execute(
                    "create table if not exists board.schema_migrations ("
                    "version text primary key, applied_at timestamptz not null default now())"
                )
                for fname in ("001_board.sql", "002_dependencies.sql", "003_delegation.sql"):
                    path = board_mod.MIGRATIONS / fname
                    cur.execute(path.read_text(encoding="utf-8"))
                    cur.execute("insert into board.schema_migrations (version) values (%s)", (path.stem,))
                cur.execute(
                    "insert into board.cards (title, body, status, created_by) "
                    "values ('Pre-004 card', 'Before domains', 'ready', 'test') returning id"
                )
                return int(cur.fetchone()[0])
    finally:
        con.close()


# ---- access: one owner role changes the schema; each account is a member role with exactly ACCESS

@pytest.fixture
def roles(tmp_path):
    """A database owned by a non-superuser owner role, with one member role, like a shared machine's board."""
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    tag = uuid.uuid4().hex[:10]
    owner, member, other = f"board_owner_{tag}", f"board_member_{tag}", f"board_other_{tag}"
    password = uuid.uuid4().hex
    name = f"omni_board_access_{tag}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        for role in (owner, member, other):
            cur.execute(f"create role \"{role}\" login password '{password}'")
        cur.execute(f'create database "{name}" owner "{owner}"')
    as_role = lambda role: make_dsn(**{**parts, "dbname": name, "user": role, "password": password})
    yield SimpleNamespace(owner=as_role(owner), member=as_role(member), other=as_role(other),
                          owner_role=owner, member_role=member, other_role=other)
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
        for role in (owner, member, other):
            cur.execute(f'drop role if exists "{role}"')
    admin.close()


def _raw(dsn, statement):
    con = psycopg2.connect(dsn)
    try:
        with con, con.cursor() as cur:
            cur.execute(statement)
    finally:
        con.close()


def test_migration_004_upgrades_existing_003_db_and_is_idempotent_under_empty_search_path():
    admin, name, dsn = _create_isolated_db()
    try:
        pre_id = _migrate_through_003(dsn)

        applied = Board(dsn, actor="test").migrate()
        assert applied == ["004_domains_and_labels.sql", "005_board_identity.sql"]
        assert Board(dsn, actor="test").migrate() == []
        pointer = board_mod.load_pointer()
        con = psycopg2.connect(dsn)
        try:
            with con.cursor() as cur:
                cur.execute("select repo, board_id from board.identity")
                assert cur.fetchone() == (pointer["repo"], pointer["board_id"])
        finally:
            con.close()

        card = Board(dsn, actor="test").show(pre_id)
        assert card["domain"] == "platform"
        assert card["labels"] == []
        assert card["metadata"] == {}

        sql_004 = (board_mod.MIGRATIONS / "004_domains_and_labels.sql").read_text(encoding="utf-8")
        con = psycopg2.connect(dsn)
        try:
            with con:
                with con.cursor() as cur:
                    cur.execute("SET LOCAL search_path = ''")
                    cur.execute(sql_004)
                    cur.execute(sql_004)
                    sql_005 = (board_mod.MIGRATIONS / "005_board_identity.sql").read_text(encoding="utf-8")
                    cur.execute(sql_005)
                    cur.execute(sql_005)
                    cur.execute(
                        "SELECT indexname FROM pg_catalog.pg_indexes "
                        "WHERE schemaname = 'board' AND tablename = 'cards'"
                    )
                    indexes = {row[0] for row in cur.fetchall()}
                    assert "cards_labels_gin" in indexes
                    assert "cards_open_domain" in indexes

            # Check constraint rejects invalid domain slugs at DB level
            for bad in ("BAD", "has_underscore", "-leading", "a" * 41, ""):
                with pytest.raises(psycopg2.errors.CheckViolation):
                    with con:
                        with con.cursor() as cur:
                            cur.execute(
                                "INSERT INTO board.cards (title, created_by, domain) VALUES ('x', 'test', %s)",
                                (bad,),
                            )
        finally:
            con.close()
    finally:
        _drop_isolated_db(admin, name)


def test_unstamped_board_refuses_commands_until_migrate():
    """A database without this repository's identity is not the shared board."""
    admin, name, dsn = _create_isolated_db()
    try:
        pre_id = _migrate_through_003(dsn)
        b = Board(dsn, actor="antigravity")
        with pytest.raises(BoardError, match="omni board migrate"):
            b.add("Ordinary card")
        with pytest.raises(BoardError, match="omni board migrate"):
            b.show(pre_id)
        with pytest.raises(BoardError, match="omni board migrate"):
            b.list(domain="soul-tree")

        applied = b.migrate()
        assert "005_board_identity.sql" in applied
        created = b.add("After stamp", body="Now the shared board", status="ready", priority=2)
        assert created["title"] == "After stamp"
        assert b.show(created["id"])["id"] == created["id"]
        assert any(c["id"] == pre_id for c in b.list())
    finally:
        _drop_isolated_db(admin, name)


def test_domain_labels_metadata_filtering_cross_domain_deps_and_validation(url):
    b = as_(url, "antigravity")
    odin_blocker = b.add(
        "Fix lexical verb hijacking",
        scope="base",
        priority=1,
        status="ready",
        domain="odin",
        labels=["classifier-bug", "odin"],
        metadata={"component": "local"},
    )
    st_ready = b.add(
        "Add Russian literature leaf node",
        scope="base",
        priority=2,
        status="ready",
        domain="soul-tree",
        labels=["missing-node", "literature", "missing-node"],  # deduplicated
        metadata={"failure_mode": "missing_soul_tree_node", "node_id": "learning/literature"},
    )
    st_blocked = b.add(
        "Verify probe on classic novel task",
        scope="base",
        priority=1,
        status="ready",
        domain="soul-tree",
        labels=["rubric-overlap", "literature"],
    )
    b.depend(st_blocked["id"], odin_blocker["id"])

    assert st_ready["domain"] == "soul-tree"
    assert st_ready["labels"] == ["missing-node", "literature"]
    assert st_ready["metadata"] == {"failure_mode": "missing_soul_tree_node", "node_id": "learning/literature"}

    # Domain + label filtering on list
    st_ids = {c["id"] for c in b.list(domain="soul-tree")}
    assert {st_ready["id"], st_blocked["id"]}.issubset(st_ids)
    assert odin_blocker["id"] not in st_ids

    lit_missing = [c["id"] for c in b.list(domain="soul-tree", labels=["literature", "missing-node"])]
    assert st_ready["id"] in lit_missing
    assert st_blocked["id"] not in lit_missing

    # next_cards respects cross-domain dependency from soul-tree -> odin
    nxt_before = [c["id"] for c in b.next_cards(domain="soul-tree")]
    assert st_ready["id"] in nxt_before
    assert st_blocked["id"] not in nxt_before
    assert [c["id"] for c in b.next_cards(domain="soul-tree", label="missing-node")] == [st_ready["id"]]

    # graph filters cards to domain while preserving cross-domain runnable accuracy
    g_before = b.graph(domain="soul-tree")
    g_ids = {c["id"] for c in g_before["cards"]}
    assert {st_ready["id"], st_blocked["id"]}.issubset(g_ids)
    assert odin_blocker["id"] not in g_ids
    assert st_ready["id"] in g_before["runnable"]
    assert st_blocked["id"] not in g_before["runnable"]

    # Completing odin_blocker unblocks st_blocked in soul-tree
    b.claim(odin_blocker["id"])
    b.move(odin_blocker["id"], "done")
    nxt_after = [c["id"] for c in b.next_cards(domain="soul-tree")]
    assert st_blocked["id"] in nxt_after

    # Editing domain, labels, metadata
    edited = b.edit(
        st_ready["id"],
        domain="soul-tree",
        labels=["expansion"],
        metadata={"drift_tier": 1, "node_id": "learning/literature"},
    )
    assert edited["labels"] == ["expansion"]
    assert edited["metadata"]["drift_tier"] == 1
    cleared = b.edit(st_ready["id"], labels=[])
    assert cleared["labels"] == []

    # Input validation
    with pytest.raises(BoardError, match="invalid domain"):
        b.add("Bad domain", domain="Soul_Tree")
    with pytest.raises(BoardError, match="invalid label"):
        b.add("Bad label", labels=["has spaces!"])
    with pytest.raises(BoardError, match="JSON object"):
        b.add("Bad meta", metadata=["not", "a", "dict"])  # type: ignore[arg-type]


def test_cli_frozen_contract_domain_labels_metadata_description_status_priority(url, monkeypatch):
    monkeypatch.setenv("OMNI_BOARD_URL", url)
    monkeypatch.setenv("OMNI_AGENT", "antigravity")
    parser = argparse.ArgumentParser()
    board_mod.add_arguments(parser)

    def cli(*argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = board_mod.run(parser.parse_args(list(argv)))
        return code, out.getvalue(), err.getvalue()

    meta_payload = json.dumps({
        "failure_mode": "missing_soul_tree_node",
        "probe_title": "Read Chapter 1 of Crime and Punishment",
    })
    code, out, err = cli(
        "add",
        "Add literature leaf node",
        "--scope", "base",
        "--domain", "soul-tree",
        "--label", "missing-node",
        "--label", "triage",
        "--meta-json", meta_payload,
        "--priority", "p2",
        "--description", "Auto-filed from probe triage",
        "--status", "ready",
        "--json",
    )
    assert code == 0, err
    card = json.loads(out)
    cid = card["id"]
    assert card["domain"] == "soul-tree"
    assert card["labels"] == ["missing-node", "triage"]
    assert card["metadata"]["failure_mode"] == "missing_soul_tree_node"
    assert card["priority"] == 2
    assert card["body"] == "Auto-filed from probe triage"
    assert card["status"] == "ready"

    code, out, _ = cli("list", "--domain", "soul-tree", "--label", "missing-node", "--status", "ready", "--json")
    assert code == 0
    assert cid in [c["id"] for c in json.loads(out)]

    code, out, _ = cli("next", "--domain", "soul-tree", "--label", "missing-node", "--json")
    assert code == 0
    assert cid in [c["id"] for c in json.loads(out)]

    code, out, _ = cli("graph", "--domain", "soul-tree", "--json")
    assert code == 0
    assert cid in [c["id"] for c in json.loads(out)["cards"]]

    code, out, _ = cli("show", str(cid))
    assert code == 0
    assert "domain:     soul-tree" in out
    assert "labels:     missing-node, triage" in out
    assert "missing_soul_tree_node" in out

    code, out, _ = cli(
        "edit", str(cid),
        "--domain", "odin",
        "--label", "classifier-bug",
        "--meta-json", '{"owner": "odin"}',
        "--priority", "p1",
        "--json",
    )
    assert code == 0
    edited = json.loads(out)
    assert edited["domain"] == "odin"
    assert edited["labels"] == ["classifier-bug"]
    assert edited["metadata"] == {"owner": "odin"}
    assert edited["priority"] == 1

    code, out, _ = cli("edit", str(cid), "--clear-labels", "--json")
    assert code == 0
    assert json.loads(out)["labels"] == []

    # Invalid JSON and conflicting flags exit 2 cleanly
    code, _, err = cli("add", "Broken meta", "--meta-json", "{bad json")
    assert code == 2 and "invalid --meta-json" in err

    code, _, err = cli("add", "Non-object meta", "--meta-json", "[1, 2]")
    assert code == 2 and "JSON object" in err

    code, _, err = cli("add", "Conflict status", "--ready", "--status", "backlog")
    assert code == 2 and "--ready" in err


def _only_first_migration(monkeypatch, tmp_path):
    first = sorted(board_mod.MIGRATIONS.glob("*.sql"))[0]
    (tmp_path / first.name).write_text(first.read_text())
    real = board_mod.MIGRATIONS
    monkeypatch.setattr(board_mod, "MIGRATIONS", tmp_path)
    return lambda: monkeypatch.setattr(board_mod, "MIGRATIONS", real)


def test_a_member_works_through_the_commands_but_cannot_rewrite_history(roles):
    owner = Board(roles.owner, actor="human")
    owner.migrate()
    granted = owner.grant(roles.member_role)["granted"]
    assert granted["events"] == ["SELECT", "INSERT"] and granted["card_dependencies"] == ["SELECT", "INSERT", "DELETE"]

    agent = Board(roles.member, actor="antigravity")
    first, second = agent.add("First"), agent.add("Second")
    agent.claim(second["id"])
    assert agent.depend(second["id"], first["id"])["added"]
    assert agent.undepend(second["id"], first["id"])["removed"]
    agent.comment(second["id"], "progress")
    agent.move(second["id"], "review")
    events = agent.show(second["id"])["events"]
    assert {e["account"] for e in events} == {roles.member_role}
    assert {e["actor"] for e in events} == {"antigravity"}

    for statement in ("update board.events set actor = 'someone-else'", "delete from board.events",
                      "delete from board.cards", "drop table board.card_dependencies"):
        with pytest.raises(psycopg2.Error):
            _raw(roles.member, statement)
    with pytest.raises(BoardError, match="insufficient database privilege"):
        Board(roles.other, actor="codex").list()


def test_a_member_cannot_migrate_and_is_told_what_is_pending(roles, monkeypatch, tmp_path):
    # The shared board's real state: the owner migrated 001 long ago; members got row access only.
    restore = _only_first_migration(monkeypatch, tmp_path)
    owner = Board(roles.owner, actor="human")
    assert owner.migrate() == ["001_board.sql"]
    owner.grant(roles.member_role)
    restore()

    agent = Board(roles.member, actor="antigravity")
    pending = [p.stem for p in sorted(board_mod.MIGRATIONS.glob("*.sql"))[1:]]
    with pytest.raises(BoardError, match="only its owner") as refused:
        agent.migrate()
    assert all(v in str(refused.value) for v in pending)
    with pytest.raises(BoardError, match="behind this checkout") as behind:
        agent.add("Blocked on the schema")
    assert "005_board_identity" in str(behind.value)

    report = agent.doctor()
    assert not report["ok"] and report["pending"] == pending and report["owner"] == roles.owner_role
    assert report["role"] == roles.member_role and report["agent"] == "antigravity" and not report["is_owner"]

    applied = owner.migrate()
    assert [p.removesuffix(".sql") for p in applied] == pending
    card = agent.add("Blocked on the schema")
    other = agent.add("Other")
    assert agent.depend(card["id"], other["id"])["added"] and agent.undepend(card["id"], other["id"])["removed"]
    assert agent.doctor()["ok"] and agent.migrate() == []


def test_migrate_restores_exact_access_for_every_member(roles):
    owner = Board(roles.owner, actor="human")
    owner.migrate()
    owner.grant(roles.member_role)
    _raw(roles.owner, f'revoke delete on board.card_dependencies from "{roles.member_role}"')
    _raw(roles.owner, f'grant update, delete on board.events to "{roles.member_role}"')
    report = Board(roles.member, actor="pi").doctor()
    assert report["missing"] == {"card_dependencies": ["DELETE"]}
    assert f"omni board grant {roles.member_role}" in report["problems"][0]

    owner.migrate()
    assert Board(roles.member, actor="pi").doctor()["ok"]
    with pytest.raises(psycopg2.Error):
        _raw(roles.member, "delete from board.events")


def test_only_the_owner_grants_and_revokes(roles):
    owner = Board(roles.owner, actor="human")
    owner.migrate()
    owner.grant(roles.member_role)
    with pytest.raises(BoardError, match="only the board's owner"):
        Board(roles.member, actor="codex").grant(roles.other_role)
    with pytest.raises(BoardError, match="no database role"):
        owner.grant("no_such_role_" + uuid.uuid4().hex[:6])

    assert owner.revoke(roles.member_role)["revoked"]
    assert owner.revoke(roles.member_role) == {"role": roles.member_role, "revoked": False}
    with pytest.raises(BoardError, match="insufficient database privilege"):
        Board(roles.member, actor="codex").list()


def test_migrate_prefers_the_owner_url(roles, monkeypatch):
    monkeypatch.setenv("OMNI_BOARD_URL", roles.member)
    monkeypatch.setenv("OMNI_BOARD_OWNER_URL", roles.owner)
    assert Board(actor="human").migrate()
    Board(actor="human").grant(roles.member_role)
    assert Board(actor="human").doctor()["role"] == roles.member_role   # everything else uses OMNI_BOARD_URL


def test_doctor_explains_a_role_with_no_board_access(roles):
    Board(roles.owner, actor="human").migrate()
    report = Board(roles.other, actor="codex").doctor()
    assert not report["ok"] and f"omni board grant {roles.other_role}" in report["problems"][0]


def test_every_board_table_has_an_access_rule(url):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute("select tablename from pg_tables where schemaname = 'board'")
            tables = {r[0] for r in cur.fetchall()}
    finally:
        con.close()
    assert tables <= set(board_mod.ACCESS), f"add an ACCESS rule for {sorted(tables - set(board_mod.ACCESS))}"


def test_doctor_cli_reports_problems_with_exit_code(roles, monkeypatch, capsys):
    owner = Board(roles.owner, actor="human")
    owner.migrate()
    owner.grant(roles.member_role)
    monkeypatch.delenv("OMNI_AGENT", raising=False)
    parser = argparse.ArgumentParser()
    board_mod.add_arguments(parser)
    code = board_mod.run(parser.parse_args(["doctor"]), Board(roles.member))
    out = capsys.readouterr().out
    assert code == 1 and "OMNI_AGENT" in out and roles.member_role in out
    monkeypatch.setenv("OMNI_AGENT", "gemini")
    assert board_mod.run(parser.parse_args(["doctor", "--json"]), Board(roles.member)) == 0
    assert json.loads(capsys.readouterr().out)["agent"] == "gemini"


def test_claim_error_includes_blocker_domain_status_and_assignee(url):
    codex = as_(url, "codex")
    anti = as_(url, "antigravity")

    blocker_claimed = codex.add(
        "Claimed soul-tree blocker", scope="base", priority=1, status="ready", domain="soul-tree"
    )
    codex.claim(blocker_claimed["id"])
    blocker_unassigned = anti.add(
        "Unassigned odin blocker", scope="base", priority=2, status="ready", domain="odin"
    )
    waiter = anti.add(
        "Atma waiter", scope="base", priority=1, status="ready", domain="atma"
    )
    anti.depend(waiter["id"], blocker_claimed["id"])
    anti.depend(waiter["id"], blocker_unassigned["id"])

    with pytest.raises(BoardError) as exc_info:
        anti.claim(waiter["id"])
    msg = str(exc_info.value)
    assert f"OMNI-{blocker_claimed['id']} (soul-tree, in_progress, @codex)" in msg
    assert f"OMNI-{blocker_unassigned['id']} (odin, ready, unassigned)" in msg


def test_claim_and_status_report_unfinished_dependencies():
    admin, name, dsn = _create_isolated_db()
    try:
        Board(dsn, actor="antigravity").migrate()
        b = Board(dsn, actor="antigravity")
        up = b.add("Upstream", status="ready", priority=1)
        down = b.add("Downstream", status="ready", priority=2)
        b.depend(down["id"], up["id"])

        with pytest.raises(BoardError) as exc_info:
            b.claim(down["id"])
        assert f"OMNI-{up['id']} (platform, ready, unassigned)" in str(exc_info.value)

        report = b.status()
        assert report["active_by_tier"] == {}
        assert any(w["id"] == down["id"] and w["cross_tier"] is False for w in report["waiters"])
        assert any(c["id"] == up["id"] for c in report["next_by_tier"]["platform"])
    finally:
        _drop_isolated_db(admin, name)


def test_status_and_coord_alias_output_and_cross_tier_waiters(monkeypatch):
    admin, name, dsn = _create_isolated_db()
    try:
        Board(dsn, actor="test").migrate()
        codex = Board(dsn, actor="codex")
        anti = Board(dsn, actor="antigravity")

        # Active cards across tiers
        st_active = codex.add("Soul tree active", scope="base", priority=1, status="ready", domain="soul-tree")
        codex.claim(st_active["id"], branch="agent/codex/st-active")
        plat_review = anti.add("Platform PR", scope="base", priority=2, status="ready", domain="platform")
        anti.claim(plat_review["id"], branch="agent/antigravity/plat-pr")
        anti.link(plat_review["id"], pr="https://github.com/satpat2590/omni-os/pull/99")
        anti.move(plat_review["id"], "review")

        # Waiters: one cross-tier (atma -> soul-tree), one same-tier (soul-tree -> soul-tree)
        atma_waiter = anti.add("Atma waiting on soul-tree", scope="base", priority=1, status="ready", domain="atma")
        anti.depend(atma_waiter["id"], st_active["id"])
        st_waiter = codex.add("Soul tree waiting on soul-tree", scope="base", priority=2, status="ready", domain="soul-tree")
        codex.depend(st_waiter["id"], st_active["id"])

        # Instance card should be excluded when --scope base is passed
        inst_ready = anti.add("Instance ready card", scope="instance", priority=1, status="ready", domain="platform")

        # More than 3 ready cards in platform to verify top-3 cap
        plat_ready = [
            anti.add(f"Platform ready {i}", scope="base", priority=i, status="ready", domain="platform")
            for i in range(1, 5)
        ]

        monkeypatch.setenv("OMNI_BOARD_URL", dsn)
        monkeypatch.setenv("OMNI_AGENT", "antigravity")
        parser = argparse.ArgumentParser()
        board_mod.add_arguments(parser)

        def cli(*argv):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = board_mod.run(parser.parse_args(list(argv)))
            return code, out.getvalue(), err.getvalue()

        # JSON output via `status`
        code, out, err = cli("status", "--scope", "base", "--json")
        assert code == 0, err
        report = json.loads(out)
        assert report["scope"] == "base"

        assert [c["id"] for c in report["active_by_tier"]["soul-tree"]] == [st_active["id"]]
        assert report["active_by_tier"]["soul-tree"][0]["unblocks"] == 2
        assert report["active_by_tier"]["soul-tree"][0]["assignee"] == "codex"
        assert report["active_by_tier"]["platform"][0]["pr_url"] == "https://github.com/satpat2590/omni-os/pull/99"

        waiters_by_id = {w["id"]: w for w in report["waiters"]}
        assert waiters_by_id[atma_waiter["id"]]["cross_tier"] is True
        assert waiters_by_id[atma_waiter["id"]]["blockers"] == [{
            "id": st_active["id"],
            "domain": "soul-tree",
            "status": "in_progress",
            "assignee": "codex",
        }]
        assert waiters_by_id[st_waiter["id"]]["cross_tier"] is False
        # Cross-tier waiters come before same-tier waiters
        assert [w["id"] for w in report["waiters"]][0] == atma_waiter["id"]

        # next_by_tier capped at 3 and excludes instance card
        plat_next_ids = [c["id"] for c in report["next_by_tier"]["platform"]]
        assert plat_next_ids == [c["id"] for c in plat_ready[:3]]
        assert inst_ready["id"] not in plat_next_ids

        # Text output via `coord` alias
        code, text, err = cli("coord", "--scope", "base")
        assert code == 0, err
        assert "Coordination status (scope=base)" in text
        assert "[soul-tree]" in text
        assert "[CROSS-TIER]" in text
        assert f"OMNI-{st_active['id']} (soul-tree, in_progress, @codex)" in text
        assert "(unblocks 2)" in text
        assert "Next runnable by tier (top 3 ready):" in text
    finally:
        _drop_isolated_db(admin, name)


def test_vocabulary_lists_existing_domains_and_labels(url):
    b = as_(url, "vocab-agent")
    tag = uuid.uuid4().hex[:8]
    domain, label = f"vocab-{tag}", f"vocab-{tag}"
    b.add("Vocabulary card", domain=domain, labels=[label])

    vocabulary = b.vocabulary()
    assert "platform" in vocabulary["domains"]
    assert domain in vocabulary["domains"]
    assert label in vocabulary["labels"]


def test_explicit_actor_names_are_normalized_and_validated(url):
    card = Board(url, actor="Remote-Agent").add("Explicit actor card")
    assert card["created_by"] == "remote-agent"
    with pytest.raises(BoardError, match="OMNI_AGENT"):
        Board(url, actor="not a valid name").add("Should fail")


def _race(calls):
    """Run callables on threads that start together. Each returns ('ok', value) or ('err', message)."""
    barrier = threading.Barrier(len(calls))
    outcomes = []
    lock = threading.Lock()

    def run(fn):
        barrier.wait(10)
        try:
            value = fn()
            item = ("ok", value)
        except BoardError as exc:
            item = ("err", str(exc))
        with lock:
            outcomes.append(item)

    threads = [threading.Thread(target=run, args=(fn,)) for fn in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()
    return outcomes


def _cas_race(calls):
    """Race compare-and-set writers that have all read the same card version.

    `_race` only aligns the start of each call. A move or edit that commits before
    the other writer reads is a legal sequential write: the later caller loads the
    new version and succeeds too. Holding every reader until all have loaded the
    card forces the version check to pick a single winner.
    """
    ready = threading.Barrier(len(calls))
    original = Board._read_card

    def read_and_hold(self, cur, cid):
        card = original(self, cur, cid)
        ready.wait(10)
        return card

    Board._read_card = read_and_hold
    try:
        return _race(calls)
    finally:
        Board._read_card = original


def test_concurrent_claims_have_one_winner(url):
    card = Board(url, actor="human").add("One claim", status="ready")
    outcomes = _race([
        lambda: Board(url, actor="alpha").claim(card["id"]),
        lambda: Board(url, actor="beta").claim(card["id"]),
    ])
    wins = [item for item in outcomes if item[0] == "ok"]
    losses = [item for item in outcomes if item[0] == "err"]
    assert len(wins) == 1 and len(losses) == 1
    assert "claimed" in losses[0][1] or "board conflict" in losses[0][1]
    stored = Board(url, actor="human").show(card["id"])
    assert stored["assignee"] == wins[0][1]["assignee"]
    assert stored["status"] == "in_progress"


def test_concurrent_moves_do_not_lose_the_winner(url):
    card = Board(url, actor="alpha").add("One move", status="ready")
    Board(url, actor="alpha").claim(card["id"])
    outcomes = _cas_race([
        lambda: Board(url, actor="alpha").move(card["id"], "review"),
        lambda: Board(url, actor="alpha").move(card["id"], "blocked"),
    ])
    wins = [item for item in outcomes if item[0] == "ok"]
    losses = [item for item in outcomes if item[0] == "err"]
    assert len(wins) == 1 and len(losses) == 1
    assert "board conflict" in losses[0][1]
    stored = Board(url, actor="human").show(card["id"])
    assert stored["status"] == wins[0][1]["status"]
    assert stored["status"] in ("review", "blocked")


def test_concurrent_edits_keep_the_winning_title(url):
    card = Board(url, actor="alpha").add("Title race", status="ready")
    outcomes = _cas_race([
        lambda: Board(url, actor="alpha").edit(card["id"], title="Title from alpha"),
        lambda: Board(url, actor="beta").edit(card["id"], title="Title from beta"),
    ])
    wins = [item for item in outcomes if item[0] == "ok"]
    losses = [item for item in outcomes if item[0] == "err"]
    assert len(wins) == 1 and len(losses) == 1
    assert "board conflict" in losses[0][1]
    stored = Board(url, actor="human").show(card["id"])
    assert stored["title"] == wins[0][1]["title"]


def test_concurrent_adds_allocate_distinct_ids(url):
    outcomes = _race([
        lambda n=n: Board(url, actor="human").add(f"Parallel card {n}", status="ready")
        for n in range(8)
    ])
    assert [item[0] for item in outcomes] == ["ok"] * 8
    ids = [item[1]["id"] for item in outcomes]
    assert len(set(ids)) == 8


def test_concurrent_comments_are_both_kept(url):
    card = Board(url, actor="human").add("Comments", status="ready")
    outcomes = _race([
        lambda: Board(url, actor="alpha").comment(card["id"], "note from alpha"),
        lambda: Board(url, actor="beta").comment(card["id"], "note from beta"),
    ])
    assert [item[0] for item in outcomes] == ["ok", "ok"]
    texts = [event["data"]["text"] for event in Board(url, actor="human").show(card["id"])["events"]
             if event["kind"] == "commented"]
    assert texts == ["note from alpha", "note from beta"] or texts == ["note from beta", "note from alpha"]


def test_identity_mismatch_is_refused():
    admin, name, dsn = _create_isolated_db()
    try:
        Board(dsn, actor="human").migrate()
        Board(dsn, actor="human").list()
        con = psycopg2.connect(dsn)
        con.autocommit = True
        with con.cursor() as cur:
            cur.execute("update board.identity set board_id = 'other-board'")
        con.close()
        with pytest.raises(BoardError, match="board identity mismatch"):
            Board(dsn, actor="human").list()
        with pytest.raises(BoardError, match="board identity mismatch"):
            Board(dsn, actor="human").migrate()
    finally:
        _drop_isolated_db(admin, name)


def test_sync_merged_moves_cards_and_unblocks_dependents(url):
    author, syncer = as_(url, "antigravity"), as_(url, "opencode/omni-dev")
    base = "https://github.com/satpat2590/omni-os/pull/"
    review = author.add("Merged review card", status="ready", priority=1)
    author.claim(review["id"], branch="agent/antigravity/merged-review")
    author.link(review["id"], pr=f"{base}990001")
    author.move(review["id"], "review")

    in_progress = author.add("Merged in-progress card", status="ready", priority=2)
    author.claim(in_progress["id"], branch="agent/antigravity/merged-ip")
    author.link(in_progress["id"], pr=f"{base}990002")

    unassigned = author.add("Merged unassigned review card", status="ready", priority=3)
    author.claim(unassigned["id"])
    author.move(unassigned["id"], "review")
    author.release(unassigned["id"])
    author.link(unassigned["id"], pr=f"{base}990003")

    still_open = author.add("Open PR card", status="ready", priority=4)
    author.claim(still_open["id"])
    author.link(still_open["id"], pr=f"{base}990004")
    author.move(still_open["id"], "review")

    foreign = author.add("Other repository PR", status="ready", priority=5)
    author.claim(foreign["id"])
    author.link(foreign["id"], pr="https://github.com/other/project/pull/990001")
    author.move(foreign["id"], "review")

    downstream = author.add("Blocked on merged review", status="ready", priority=1)
    author.depend(downstream["id"], review["id"])
    with pytest.raises(BoardError, match="unfinished dependencies"):
        author.claim(downstream["id"])

    merged = {f"{base}990001", f"{base}990002", f"{base}990003"}
    preview = syncer.reconcile_merged(merged, dry_run=True)
    assert preview["dry_run"] is True and preview["matched"] == 3
    assert {item["id"] for item in preview["moved"]} == {
        review["id"], in_progress["id"], unassigned["id"],
    }
    assert author.show(review["id"])["status"] == "review"
    assert author.show(review["id"])["assignee"] == "antigravity"

    with pytest.raises(BoardError, match="held by antigravity"):
        syncer.reconcile_merged(merged)
    assert author.show(review["id"])["status"] == "review"
    assert author.show(unassigned["id"])["status"] == "review"   # transaction rolled back

    result = syncer.reconcile_merged(merged, force=True)
    assert result["matched"] == 3 and len(result["moved"]) == 3
    for card_id in (review["id"], in_progress["id"], unassigned["id"]):
        card = syncer.show(card_id)
        assert card["status"] == "done"
        assert card["assignee"] is None and card["claimed_at"] is None
        last = card["events"][-1]
        assert last["kind"] == "moved"
        assert last["data"]["from"] != "done" and last["data"]["to"] == "done"
        assert "Merged PR #99000" in last["data"]["note"]
    forced = syncer.show(review["id"])["events"][-1]["data"]["forced"]
    assert forced is True
    assert syncer.show(unassigned["id"])["events"][-1]["data"]["forced"] is False

    assert author.show(still_open["id"])["status"] == "review"
    assert author.show(foreign["id"])["status"] == "review"

    assert syncer.reconcile_merged(merged, force=True)["matched"] == 0

    # Done cards no longer block dependent work.
    assert author.next_cards(scope="base")
    assert downstream["id"] in [c["id"] for c in author.next_cards(scope="base")]


def test_sync_cli_preview_apply_and_github_lookup(url, monkeypatch):
    monkeypatch.setenv("OMNI_BOARD_URL", url)
    monkeypatch.setenv("OMNI_AGENT", "opencode/omni-dev")
    parser = argparse.ArgumentParser()
    board_mod.add_arguments(parser)

    def cli(*argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = board_mod.run(parser.parse_args(list(argv)))
        return code, out.getvalue(), err.getvalue()

    author = as_(url, "antigravity")
    url_a = "https://github.com/satpat2590/omni-os/pull/990010"
    card = author.add("CLI sync explicit PR", status="ready")
    author.claim(card["id"])
    author.link(card["id"], pr=url_a)
    author.move(card["id"], "review")

    code, out, err = cli("sync", "--merged-pr", "990010", "--dry-run", "--json")
    assert code == 0, err
    preview = json.loads(out)
    assert preview["dry_run"] is True and preview["matched"] == 1
    assert author.show(card["id"])["status"] == "review"

    code, out, err = cli("sync", "--merged-pr", url_a, "--force", "--json")
    assert code == 0, err
    assert json.loads(out)["matched"] == 1
    assert author.show(card["id"])["status"] == "done"

    url_b = "https://github.com/satpat2590/omni-os/pull/990011"
    other = author.add("CLI sync looked-up PR", status="ready")
    author.claim(other["id"])
    author.link(other["id"], pr=url_b)
    author.move(other["id"], "review")

    seen = {}
    def fake_github(urls, *, runner=None):
        seen["urls"] = list(urls)
        return {("satpat2590/omni-os", 990011)}

    monkeypatch.setattr(board_mod, "merged_pr_keys_from_github", fake_github)
    code, out, err = cli("sync", "--force", "--json")
    assert code == 0, err
    assert url_b in seen["urls"]
    assert json.loads(out)["matched"] == 1
    assert author.show(other["id"])["status"] == "done"

    code, out, err = cli("sync", "--merged-pr", "990011", "--json")
    assert code == 0, err
    assert "no open cards linked to merged pull requests" in cli(
        "sync", "--merged-pr", "990011"
    )[1]


def test_merged_pr_keys_from_github_uses_gh_state_and_reports_failures():
    urls = [
        "https://github.com/satpat2590/omni-os/pull/990021",
        "https://github.com/satpat2590/omni-os/pull/990022",
        "not a pull request",
    ]

    def runner(cmd, **kwargs):
        assert cmd[:3] == ["gh", "pr", "view"] and "--json" in cmd
        if cmd[3].endswith("990021"):
            return SimpleNamespace(returncode=0, stdout=json.dumps({"state": "MERGED", "mergedAt": "2026-12-16T00:00:00Z"}), stderr="")
        return SimpleNamespace(returncode=0, stdout=json.dumps({"state": "OPEN", "mergedAt": None}), stderr="")

    assert board_mod.merged_pr_keys_from_github(urls, runner=runner) == {
        ("satpat2590/omni-os", 990021),
    }

    def failing(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 404: Not Found\n")

    with pytest.raises(BoardError, match="could not check pull request.*HTTP 404"):
        board_mod.merged_pr_keys_from_github(urls[:1], runner=failing)
    with pytest.raises(BoardError, match="not a pull request"):
        board_mod.pr_ref("nonsense", "satpat2590/omni-os")
    assert board_mod.parse_pr_url("https://www.github.com/A/B/pull/42/files") == ("a/b", 42)

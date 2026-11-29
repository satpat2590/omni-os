"""The development board on a real Postgres: one claimant per card, history no agent can forge.

Runs against a brand-new database on OMNI_TEST_SERVER_URL (a local server only) and drops it after.
Skips without one.
"""
import argparse
import io
import json
import os
import uuid
from contextlib import redirect_stdout
from types import SimpleNamespace

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from omni_core import board as board_mod
from omni_core.board import Board, BoardError

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")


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
    card = agent.add("Blocked on the schema")
    with pytest.raises(BoardError, match="behind this checkout") as behind:
        agent.depend(card["id"], card["id"] + 1)
    assert pending[0] in str(behind.value)

    report = agent.doctor()
    assert not report["ok"] and report["pending"] == pending and report["owner"] == roles.owner_role
    assert report["role"] == roles.member_role and report["agent"] == "antigravity" and not report["is_owner"]

    applied = owner.migrate()
    assert [p.removesuffix(".sql") for p in applied] == pending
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

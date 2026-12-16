"""Tests for multi-harness card delegation, dispatch, dsh adapter, and live-instance safety.

DB tests run against a brand-new database on OMNI_TEST_SERVER_URL (a local server only) and drop it
after. Pure prompt, command-builder, adapter, and live-instance tests run without Postgres.
"""
import argparse
import io
import json
import os
import stat
import subprocess
import sys
import uuid
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from omni_core import adapters, board as board_mod, dispatch
from omni_core.board import Board
from omni_core.dispatch import DispatchError
from omni_core.registry import HARNESS_KINDS, Harness, Job, load as load_registry

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")
CORE_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = CORE_DIR.parent


def _make_executable(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _init_git_repo(path: Path, branch: str = "main") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", branch], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=path, check=True)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=path, check=True, capture_output=True)
    return path


@contextmanager
def _temp_db():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"omni_dispatch_test_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    try:
        yield dsn
    finally:
        with admin.cursor() as cur:
            cur.execute(f'drop database if exists "{name}" with (force)')
        admin.close()


@pytest.fixture(scope="module")
def db_url():
    with _temp_db() as dsn:
        Board(dsn, actor="test").migrate()
        yield dsn


# ------------------------------------------------------------------ migration & DB delegation tests

def test_migration_003_is_idempotent_with_empty_search_path_and_preserves_dep_events(db_url):
    sql = (board_mod.MIGRATIONS / "003_delegation.sql").read_text(encoding="utf-8")
    con = psycopg2.connect(db_url)
    try:
        with con:
            with con.cursor() as cur:
                cur.execute("SET LOCAL search_path = ''")
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO board.cards (title, created_by) VALUES ('migrated card', 'test') RETURNING id"
                )
                cid = cur.fetchone()[0]
                for kind in ("dep_added", "dep_removed", "delegated"):
                    cur.execute(
                        "INSERT INTO board.events (card_id, os_user, actor, kind) VALUES (%s, 'u', 'test', %s)",
                        (cid, kind),
                    )
    finally:
        con.close()


def test_delegate_assigns_harness_review_tier_and_records_event(db_url):
    b = Board(db_url, actor="antigravity")
    card = b.add("Delegate me", body="Acceptance criteria: clean tests.", status="ready", priority=2)
    assert card["target_harness"] is None
    assert card["review_tier"] == "auto"

    updated = dispatch.delegate(db_url, card["id"], "codex", review_tier="human", actor="antigravity")
    assert updated["target_harness"] == "codex"
    assert updated["review_tier"] == "human"

    reassigned = dispatch.delegate(db_url, f"OMNI-{card['id']}", "dsh", actor="antigravity")
    assert reassigned["target_harness"] == "dsh"
    assert reassigned["review_tier"] == "human"  # preserved when review_tier not passed

    shown = b.show(card["id"])
    delegated_events = [e for e in shown["events"] if e["kind"] == "delegated"]
    assert len(delegated_events) == 2
    assert delegated_events[0]["data"]["target_harness"] == "codex"
    assert delegated_events[0]["data"]["review_tier"] == "human"
    assert delegated_events[1]["data"]["target_harness"] == "dsh"
    assert delegated_events[1]["data"]["previous_harness"] == "codex"


def test_delegate_rejects_invalid_harness_claimed_by_other_and_closed_cards(db_url):
    b_a = Board(db_url, actor="antigravity")
    b_b = Board(db_url, actor="codex")
    card = b_a.add("Guarded card", status="ready")

    with pytest.raises(DispatchError, match="invalid harness"):
        dispatch.delegate(db_url, card["id"], "unknown-tool", actor="antigravity")
    with pytest.raises(DispatchError, match="invalid review_tier"):
        dispatch.delegate(db_url, card["id"], "codex", review_tier="manual", actor="antigravity")

    b_b.claim(card["id"])
    with pytest.raises(DispatchError, match="claimed by codex"):
        dispatch.delegate(db_url, card["id"], "pi", actor="antigravity")

    # Holder can still delegate their own card
    assert dispatch.delegate(db_url, card["id"], "codex", actor="codex")["target_harness"] == "codex"

    b_b.move(card["id"], "done")
    with pytest.raises(DispatchError, match="is done"):
        dispatch.delegate(db_url, card["id"], "pi", actor="codex")


def test_unfinished_dependencies_graceful_without_table_and_blocks_dispatch_when_present(tmp_path):
    """Test existing 001->003 upgrade, missing card_dependencies table, and blocking deps in an isolated DB."""
    repo = _init_git_repo(tmp_path / "repo")
    wt_dir = tmp_path / "worktrees"
    sql_001 = (board_mod.MIGRATIONS / "001_board.sql").read_text(encoding="utf-8")
    sql_003 = (board_mod.MIGRATIONS / "003_delegation.sql").read_text(encoding="utf-8")

    with _temp_db() as isolated_url:
        # 1. Start from an existing 001_board.sql-only DB (no board.card_dependencies table)
        con = psycopg2.connect(isolated_url)
        try:
            with con:
                with con.cursor() as cur:
                    cur.execute(sql_001)
                    cur.execute(
                        "INSERT INTO board.cards (title, body, status, created_by) "
                        "VALUES ('Pre-migration card', 'Old shape', 'ready', 'test') RETURNING id"
                    )
                    pre_id = cur.fetchone()[0]
                    # Upgrade existing DB with 003_delegation.sql under empty search_path (and re-run for idempotency)
                    cur.execute("SET LOCAL search_path = ''")
                    cur.execute(sql_003)
                    cur.execute(sql_003)
                    cur.execute("SELECT target_harness, review_tier FROM board.cards WHERE id = %s", (pre_id,))
                    assert cur.fetchone() == (None, "auto")
                    cur.execute("SELECT pg_catalog.to_regclass('board.card_dependencies')")
                    assert cur.fetchone()[0] is None
                    assert dispatch.unfinished_dependencies(cur, pre_id) == []
                    # Identity is required before any board command. It does not create the
                    # dependency table, so dispatch can still run without one.
                    cur.execute("SET LOCAL search_path = ''")
                    cur.execute((board_mod.MIGRATIONS / "005_board_identity.sql").read_text(encoding="utf-8"))
                    pointer = board_mod.load_pointer()
                    cur.execute(
                        "insert into board.identity (singleton, repo, board_id) values (true, %s, %s)",
                        (pointer["repo"], pointer["board_id"]),
                    )
        finally:
            con.close()

        # 2. Without board.card_dependencies, dispatch succeeds cleanly (dry-run)
        b = Board(isolated_url, actor="antigravity")
        dep = b.add("Upstream dependency", status="ready")
        child = b.add("Downstream card", body="Needs upstream first.", status="ready")
        dispatch.delegate(isolated_url, child["id"], "antigravity", actor="antigravity")

        plan = dispatch.dispatch_card(
            child["id"],
            repo_root=repo,
            worktrees_dir=wt_dir,
            board_url=isolated_url,
            dry_run=True,
            home=tmp_path,
        )
        assert plan.card_key == f"OMNI-{child['id']}"
        assert plan.dry_run is True
        assert not (wt_dir / f"omni-{child['id']}").exists()

        # 3. Create board.card_dependencies (matching OMNI-24's schema) and verify blocking + unblocking
        con = psycopg2.connect(isolated_url)
        try:
            with con:
                with con.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE board.card_dependencies (
                            card_id bigint NOT NULL REFERENCES board.cards(id) ON DELETE CASCADE,
                            depends_on_id bigint NOT NULL REFERENCES board.cards(id) ON DELETE CASCADE,
                            created_at timestamptz NOT NULL DEFAULT now(),
                            PRIMARY KEY (card_id, depends_on_id),
                            CHECK (card_id <> depends_on_id)
                        )
                        """
                    )
                    cur.execute(
                        "INSERT INTO board.card_dependencies (card_id, depends_on_id) VALUES (%s, %s)",
                        (child["id"], dep["id"]),
                    )
        finally:
            con.close()

        with pytest.raises(DispatchError, match=f"blocked by unfinished dependencies: OMNI-{dep['id']}"):
            dispatch.dispatch_card(
                child["id"],
                repo_root=repo,
                worktrees_dir=wt_dir,
                board_url=isolated_url,
                dry_run=True,
                home=tmp_path,
            )

        # Completing the dependency unblocks dispatch
        b.move(dep["id"], "done")
        unblocked = dispatch.dispatch_card(
            child["id"],
            repo_root=repo,
            worktrees_dir=wt_dir,
            board_url=isolated_url,
            dry_run=True,
            home=tmp_path,
        )
        assert unblocked.card_id == child["id"]


def test_dispatch_card_creates_worktree_and_sanitizes_child_env_on_execute(db_url, tmp_path, monkeypatch):
    repo = _init_git_repo(tmp_path / "repo")
    wt_dir = tmp_path / "worktrees"
    env_dir = tmp_path / "omni-env"
    env_dir.mkdir()
    (env_dir / "machine.env").write_text("TOP_SECRET_KEY=do-not-leak\n", encoding="utf-8")

    out_file = tmp_path / "child-env.json"
    fake_dsh = _make_executable(
        tmp_path / "bin" / "dsh",
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
Path({str(out_file)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "agent": os.environ.get("OMNI_AGENT"),
    "has_board_url": "OMNI_BOARD_URL" in os.environ,
    "has_secret": "TOP_SECRET_KEY" in os.environ,
}}))
""",
    )
    monkeypatch.setenv("DSH_BIN", str(fake_dsh))
    monkeypatch.setenv("OMNI_ENV_DIR", str(env_dir))
    monkeypatch.setenv("OMNI_BOARD_URL", db_url)
    monkeypatch.setenv("TOP_SECRET_KEY", "do-not-leak")

    b = Board(db_url, actor="antigravity")
    card = b.add("Execute harness safely", body="Verify worktree + secret isolation.", status="ready")
    dispatch.delegate(db_url, card["id"], "dsh", actor="antigravity")

    plan = dispatch.dispatch_card(
        card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=False,
        execute=True,
        home=tmp_path,
    )
    assert plan.executed is True
    assert plan.exit_code == 0
    assert plan.worktree_created is True
    assert plan.env == {"OMNI_AGENT": "dsh"}

    recorded = json.loads(out_file.read_text(encoding="utf-8"))
    assert Path(recorded["cwd"]).resolve() == (wt_dir / f"omni-{card['id']}").resolve()
    assert recorded["agent"] == "dsh"
    assert recorded["has_board_url"] is False
    assert recorded["has_secret"] is False
    assert recorded["argv"][0] == "-p"
    assert f"OMNI-{card['id']}" in recorded["argv"][1]


def test_dispatch_cli_subcommands(db_url, tmp_path, monkeypatch):
    repo = _init_git_repo(tmp_path / "repo")
    wt_dir = tmp_path / "worktrees"
    monkeypatch.setenv("OMNI_BOARD_URL", db_url)
    monkeypatch.setenv("OMNI_AGENT", "antigravity")

    b = Board(db_url, actor="antigravity")
    card = b.add("CLI dispatch card", body="Must plan cleanly.", status="ready")

    parser = argparse.ArgumentParser()
    dispatch.add_arguments(parser)

    def run_cli(*argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = dispatch.run(parser.parse_args(list(argv)))
        return code, buf.getvalue()

    code, out = run_cli("harnesses", "--repo-root", str(repo), "--json")
    assert code == 0
    names = [h["harness"] for h in json.loads(out)]
    assert names == list(dispatch.DISPATCH_HARNESSES)

    code, out = run_cli("delegate", str(card["id"]), "--harness", "codex", "--review-tier", "human", "--json")
    assert code == 0
    assert json.loads(out)["target_harness"] == "codex"

    code, out = run_cli(
        "plan",
        f"OMNI-{card['id']}",
        "--repo-root",
        str(repo),
        "--worktrees-dir",
        str(wt_dir),
        "--json",
    )
    assert code == 0
    planned = json.loads(out)
    assert planned["harness"] == "codex"
    assert planned["dry_run"] is True
    assert planned["env"] == {"OMNI_AGENT": "codex"}

    code, out = run_cli(
        "run",
        str(card["id"]),
        "--harness",
        "antigravity",
        "--repo-root",
        str(repo),
        "--worktrees-dir",
        str(wt_dir),
        "--json",
    )
    assert code == 0
    ran = json.loads(out)
    assert ran["dry_run"] is True
    assert ran["executed"] is False
    assert ran["mode"] == "handoff"


def test_child_env_strips_secret_globs_and_keeps_allowlist(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "gh")
    monkeypatch.setenv("GITHUB_TOKEN", "ght")
    monkeypatch.setenv("PGPASSWORD", "pw")
    monkeypatch.setenv("ATMA_BEARER_TOKEN", "bearer")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg")
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    monkeypatch.setenv("ATMA_SECRET", "sec")
    monkeypatch.setenv("DB_PASSWORD", "pw2")
    monkeypatch.setenv("PGHOST", "localhost")
    monkeypatch.setenv("PGPORT", "5432")
    monkeypatch.setenv("PGUSER", "postgres")
    monkeypatch.setenv("PGDATABASE", "postgres")
    monkeypatch.setenv("OMNI_PROTECTED_HOMES", "/home/instance:~instance")
    monkeypatch.setenv("SAFE_MODE", "1")
    monkeypatch.setenv("OMNI_BOARD_URL", "postgresql://board")
    monkeypatch.delenv("OMNI_ENV_DIR", raising=False)
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    (env_dir / "machine.env").write_text(
        "PGHOST=from-file\nLEAKED_FROM_FILE=1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OMNI_ENV_DIR", str(env_dir))

    child = dispatch._sanitized_child_env({"OMNI_AGENT": "pi"}, home=tmp_path)
    for key in (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "PGPASSWORD",
        "ATMA_BEARER_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "OPENAI_API_KEY",
        "ATMA_SECRET",
        "DB_PASSWORD",
        "OMNI_BOARD_URL",
        "LEAKED_FROM_FILE",
        "OMNI_ENV_DIR",
    ):
        assert key not in child, key
    assert child["PGHOST"] == "localhost"
    assert child["PGPORT"] == "5432"
    assert child["PGUSER"] == "postgres"
    assert child["PGDATABASE"] == "postgres"
    assert child["OMNI_PROTECTED_HOMES"] == "/home/instance:~instance"
    assert child["SAFE_MODE"] == "1"
    assert child["OMNI_AGENT"] == "pi"


# ------------------------------------------------------------------ prompt & command builder tests

def test_build_prompt_produces_structured_non_vague_brief(tmp_path):
    card = {
        "id": 25,
        "title": "Add multi-harness card delegation",
        "body": "Deliverables:\n- Migration 003\n- Dispatch module\n- Comprehensive tests",
        "scope": "base",
        "priority": 2,
        "review_tier": "human",
        "target_harness": "codex",
    }
    wt = tmp_path / "worktrees" / "omni-25"
    repo = tmp_path / "repo"
    prompt = dispatch.build_prompt(
        card,
        worktree=wt,
        branch="agent/codex/omni-25-add-multi-harness-card-delegation",
        repo_root=repo,
        agent_id="codex",
    )
    for expected in (
        "OMNI-25",
        "Add multi-harness card delegation",
        "Scope: base",
        "Priority: p2",
        "Review Tier: human",
        "Deliverables:",
        str(wt),
        "agent/codex/omni-25-add-multi-harness-card-delegation",
        "Card: OMNI-25",
        "Agent: codex",
        "python3 scripts/hygiene.py",
        "python3 scripts/check_trailers.py origin/main..HEAD",
    ):
        assert expected in prompt


def test_build_launch_all_six_harnesses_and_local_binary_resolution(tmp_path):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt" / "omni-25"
    wt.mkdir(parents=True)
    fake_path_bin = tmp_path / "path-bin"

    claude_bin = _make_executable(fake_path_bin / "claude")
    codex_bin = _make_executable(fake_path_bin / "codex")
    opencode_bin = _make_executable(tmp_path / ".local" / "bin" / "opencode")
    pi_bin = _make_executable(repo / "core" / "harnesses" / "pi" / "node_modules" / ".bin" / "pi")
    dsh_bin = _make_executable(repo / "core" / "harnesses" / "dsh" / "node_modules" / ".bin" / "dsh")

    env = {"PATH": str(fake_path_bin)}
    prompt = "Structured brief for OMNI-25"

    p_claude = dispatch.build_launch(
        "claude-code", prompt, worktree=wt, model="claude-sonnet", repo_root=repo, env=env, home=tmp_path
    )
    assert p_claude.available is True
    assert p_claude.argv == [str(claude_bin), "-p", prompt, "--model", "claude-sonnet"]
    assert p_claude.env == {"OMNI_AGENT": "claude-code"}

    p_codex = dispatch.build_launch(
        "codex", prompt, worktree=wt, model="gpt-5-codex", repo_root=repo, env=env, home=tmp_path
    )
    assert p_codex.available is True
    assert p_codex.argv == [str(codex_bin), "exec", "-m", "gpt-5-codex", prompt]
    assert p_codex.env == {"OMNI_AGENT": "codex"}

    p_ag = dispatch.build_launch(
        "antigravity", prompt, worktree=wt, repo_root=repo, env=env, home=tmp_path
    )
    assert p_ag.available is True
    assert p_ag.mode == "handoff"
    assert p_ag.argv == []
    assert p_ag.env == {"OMNI_AGENT": "antigravity"}
    assert p_ag.handoff["worktree"] == str(wt)
    assert p_ag.handoff["prompt"] == prompt

    p_oc = dispatch.build_launch(
        "opencode", prompt, worktree=wt, model="x/y", repo_root=repo, env=env, home=tmp_path
    )
    assert p_oc.available is True
    assert p_oc.argv == [str(opencode_bin), "run", "--agent", "omni-dev", "-m", "x/y", prompt]
    assert p_oc.env == {"OMNI_AGENT": "opencode/omni-dev"}

    p_pi = dispatch.build_launch(
        "pi", prompt, worktree=wt, model="m-pi", repo_root=repo, env=env, home=tmp_path
    )
    assert p_pi.available is True
    assert p_pi.argv == [str(pi_bin), "-p", "--model", "m-pi", prompt]
    assert p_pi.env == {"OMNI_AGENT": "pi"}
    p_pi_approved = dispatch.build_launch(
        "pi", prompt, worktree=wt, model="m-pi", repo_root=repo, env=env, home=tmp_path, approve=True
    )
    assert p_pi_approved.argv == [str(pi_bin), "-p", "--approve", "--model", "m-pi", prompt]

    p_dsh = dispatch.build_launch(
        "dsh", prompt, worktree=wt, model="deepseek-chat", repo_root=repo, env=env, home=tmp_path
    )
    assert p_dsh.available is True
    assert p_dsh.argv == [str(dsh_bin), "-p", prompt, "--model", "deepseek-chat"]
    assert p_dsh.env == {"OMNI_AGENT": "dsh"}

    # Missing binary still returns an inspectable dry-run plan marked unavailable
    p_missing = dispatch.build_launch(
        "dsh", prompt, worktree=wt, repo_root=tmp_path / "empty-repo", env={"PATH": ""}, home=tmp_path
    )
    assert p_missing.available is False
    assert p_missing.argv == ["dsh", "-p", prompt]
    assert "not installed" in p_missing.unavailable_reason


# ------------------------------------------------------------------ dsh adapter & registry tests

def test_dsh_registered_and_adapter_builds_and_parses_usage_fail_closed(tmp_path):
    assert "dsh" in HARNESS_KINDS
    reg_file = tmp_path / "registry.yaml"
    reg_file.write_text(
        "version: 1\n"
        "harnesses:\n"
        "  dsh: {kind: dsh, bin: /bin/echo}\n"
        "domains:\n"
        "  omni: {workdir: /tmp}\n"
        "jobs:\n"
        "  eval: {domain: omni, harness: dsh, prompt: 'ping', model: 'deepseek-reasoner'}\n",
        encoding="utf-8",
    )
    reg = load_registry(reg_file)
    assert reg.harnesses["dsh"].kind == "dsh"

    harness = Harness("dsh", "dsh", "/bin/echo")
    job = Job(name="eval", domain="omni", harness="dsh", prompt="ping", model="deepseek-reasoner")
    inv = adapters.build(harness, job, "ping", tmp_path)
    assert inv.argv == ["/bin/echo", "-p", "ping", "--model", "deepseek-reasoner"]

    # Plain text or uncosted JSON fails closed to unknown cost (None)
    assert adapters.usage(harness, inv, "plain text response").cost_usd is None
    assert adapters.usage(harness, inv, json.dumps({"usage": {"input_tokens": 100}})).cost_usd is None
    assert adapters.usage(harness, inv, json.dumps({"usage": {"cost_usd": True}})).cost_usd is None

    # Valid JSONL usage sums cost and tokens
    stdout = "\n".join([
        json.dumps({"type": "text", "text": "thinking"}),
        json.dumps({"model": "deepseek-reasoner", "usage": {"cost_usd": 0.0012, "input_tokens": 500, "output_tokens": 50}}),
        json.dumps({"model": "deepseek-reasoner", "usage": {"cost": {"total": 0.0008}, "input": 200, "output": 25}}),
    ])
    used = adapters.usage(harness, inv, stdout)
    assert round(used.cost_usd, 6) == 0.002
    assert (used.tokens_in, used.tokens_out, used.cost_source) == (700, 75, "dsh_events")
    assert used.model == "deepseek-reasoner"

    # Partial costed + uncosted usage fails closed
    partial = "\n".join([
        json.dumps({"usage": {"cost_usd": 0.001}}),
        json.dumps({"usage": {"input_tokens": 10}}),
    ])
    assert adapters.usage(harness, inv, partial).cost_usd is None


# ------------------------------------------------------------------ live-instance & wrapper tests

def test_live_instance_checkout_is_refused(tmp_path):
    fake_home = tmp_path / "home"
    live_tree = _init_git_repo(fake_home / "omni", branch="instance/prod")

    with pytest.raises(DispatchError, match="live instance"):
        dispatch.check_not_live_instance(live_tree, home=fake_home)

    with pytest.raises(DispatchError, match="live instance"):
        dispatch.build_launch("codex", "brief", worktree=live_tree, home=fake_home)

    with pytest.raises(DispatchError, match="live instance"):
        dispatch.build_launch("codex", "brief", worktree=live_tree / "nested", home=fake_home)

    with pytest.raises(DispatchError, match="live instance"):
        dispatch.dispatch_card(
            25,
            harness="codex",
            repo_root=live_tree,
            worktrees_dir=tmp_path / "wt",
            home=fake_home,
        )

    # A separate worktree directory is allowed, and $HOME/omni on main is allowed
    worktree_dir = fake_home / "worktrees" / "omni-25"
    worktree_dir.mkdir(parents=True)
    dispatch.check_not_live_instance(worktree_dir, home=fake_home)

    non_instance = _init_git_repo(tmp_path / "home2" / "omni", branch="main")
    dispatch.check_not_live_instance(non_instance, home=tmp_path / "home2")


def test_omni_dispatch_wrapper_isolates_secrets_and_runs_this_core(tmp_path):
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    decoy = tmp_path / "decoy-core"
    (decoy / "omni_core").mkdir(parents=True)
    (decoy / "omni_core" / "__init__.py").write_text("", encoding="utf-8")
    (decoy / "omni_core" / "cli.py").write_text("import sys; print('DECOY'); sys.exit(3)\n", encoding="utf-8")
    (env_dir / "machine.env").write_text(
        f'PYTHONPATH="{decoy}"\n'
        'OMNI_BOARD_URL="postgresql:///board_test"\n'
        'UNRELATED_SECRET="super-secret"\n',
        encoding="utf-8",
    )

    # 1. Verify wrapper runs this checkout's omni_core even when machine.env sets decoy PYTHONPATH
    env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "OMNI_ENV_DIR": str(env_dir),
        "OMNI_SVC": str(CORE_DIR / "bin" / "omni-svc"),
        "OMNI_PYTHON": sys.executable,
    }
    res = subprocess.run(
        [str(REPO_DIR / "scripts" / "omni-dispatch"), "harnesses", "--json"],
        env=env,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    assert "DECOY" not in res.stdout
    parsed = json.loads(res.stdout)
    assert [row["harness"] for row in parsed] == list(dispatch.DISPATCH_HARNESSES)

    # 2. Verify wrapper passes OMNI_BOARD_URL from omni-svc while NOT leaking UNRELATED_SECRET
    probe_py = _make_executable(
        tmp_path / "probe-python",
        f"""#!{sys.executable}
import json, os
print(json.dumps({{
    "board_url": os.environ.get("OMNI_BOARD_URL"),
    "has_secret": "UNRELATED_SECRET" in os.environ,
    "pythonpath": os.environ.get("PYTHONPATH"),
}}))
""",
    )
    probe_env = {**env, "OMNI_PYTHON": str(probe_py)}
    probe = subprocess.run(
        [str(REPO_DIR / "scripts" / "omni-dispatch"), "harnesses"],
        env=probe_env,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert probe.returncode == 0, probe.stderr
    info = json.loads(probe.stdout)
    assert info["board_url"] == "postgresql:///board_test"
    assert info["has_secret"] is False
    pythonpath = [Path(part).resolve() for part in info["pythonpath"].split(os.pathsep)]
    assert pythonpath == [CORE_DIR.resolve(), (REPO_DIR / "lib" / "src").resolve()]
    assert decoy.resolve() not in pythonpath


def test_dispatch_profile_soul_tree_across_all_harnesses(tmp_path):
    wt = tmp_path / "omni-44"
    wt.mkdir()
    card = {
        "id": 44,
        "title": "Expand Soul Tree math branch",
        "body": "Add clean siblings with contrastive rubrics.",
        "scope": "base",
        "priority": 2,
        "review_tier": "auto",
        "target_harness": "codex",
    }

    prompt = dispatch.build_prompt(
        card,
        worktree=wt,
        branch="agent/codex/omni-44-soul-tree-math",
        repo_root=REPO_DIR,
        agent_id="codex",
        profile="soul-tree",
    )
    assert "Scoped Agent Profile: `soul-tree` (`OMNI_SCOPE=soul-tree`)" in prompt
    assert "atma/soul_tree/AGENTS.md" in prompt
    assert "atma/bin/atma soul-tree probe" in prompt
    assert "atma/bin/atma soul-tree board" in prompt
    assert "atma/soul_tree/**" in prompt
    assert "NO artificial global node count cap" in prompt
    assert "atma/soul_tree/drift_policy.yaml" in prompt
    assert "atma/bin/atma soul-tree audit --strict --semantic" in prompt

    # Default profile does NOT inject soul-tree scope section
    default_prompt = dispatch.build_prompt(
        card,
        worktree=wt,
        branch="agent/codex/omni-44-default",
        repo_root=REPO_DIR,
        agent_id="codex",
    )
    assert "OMNI_SCOPE=soul-tree" not in default_prompt

    # Every supported harness gets OMNI_SCOPE=soul-tree and profile="soul-tree"
    fake_bin = tmp_path / "fake-bin"
    for h_name in ("claude", "codex", "opencode", "pi", "dsh"):
        _make_executable(fake_bin / h_name)
    env_map = {"PATH": str(fake_bin)}

    for harness in dispatch.DISPATCH_HARNESSES:
        plan = dispatch.build_launch(
            harness,
            prompt,
            worktree=wt,
            repo_root=REPO_DIR,
            env=env_map,
            home=tmp_path,
            profile="soul-tree",
        )
        assert plan.profile == "soul-tree"
        assert plan.env["OMNI_SCOPE"] == "soul-tree"
        assert "OMNI_AGENT" in plan.env
        assert "OMNI_SCOPE=soul-tree" in plan.prompt
        if harness == "antigravity":
            assert plan.handoff is not None
            assert plan.handoff["profile"] == "soul-tree"
            assert plan.handoff["env"]["OMNI_SCOPE"] == "soul-tree"
        else:
            assert prompt in plan.argv

    # Default profile leaves env without OMNI_SCOPE
    default_plan = dispatch.build_launch(
        "codex",
        default_prompt,
        worktree=wt,
        repo_root=REPO_DIR,
        env=env_map,
        home=tmp_path,
    )
    assert default_plan.profile == "default"
    assert "OMNI_SCOPE" not in default_plan.env

    # Unknown profile raises DispatchError
    with pytest.raises(DispatchError, match="unknown profile"):
        dispatch.build_launch(
            "codex",
            prompt,
            worktree=wt,
            repo_root=REPO_DIR,
            env=env_map,
            home=tmp_path,
            profile="nonexistent",
        )

    # CLI argument parser supports --profile soul-tree for both plan and run (and defaults to None for auto-selection)
    parser = argparse.ArgumentParser()
    dispatch.add_arguments(parser)
    parsed_auto = parser.parse_args(["plan", "44", "--harness", "codex"])
    assert parsed_auto.profile is None
    parsed_plan = parser.parse_args(["plan", "44", "--harness", "codex", "--profile", "soul-tree"])
    assert parsed_plan.profile == "soul-tree"
    parsed_run = parser.parse_args(["run", "44", "--harness", "antigravity", "--profile", "soul-tree"])
    assert parsed_run.profile == "soul-tree"


def test_dispatch_auto_profiles_soul_tree_domain_and_respects_explicit_override(db_url, tmp_path, monkeypatch):
    repo = _init_git_repo(tmp_path / "repo")
    wt_dir = tmp_path / "worktrees"
    monkeypatch.setenv("OMNI_BOARD_URL", db_url)
    monkeypatch.setenv("OMNI_AGENT", "antigravity")

    b = Board(db_url, actor="antigravity")
    st_card = b.add(
        "Expand literature branch",
        body="Add world literature leaf with contrastive excludes.",
        status="ready",
        priority=2,
        domain="soul-tree",
        labels=["missing-node", "literature"],
        metadata={"failure_mode": "missing_soul_tree_node", "node_id": "learning/literature"},
    )
    dispatch.delegate(db_url, st_card["id"], "codex", actor="antigravity")

    # 1. Auto-select profile="soul-tree" and soul-tree- branch slug when domain == "soul-tree"
    auto_plan = dispatch.dispatch_card(
        st_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert auto_plan.profile == "soul-tree"
    assert auto_plan.domain == "soul-tree"
    assert auto_plan.env == {"OMNI_AGENT": "codex", "OMNI_SCOPE": "soul-tree"}
    assert auto_plan.branch == f"agent/codex/omni-{st_card['id']}-soul-tree-expand-literature-branch"
    assert "Scoped Agent Profile: `soul-tree` (`OMNI_SCOPE=soul-tree`)" in auto_plan.prompt
    assert "atma/soul_tree/AGENTS.md" in auto_plan.prompt
    assert "atma/bin/atma soul-tree probe" in auto_plan.prompt
    assert "atma/bin/atma soul-tree board" in auto_plan.prompt
    assert "- Domain: soul-tree" in auto_plan.prompt
    assert "- Labels: missing-node, literature" in auto_plan.prompt
    assert "missing_soul_tree_node" in auto_plan.prompt

    # 2. Explicit --profile default overrides domain auto-selection and avoids soul-tree- branch prefix
    override_plan = dispatch.dispatch_card(
        st_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
        profile="default",
    )
    assert override_plan.profile == "default"
    assert override_plan.domain == "soul-tree"
    assert override_plan.env == {"OMNI_AGENT": "codex"}
    assert override_plan.branch == f"agent/codex/omni-{st_card['id']}-expand-literature-branch"
    assert "OMNI_SCOPE=soul-tree" not in override_plan.prompt

    # 3. Title already starting with "Soul Tree" does not double the soul-tree- prefix
    prefixed_card = b.add("Soul Tree math leaf", status="ready", domain="soul-tree")
    dispatch.delegate(db_url, prefixed_card["id"], "codex", actor="antigravity")
    prefixed_plan = dispatch.dispatch_card(
        prefixed_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert prefixed_plan.branch == f"agent/codex/omni-{prefixed_card['id']}-soul-tree-math-leaf"

    # 4. Existing linked branch on card is preserved
    b.link(prefixed_card["id"], branch="agent/codex/custom-soul-tree-branch")
    linked_plan = dispatch.dispatch_card(
        prefixed_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert linked_plan.branch == "agent/codex/custom-soul-tree-branch"

    # 5. Platform and Atma cards stay default (unfenced, no OMNI_SCOPE); Odin auto-selects odin + OMNI_SCOPE=odin.
    plat_card = b.add("Regular platform task", status="ready", domain="platform")
    dispatch.delegate(db_url, plat_card["id"], "codex", actor="antigravity")
    plat_default = dispatch.dispatch_card(
        plat_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert plat_default.profile == "default"
    assert "OMNI_SCOPE" not in plat_default.env
    assert plat_default.branch == f"agent/codex/omni-{plat_card['id']}-regular-platform-task"

    atma_card = b.add("Regular atma task", status="ready", domain="atma")
    dispatch.delegate(db_url, atma_card["id"], "codex", actor="antigravity")
    atma_default = dispatch.dispatch_card(
        atma_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert atma_default.profile == "default"
    assert "OMNI_SCOPE" not in atma_default.env
    assert "atma/AGENTS.md" in atma_default.prompt

    odin_card = b.add("Fix classifier routing", status="ready", domain="odin")
    dispatch.delegate(db_url, odin_card["id"], "codex", actor="antigravity")
    odin_auto = dispatch.dispatch_card(
        odin_card["id"],
        repo_root=repo,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert odin_auto.profile == "odin"
    assert odin_auto.env == {"OMNI_AGENT": "codex", "OMNI_SCOPE": "odin"}

    # 6. CLI `plan` auto-selects soul-tree when --profile is omitted and respects --profile default
    parser = argparse.ArgumentParser()
    dispatch.add_arguments(parser)

    def run_cli(*argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = dispatch.run(parser.parse_args(list(argv)))
        return code, buf.getvalue()

    code, out = run_cli(
        "plan", str(st_card["id"]),
        "--repo-root", str(repo),
        "--worktrees-dir", str(wt_dir),
        "--json",
    )
    assert code == 0
    cli_auto = json.loads(out)
    assert cli_auto["profile"] == "soul-tree"
    assert cli_auto["env"]["OMNI_SCOPE"] == "soul-tree"
    assert cli_auto["branch"] == f"agent/codex/omni-{st_card['id']}-soul-tree-expand-literature-branch"

    code, out = run_cli(
        "plan", str(st_card["id"]),
        "--profile", "default",
        "--repo-root", str(repo),
        "--worktrees-dir", str(wt_dir),
        "--json",
    )
    assert code == 0
    cli_override = json.loads(out)
    assert cli_override["profile"] == "default"
    assert "OMNI_SCOPE" not in cli_override["env"]
    assert cli_override["branch"] == f"agent/codex/omni-{st_card['id']}-expand-literature-branch"


def test_dispatch_dynamic_profiles_aliases_and_sibling_context(tmp_path):
    profiles = dispatch.discover_profiles(REPO_DIR)
    for expected in ("default", "platform", "atma", "soul-tree", "odin"):
        assert expected in profiles

    # Only fenced scopes (soul-tree, odin) auto-select; atma/platform/omni stay default (unfenced).
    assert dispatch.resolve_profile({"domain": "soul-tree"}, repo_root=REPO_DIR) == "soul-tree"
    assert dispatch.resolve_profile({"domain": "odin"}, repo_root=REPO_DIR) == "odin"
    assert dispatch.resolve_profile({"domain": "omni"}, repo_root=REPO_DIR) == "default"
    assert dispatch.resolve_profile({"domain": "platform"}, repo_root=REPO_DIR) == "default"
    assert dispatch.resolve_profile({"domain": "atma"}, repo_root=REPO_DIR) == "default"
    assert dispatch.resolve_profile({"domain": "unknown-domain"}, repo_root=REPO_DIR) == "default"

    # Explicit unfenced profile gives prompt guidance without setting OMNI_SCOPE.
    atma_section = dispatch.build_scoped_profile_section("atma", REPO_DIR)
    assert "Scoped Agent Profile: `atma` (unfenced guidance)" in atma_section
    assert "atma/AGENTS.md" in atma_section
    assert ".agents/agents/atma/manifest.yaml" in atma_section
    assert "atma/**" in atma_section

    legacy_st = dispatch.build_soul_tree_profile_section(REPO_DIR)
    assert legacy_st == dispatch.build_scoped_profile_section("soul-tree", REPO_DIR)

    # build_prompt injects sibling & dependency context block and non-fenced pointer for atma/platform
    wt = tmp_path / "omni-196"
    wt.mkdir()
    prompt = dispatch.build_prompt(
        {
            "id": 196,
            "title": "Add Dokim rule",
            "body": "Implement deterministic check.",
            "scope": "base",
            "domain": "atma",
            "priority": 2,
            "review_tier": "auto",
        },
        worktree=wt,
        branch="agent/codex/omni-196-add-dokim-rule",
        repo_root=REPO_DIR,
        agent_id="codex",
        sibling_context={
            "siblings": [{"id": 190, "title": "Sibling UI card", "status": "in_progress", "assignee": "pi"}],
            "depends_on": [{"id": 180, "title": "Base schema", "status": "done"}],
            "blocks": [{"id": 200, "title": "Follow-up sweep", "status": "ready"}],
        },
    )
    assert "## Active Sibling & Dependency Context" in prompt
    assert "OMNI-190" in prompt and "Sibling UI card" in prompt and "@pi" in prompt
    assert "OMNI-180" in prompt and "Base schema" in prompt
    assert "OMNI-200" in prompt and "Follow-up sweep" in prompt
    assert "Domain Guidance (`atma`, unfenced)" in prompt
    assert "atma/AGENTS.md" in prompt

    # Explicit --profile omni maps to canonical `platform` profile but does NOT set OMNI_SCOPE
    plan = dispatch.build_launch(
        "antigravity",
        prompt,
        worktree=wt,
        repo_root=REPO_DIR,
        home=tmp_path,
        profile="omni",
    )
    assert plan.profile == "platform"
    assert "OMNI_SCOPE" not in plan.env

    # Fenced profiles (soul-tree, odin) DO set OMNI_SCOPE
    odin_plan = dispatch.build_launch(
        "antigravity",
        prompt,
        worktree=wt,
        repo_root=REPO_DIR,
        home=tmp_path,
        profile="odin",
    )
    assert odin_plan.profile == "odin"
    assert odin_plan.env["OMNI_SCOPE"] == "odin"


def test_fetch_sibling_context_savepoint_does_not_abort_transaction(db_url):
    con = psycopg2.connect(db_url)
    try:
        with con:
            with con.cursor() as cur:
                # Passing a non-integer cid triggers a SQL error inside fetch_sibling_context;
                # the SAVEPOINT must roll it back cleanly so the enclosing transaction stays usable.
                ctx = dispatch.fetch_sibling_context(cur, "not-an-int", "platform")  # type: ignore[arg-type]
                assert ctx == {"siblings": [], "depends_on": [], "blocks": []}
                cur.execute("SELECT 1")
                assert cur.fetchone()[0] == 1
    finally:
        con.close()


def test_unfenced_domain_folder_rules_discovered_from_manifest_with_fallback(tmp_path):
    repo = tmp_path / "repo"
    wt = tmp_path / "wt" / "omni-208"
    wt.mkdir(parents=True)

    # 1. Temporary custom unfenced domain manifest is discovered automatically
    custom_dir = repo / ".agents" / "agents" / "kriya"
    custom_dir.mkdir(parents=True)
    (custom_dir / "manifest.yaml").write_text(
        "version: 1\n"
        "name: kriya\n"
        "scope: kriya\n"
        "folder_rules: kriya/AGENTS.md\n"
        "fence_mode: none\n",
        encoding="utf-8",
    )
    assert "kriya" in dispatch.discover_profiles(repo)
    assert dispatch.resolve_profile({"domain": "kriya"}, repo_root=repo) == "default"

    custom_prompt = dispatch.build_prompt(
        {"id": 208, "title": "Custom domain work", "body": "Do work.", "domain": "kriya"},
        worktree=wt,
        branch="agent/codex/omni-208-custom-domain-work",
        repo_root=repo,
        agent_id="codex",
    )
    assert "## Domain Guidance (`kriya`, unfenced)" in custom_prompt
    assert "Read `kriya/AGENTS.md`" in custom_prompt

    custom_launch = dispatch.build_launch(
        "codex",
        custom_prompt,
        worktree=wt,
        repo_root=repo,
        home=tmp_path,
        profile=dispatch.resolve_profile({"domain": "kriya"}, repo_root=repo),
    )
    assert custom_launch.profile == "default"
    assert "OMNI_SCOPE" not in custom_launch.env

    # 2. Manifest folder_rules overrides _UNFENCED_FOLDER_RULES when present
    atma_dir = repo / ".agents" / "agents" / "atma"
    atma_dir.mkdir(parents=True)
    (atma_dir / "manifest.yaml").write_text(
        "version: 1\nname: atma\nscope: atma\nfolder_rules: custom_atma/AGENTS.md\n",
        encoding="utf-8",
    )
    atma_override_prompt = dispatch.build_prompt(
        {"id": 209, "title": "Atma override", "body": "Body.", "domain": "atma"},
        worktree=wt,
        branch="agent/codex/omni-209-atma-override",
        repo_root=repo,
        agent_id="codex",
    )
    assert "## Domain Guidance (`atma`, unfenced)" in atma_override_prompt
    assert "Read `custom_atma/AGENTS.md`" in atma_override_prompt

    # 3. Missing manifest falls back to _UNFENCED_FOLDER_RULES (including alias omni -> platform)
    platform_prompt = dispatch.build_prompt(
        {"id": 210, "title": "Platform fallback", "body": "Body.", "domain": "omni"},
        worktree=wt,
        branch="agent/codex/omni-210-platform-fallback",
        repo_root=repo,
        agent_id="codex",
    )
    assert "## Domain Guidance (`platform`, unfenced)" in platform_prompt
    assert "Read `core/AGENTS.md`" in platform_prompt

    # 4. Manifest without folder_rules falls back for known domain and omits guidance for custom domain
    (atma_dir / "manifest.yaml").write_text("version: 1\nname: atma\nscope: atma\n", encoding="utf-8")
    atma_fallback_prompt = dispatch.build_prompt(
        {"id": 211, "title": "Atma fallback", "body": "Body.", "domain": "atma"},
        worktree=wt,
        branch="agent/codex/omni-211-atma-fallback",
        repo_root=repo,
        agent_id="codex",
    )
    assert "## Domain Guidance (`atma`, unfenced)" in atma_fallback_prompt
    assert "Read `atma/AGENTS.md`" in atma_fallback_prompt

    no_rules_dir = repo / ".agents" / "agents" / "empty-dom"
    no_rules_dir.mkdir(parents=True)
    (no_rules_dir / "manifest.yaml").write_text(
        "version: 1\nname: empty-dom\nscope: empty-dom\nfolder_rules: \"   \"\n",
        encoding="utf-8",
    )
    empty_prompt = dispatch.build_prompt(
        {"id": 212, "title": "No rules", "body": "Body.", "domain": "empty-dom"},
        worktree=wt,
        branch="agent/codex/omni-212-no-rules",
        repo_root=repo,
        agent_id="codex",
    )
    assert "Domain Guidance" not in empty_prompt

    # 5. Fenced domain overridden to profile="default" does not render unfenced Domain Guidance
    fenced_override = dispatch.build_prompt(
        {"id": 213, "title": "Fenced override", "body": "Body.", "domain": "soul-tree"},
        worktree=wt,
        branch="agent/codex/omni-213-fenced-override",
        repo_root=REPO_DIR,
        agent_id="codex",
        profile="default",
    )
    assert "Domain Guidance" not in fenced_override

    # 6. Path-traversal domain names are ignored safely
    traversal_prompt = dispatch.build_prompt(
        {"id": 214, "title": "Bad domain", "body": "Body.", "domain": "../kriya"},
        worktree=wt,
        branch="agent/codex/omni-214-bad-domain",
        repo_root=repo,
        agent_id="codex",
    )
    assert "Domain Guidance" not in traversal_prompt

    # 7. Real repo raga manifest is discovered by build_prompt without fencing
    assert "raga" in dispatch.discover_profiles(REPO_DIR)
    assert dispatch.resolve_profile({"domain": "raga"}, repo_root=REPO_DIR) == "default"
    raga_prompt = dispatch.build_prompt(
        {
            "id": 203,
            "title": "Add Raga MVP rhythm jobs",
            "body": "Ship MVP scheduled rhythm jobs for Raga.",
            "scope": "base",
            "domain": "raga",
            "priority": 3,
            "review_tier": "auto",
        },
        worktree=wt,
        branch="agent/codex/omni-203-add-raga-mvp-rhythm-jobs",
        repo_root=REPO_DIR,
        agent_id="codex",
    )
    assert "## Domain Guidance (`raga`, unfenced)" in raga_prompt
    assert "Read `raga/AGENTS.md`" in raga_prompt
    assert "OMNI_SCOPE=raga" not in raga_prompt


def test_dispatch_raga_domain_discovers_real_manifest_without_scope_fence(db_url, tmp_path):
    wt_dir = tmp_path / "worktrees"

    b = Board(db_url, actor="antigravity")
    raga_card = b.add(
        "Raga rhythm job",
        body="Consume Spotify telemetry cleanly.",
        status="ready",
        domain="raga",
    )
    dispatch.delegate(db_url, raga_card["id"], "codex", actor="antigravity")

    plan = dispatch.dispatch_card(
        raga_card["id"],
        repo_root=REPO_DIR,
        worktrees_dir=wt_dir,
        board_url=db_url,
        dry_run=True,
        home=tmp_path,
    )
    assert plan.domain == "raga"
    assert plan.profile == "default"
    assert plan.env == {"OMNI_AGENT": "codex"}
    assert "OMNI_SCOPE" not in plan.env
    assert "## Domain Guidance (`raga`, unfenced)" in plan.prompt
    assert "Read `raga/AGENTS.md`" in plan.prompt


def test_resolve_harness_bin_pi_falls_back_to_managed_agent_bin(tmp_path):
    managed = _make_executable(tmp_path / ".pi" / "agent" / "bin" / "pi")
    resolved = dispatch.resolve_harness_bin("pi", env={"PATH": ""}, home=tmp_path)
    assert resolved == str(managed)


def test_build_launch_pi_provider_with_and_without_model(tmp_path):
    _make_executable(tmp_path / ".pi" / "agent" / "bin" / "pi")
    wt = tmp_path / "wt"
    wt.mkdir()
    plan = dispatch.build_launch(
        "pi",
        "triage",
        worktree=wt,
        model="deepseek/deepseek-v4.1-flash-1214",
        provider="openrouter",
        env={"PATH": ""},
        home=tmp_path,
        profile="soul-tree",
        approve=True,
    )
    assert plan.env == {"OMNI_AGENT": "pi", "OMNI_SCOPE": "soul-tree"}
    assert plan.argv[-5:] == [
        "--approve",
        "--provider",
        "openrouter",
        "--model",
        "deepseek/deepseek-v4.1-flash-1214",
        "triage",
    ][-5:]
    assert "--approve" in plan.argv

    with pytest.raises(dispatch.DispatchError, match="--provider requires --model"):
        dispatch.build_launch("pi", "triage", worktree=wt, provider="openrouter", env={"PATH": ""}, home=tmp_path)

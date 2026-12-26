"""Rhythm jobs: derived from ingested telemetry, ledgered, hooks off by default."""
from __future__ import annotations

import ast
import json
from pathlib import Path

from raga import db, hooks, rhythm
from raga.ingest import Ingestor

from test_ingest import full_batch

RAGA_DIR = Path(__file__).resolve().parents[1]


def one(conn, sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        row = cur.fetchone()
    conn.rollback()
    return row


def seed_play(conn, item_id, played_at, duration_ms=180000, name=None):
    with conn, conn.cursor() as cur:
        cur.execute(
            """
            insert into raga.items (provider, item_type, item_id, name)
            values ('spotify', 'track', %s, %s)
            on conflict do nothing
            """,
            (item_id, name or item_id),
        )
        cur.execute(
            """
            insert into raga.plays (provider, item_type, item_id, played_at, duration_ms, source)
            values ('spotify', 'track', %s, %s, %s, 'recently_played')
            on conflict do nothing
            """,
            (item_id, played_at, duration_ms),
        )


def test_rhythm_modules_never_import_atma_or_spotify_plugin():
    for name in ("rhythm.py", "hooks.py", "ingest.py"):
        tree = ast.parse((RAGA_DIR / name).read_text())
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        joined = " ".join(imported)
        assert "atma" not in joined
        assert "spotify" not in joined
        assert "omnikit" not in joined
    ingest_src = (RAGA_DIR / "ingest.py").read_text()
    assert "rhythm" not in ingest_src
    assert "hooks" not in ingest_src


def test_hooks_are_disabled_unless_explicitly_enabled(monkeypatch):
    monkeypatch.delenv("RAGA_SOUL_TREE_HOOKS", raising=False)
    assert hooks.enabled(False) is False
    assert hooks.enabled(True) is True
    monkeypatch.setenv("RAGA_SOUL_TREE_HOOKS", "1")
    assert hooks.enabled(False) is True


def test_empty_run_is_ledgered_and_writes_no_hooks(conn):
    summary = rhythm.run(conn, day="2026-12-10")
    assert summary["ok"] is True and summary["hooks_enabled"] is False
    assert summary["hook_rows"] == 0
    row = one(conn, "select job, ok, hooks_enabled, hook_rows from raga.rhythm_runs where id = %s",
              (summary["run_id"],))
    assert row == ("all", True, False, 0)
    assert one(conn, "select count(*) from raga.hook_candidates")[0] == 0
    day = one(conn, "select plays, listened_ms, sessions from raga.rhythm_days where day = '2026-12-10'")
    assert day == (0, 0, 0)


def test_daily_and_sessions_follow_plays_and_rerun_is_idempotent(conn):
    seed_play(conn, "tr1", "2026-12-10T11:00:00+00:00", 180000)
    seed_play(conn, "tr2", "2026-12-10T11:04:00+00:00", 120000)
    seed_play(conn, "tr3", "2026-12-10T13:00:00+00:00", 60000)
    first = rhythm.run(conn, job="all", day="2026-12-10")
    day = one(conn, """select plays, listened_ms, distinct_items, sessions
                       from raga.rhythm_days where provider='spotify' and day='2026-12-10'""")
    assert day == (3, 360000, 3, 2)
    sessions = one(conn, "select count(*) from raga.rhythm_sessions where provider='spotify'")
    assert sessions[0] == 2
    second = rhythm.run(conn, job="all", day="2026-12-10")
    assert second["run_id"] != first["run_id"]
    assert one(conn, "select count(*) from raga.rhythm_runs")[0] == 2
    assert one(conn, """select plays, listened_ms, sessions from raga.rhythm_days
                        where day='2026-12-10'""") == (3, 360000, 2)
    assert one(conn, "select count(*) from raga.rhythm_sessions")[0] == 2


def test_hooks_emit_only_language_tagged_listening(conn):
    seed_play(conn, "song", "2026-12-10T11:00:00+00:00", 180000, name="Casual")
    seed_play(conn, "show", "2026-12-10T11:10:00+00:00", 600000, name="News")
    with conn, conn.cursor() as cur:
        cur.execute(
            """
            insert into raga.item_tags (provider, item_type, item_id, tag, source)
            values ('spotify', 'track', 'show', 'lang:ja', 'ingest')
            """
        )
    quiet = rhythm.run(conn, day="2026-12-10")
    assert quiet["hook_rows"] == 0
    assert one(conn, "select count(*) from raga.hook_candidates")[0] == 0

    loud = rhythm.run(conn, day="2026-12-10", hooks_flag=True)
    assert loud["hooks_enabled"] is True and loud["hook_rows"] == 1
    kind, hint, evidence = one(
        conn, "select kind, node_hint, evidence from raga.hook_candidates where run_id = %s",
        (loud["run_id"],),
    )
    assert kind == "language_immersion" and hint is None
    assert evidence["item_id"] == "show" and evidence["tag"] == "lang:ja"
    assert one(conn, "select count(*) from raga.hook_candidates")[0] == 1


def test_ingest_does_not_run_rhythm_jobs(conn):
    summary = Ingestor(conn, "spotify").run(full_batch())
    assert summary["rejected"] == 0 and summary["applied"] == summary["received"]
    assert one(conn, "select count(*) from raga.plays")[0] >= 1
    assert one(conn, "select count(*) from raga.rhythm_runs")[0] == 0
    rhythm.run(conn)
    assert one(conn, "select count(*) from raga.rhythm_days")[0] >= 1
    assert one(conn, "select ok from raga.ingest_runs order by id desc limit 1")[0] is True


def test_cli_rhythm_run_and_status(raga_dsn, no_machine_env):
    from test_cli_and_handoff import run

    env = {"RAGA_DATABASE_URL": raga_dsn}
    assert run(["migrate"], env_extra=env).returncode == 0
    done = run(["rhythm", "run", "--day", "2026-12-10", "--json"], env_extra=env)
    assert done.returncode == 0, done.stderr
    body = json.loads(done.stdout)
    assert body["ok"] is True and body["hooks_enabled"] is False
    status = json.loads(run(["rhythm", "status", "--json"], env_extra=env).stdout)
    assert status["counts"]["days"] == 1
    assert status["runs"][0]["id"] == body["run_id"]

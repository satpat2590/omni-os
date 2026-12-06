"""Omni OS Core plugin runtime tests against a real local Postgres database.

Tests migration 003_plugins.sql, PluginManager CRUD, health checks, multi-sink sync
(omni_db, jsonl, composite), CLI handoff to Atma (`atma plugin ingest` + `atma dokim run`),
`migrate-from-atma` export+handoff idempotency, registry optional `plugins:` support,
and the `omni plugin ...` CLI.
"""
from __future__ import annotations

import io
import json
import os
import textwrap
import uuid
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from omnikit.plugins import (
    AtmaCompatSpec,
    AuthSpec,
    HealthResult,
    JsonlDumpSink,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    StreamSpec,
    SyncResult,
    records_from_jsonl,
    register_plugin,
    unregister_plugin,
)
from omni_core import cli, plugins as plugins_mod, registry as registry_mod
from omni_core.ledger import Ledger
from omni_core.plugins import CommandResult, PluginCoreError, PluginManager

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")


@pytest.fixture(scope="module")
def omni_db_url():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"omni_plugins_test_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    applied = Ledger(dsn).migrate()
    assert "003_plugins.sql" in applied
    # Verify idempotency: running migrate a second time succeeds cleanly
    assert "003_plugins.sql" in Ledger(dsn).migrate()
    yield dsn
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


class _MockWearablePlugin:
    """Offline test provider registered temporarily for end-to-end Core plugin tests."""

    def __init__(self, plugin_id: str = "mock_whoop") -> None:
        self._id = plugin_id
        self.strain = 14.0
        self.fail_pull = False

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Mock Wearable",
            description="Test provider",
            auth=AuthSpec(kind="oauth2", env_vars=("OMNI_PLUGIN_MOCK_WHOOP_TOKEN",)),
            streams=(
                StreamSpec("workouts", "workout"),
                StreamSpec("cycles", "daily_hr"),
            ),
            default_schedule="every 30m",
            atma_compat=AtmaCompatSpec(
                compatible=True,
                dokim_sources=(self._id,),
                signal_types=("workout", "daily_hr"),
                suggested_subtrees=("physical/movement",),
            ),
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        if not env.get("OMNI_PLUGIN_MOCK_WHOOP_TOKEN"):
            return HealthResult(ok=False, status="auth_missing", detail="missing token")
        return HealthResult(ok=True, status="ok", latency_ms=12, detail="ok", account_hint="user:7")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        if self.fail_pull:
            return SyncResult(plugin_id=self._id, ok=False, errors=["upstream 503"])
        recs = [
            PluginRecord(
                plugin_id=self._id,
                stream="workouts",
                external_id="workout:900",
                record_type="workout",
                observed_at=datetime(2026, 4, 10, 14, 0, tzinfo=timezone.utc),
                ended_at=datetime(2026, 4, 10, 14, 45, tzinfo=timezone.utc),
                normalized={
                    "duration_min": 45.0,
                    "strain": self.strain,
                    "sport_id": 45,
                    "sport": "weightlifting",
                    "avg_hr_bpm": 140.0,
                    "max_hr_bpm": 170.0,
                    "kilojoules": 1500.0,
                    "zone_duration_ms": {},
                    "elevated_minutes": 30.0,
                },
                raw={"id": 900},
            ),
            PluginRecord(
                plugin_id=self._id,
                stream="cycles",
                external_id="cycle:900",
                record_type="daily_hr",
                observed_at=datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc),
                ended_at=datetime(2026, 4, 10, 23, 59, tzinfo=timezone.utc),
                normalized={
                    "avg_hr_bpm": 70.0,
                    "max_hr_bpm": 170.0,
                    "resting_hr_bpm": 52.0,
                    "hr_delta_bpm": 118.0,
                    "strain": self.strain,
                    "kilojoules": 9000.0,
                    "elevated_minutes": None,
                },
                raw={"id": 900},
            ),
        ]
        return SyncResult(
            plugin_id=self._id,
            ok=True,
            records=recs,
            next_cursor={"last_sync_at": "2026-04-10T14:00:00Z"},
            counts={"workouts": 1, "cycles": 1},
        )


@pytest.fixture()
def mock_plugin():
    p = _MockWearablePlugin()
    register_plugin(p, replace=True)
    yield p
    unregister_plugin("mock_whoop")


def test_enable_configure_disable_health_and_secret_guards(omni_db_url, mock_plugin):
    mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok-abc"})

    listed = mgr.list_plugins()
    by_id = {item["plugin_id"]: item for item in listed}
    assert "whoop" in by_id and "apple_health" in by_id and "mock_whoop" in by_id
    assert by_id["mock_whoop"]["auth"]["configured"] is True
    # Secrets never returned in list output
    assert "tok-abc" not in json.dumps(listed)

    enabled = mgr.enable("mock_whoop", streams=["workouts", "cycles"], poll_schedule="every 15m")
    assert enabled["enabled"] is True
    assert enabled["consumers"] == ["atma"]
    assert enabled["poll_schedule"] == "every 15m"

    # Reject secrets in options and raw DSN in storage
    with pytest.raises(PluginCoreError, match="secrets must not be stored"):
        mgr.configure("mock_whoop", options={"access_token": "leak"})
    with pytest.raises(PluginCoreError, match="raw DSNs"):
        mgr.configure("mock_whoop", storage={"kind": "postgres", "dsn": "postgresql://u:p@h/db"})
    with pytest.raises(PluginCoreError, match="invalid poll_schedule"):
        mgr.configure("mock_whoop", poll_schedule="whenever")
    with pytest.raises(PluginCoreError, match="unknown stream"):
        mgr.configure("mock_whoop", streams=["bogus"])

    h = mgr.health("mock_whoop")
    assert h.ok and h.status == "ok" and h.account_hint == "user:7"

    disabled = mgr.disable("mock_whoop")
    assert disabled["enabled"] is False


def test_sync_composite_sink_dedupe_and_atma_cli_handoff(omni_db_url, mock_plugin, tmp_path):
    dump_file = tmp_path / "plugins" / "mock_whoop.jsonl"
    invoked = []

    def fake_runner(argv, input_text, cwd, timeout_s):
        invoked.append((list(argv), input_text))
        return CommandResult(returncode=0, stdout='{"ok": true}\n', stderr="")

    mgr = PluginManager(
        omni_db_url,
        env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok-abc"},
        command_runner=fake_runner,
        atma_bin=Path("/fake/atma/bin/atma"),
    )
    mgr.enable(
        "mock_whoop",
        storage={
            "kind": "composite",
            "targets": [
                {"kind": "omni_db"},
                {"kind": "jsonl", "path": str(dump_file), "dedupe": True},
            ],
        },
        consumers=["atma"],
    )

    # First sync: inserts 2 records into Postgres and 2 into JSONL + pipes JSONL to atma ingest + dokim run
    res1 = mgr.sync("mock_whoop", record_core_run=True)
    assert res1["ok"] is True
    assert res1["records_fetched"] == 2
    assert res1["core_run_id"] is not None
    assert res1["sink"]["children"][0]["inserted"] == 2
    assert res1["sink"]["children"][1]["inserted"] == 2
    assert len(JsonlDumpSink(dump_file).read_records()) == 2

    # Verify CLI boundary: NEVER touches ATMA_DATABASE_URL; pipes canonical JSONL to atma plugin ingest + dokim run
    assert len(invoked) == 2
    assert invoked[0][0] == ["/fake/atma/bin/atma", "plugin", "ingest", "--provider", "mock_whoop", "--managed-by", "omni"]
    piped_records = records_from_jsonl(invoked[0][1])
    assert len(piped_records) == 2 and {r.record_type for r in piped_records} == {"workout", "daily_hr"}
    assert invoked[1][0] == ["/fake/atma/bin/atma", "dokim", "run", "--provider", "mock_whoop"]

    # Second sync unchanged: skipped in both Postgres and JSONL
    invoked.clear()
    res2 = mgr.sync("mock_whoop", run_dokim=False)
    assert res2["ok"] is True
    assert res2["sink"]["children"][0]["skipped"] == 2
    assert res2["sink"]["children"][1]["skipped"] == 2
    assert len(invoked) == 1  # run_dokim=False skipped dokim run

    # Third sync with updated strain: updates both sinks
    mock_plugin.strain = 16.5
    res3 = mgr.sync("mock_whoop")
    assert res3["ok"] is True
    assert res3["sink"]["children"][0]["updated"] == 2
    assert res3["sink"]["children"][1]["updated"] == 2

    # Check plugins.sync_runs and core.runs recorded
    runs = mgr.list_sync_runs("mock_whoop")
    assert len(runs) >= 3 and runs[0]["status"] == "ok"

    conn = psycopg2.connect(omni_db_url)
    with conn.cursor() as cur:
        cur.execute("select count(*) from plugins.records where plugin_id = 'mock_whoop'")
        assert cur.fetchone()[0] == 2
        cur.execute("select count(*) from core.runs where job = 'plugin:mock_whoop' and status = 'ok'")
        assert cur.fetchone()[0] >= 1
    conn.close()


def test_sync_consumer_failure_marks_run_failed(omni_db_url, mock_plugin):
    def failing_runner(argv, input_text, cwd, timeout_s):
        return CommandResult(returncode=1, stdout="", stderr="ingest error")

    mgr = PluginManager(
        omni_db_url,
        env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok-abc"},
        command_runner=failing_runner,
        atma_bin=Path("/fake/atma/bin/atma"),
    )
    mgr.enable("mock_whoop", storage={"kind": "omni_db"}, consumers=["atma"])
    res = mgr.sync("mock_whoop")
    assert res["ok"] is False
    assert res["consumers"]["atma"]["ingest"]["returncode"] == 1
    assert mgr.list_sync_runs("mock_whoop", limit=1)[0]["status"] == "failed"


def test_migrate_from_atma_dry_run_and_idempotent_handoff(omni_db_url):
    exported = {
        "configs": [
            {
                "plugin_id": "whoop",
                "enabled": True,
                "streams": ["workouts", "cycles", "recovery"],
                "poll_schedule": "every 30m",
                "options": {"lookback_days": 14},
                "cursor": {"last_sync_at": "2026-04-05T00:00:00Z"},
                "last_health_ok": True,
                "last_health_status": "ok",
                "last_health_detail": "healthy",
                "last_health_at": "2026-04-05T00:00:00Z",
            }
        ],
        "records": [
            {
                "plugin_id": "whoop",
                "stream": "workouts",
                "external_id": "workout:mig-1",
                "record_type": "workout",
                "observed_at": "2026-04-04T12:00:00Z",
                "ended_at": "2026-04-04T12:40:00Z",
                "normalized": {"duration_min": 40.0, "strain": 12.0, "sport": "running"},
                "raw": {"id": "mig-1"},
            }
        ],
    }
    calls = []

    def runner(argv, input_text, cwd, timeout_s):
        calls.append(list(argv))
        if argv[1:3] == ["plugin", "export"]:
            return CommandResult(returncode=0, stdout=json.dumps(exported), stderr="")
        if argv[1:3] == ["plugin", "handoff"]:
            return CommandResult(returncode=0, stdout='{"managed_by": "omni"}\n', stderr="")
        raise AssertionError(f"unexpected cmd: {argv}")

    mgr = PluginManager(omni_db_url, command_runner=runner, atma_bin=Path("/fake/atma/bin/atma"))

    # Dry run does not mutate or call handoff
    dry = mgr.migrate_from_atma(dry_run=True)
    assert dry["ok"] and dry["dry_run"] and dry["providers"] == ["whoop"]
    assert dry["records_to_migrate"] == 1
    assert len(calls) == 1

    # Real run imports config + records and hands off to omni
    calls.clear()
    res1 = mgr.migrate_from_atma()
    assert res1["ok"] and res1["configs_migrated"] == 1
    assert res1["records_inserted"] == 1 and res1["records_skipped"] == 0
    assert calls[1] == ["/fake/atma/bin/atma", "plugin", "handoff", "--provider", "whoop", "--managed-by", "omni"]

    cfg = mgr.get_config("whoop")
    assert cfg.enabled is True
    assert cfg.consumers == ("atma",)
    assert cfg.options == {"lookback_days": 14}
    assert cfg.cursor == {"last_sync_at": "2026-04-05T00:00:00Z"}

    # Re-run is idempotent: record is skipped
    res2 = mgr.migrate_from_atma()
    assert res2["ok"] and res2["records_inserted"] == 0 and res2["records_skipped"] == 1


def test_registry_optional_plugins_section(tmp_path):
    # Without plugins: defaults to {}
    p_empty = tmp_path / "r1.yaml"
    p_empty.write_text(
        textwrap.dedent("""\
            version: 1
            harnesses:
              script: {kind: script}
            domains:
              atma: {workdir: /tmp}
            jobs: {}
        """)
    )
    reg1 = registry_mod.load(p_empty)
    assert reg1.plugins == {}

    # With valid plugins:
    p_valid = tmp_path / "r2.yaml"
    p_valid.write_text(
        textwrap.dedent("""\
            version: 1
            harnesses:
              script: {kind: script}
            domains:
              atma: {workdir: /tmp}
            jobs: {}
            plugins:
              whoop:
                enabled: true
                streams: [workouts, cycles, recovery]
                schedule: "every 30m"
                storage: {kind: omni_db}
                consumers: [atma]
                options: {lookback_days: 7}
        """)
    )
    reg2 = registry_mod.load(p_valid)
    assert "whoop" in reg2.plugins
    assert reg2.plugins["whoop"].streams == ("workouts", "cycles", "recovery")
    assert reg2.plugins["whoop"].consumers == ("atma",)

    # Rejects secrets in registry plugins options
    p_secret = tmp_path / "r3.yaml"
    p_secret.write_text(
        textwrap.dedent("""\
            version: 1
            harnesses:
              script: {kind: script}
            domains:
              atma: {workdir: /tmp}
            jobs: {}
            plugins:
              whoop:
                options: {access_token: "nope"}
        """)
    )
    with pytest.raises(registry_mod.RegistryError, match="secrets must not be stored"):
        registry_mod.load(p_secret)


def test_cli_plugin_subcommands(omni_db_url, mock_plugin, monkeypatch):
    monkeypatch.setenv("OMNI_DATABASE_URL", omni_db_url)
    monkeypatch.setenv("OMNI_PLUGIN_MOCK_WHOOP_TOKEN", "cli-token")
    # Disable any plugin left enabled by earlier tests in this module DB so `--all` only syncs mock_whoop.
    PluginManager(omni_db_url).disable("whoop")

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["plugin", "enable", "mock_whoop", "--streams", "workouts", "--consumers", "", "--json"])
    assert rc == 0
    enabled = json.loads(buf.getvalue())
    assert enabled["enabled"] is True and enabled["streams"] == ["workouts"] and enabled["consumers"] == []

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["plugin", "health", "mock_whoop", "--json"])
    assert rc == 0
    health = json.loads(buf.getvalue())
    assert health["mock_whoop"]["status"] == "ok"

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["plugin", "sync", "mock_whoop", "--dry-run", "--json"])
    assert rc == 0
    sync_out = json.loads(buf.getvalue())
    assert sync_out[0]["ok"] is True and sync_out[0]["dry_run"] is True

    # Invalid --since returns exit 2 with clean error instead of uncaught ValueError traceback
    rc_bad_since = cli.main(["plugin", "sync", "mock_whoop", "--since", "not-a-date"])
    assert rc_bad_since == 2

    # --all --ledger-run forwards record_core_run and writes a core.runs row
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["plugin", "sync", "--all", "--ledger-run", "--json"])
    assert rc == 0
    all_out = json.loads(buf.getvalue())
    matching = [item for item in all_out if item["plugin_id"] == "mock_whoop"]
    assert matching and matching[0]["ok"] is True and matching[0]["core_run_id"] is not None

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["plugin", "disable", "mock_whoop", "--json"])
    assert rc == 0
    assert json.loads(buf.getvalue())["enabled"] is False


def test_sync_raising_provider_finalizes_sync_runs_and_core_runs(omni_db_url):
    class _RaisingPlugin(_MockWearablePlugin):
        def pull(self, config, env, *, since=None, cursor=None):
            raise RuntimeError("boom during pull")

    p = _RaisingPlugin(plugin_id="mock_crash")
    register_plugin(p, replace=True)
    try:
        mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"})
        mgr.enable("mock_crash", consumers=[])
        res = mgr.sync("mock_crash", record_core_run=True)
        assert res["ok"] is False
        assert "RuntimeError: boom during pull" in res["errors"][0]

        latest_sync = mgr.list_sync_runs("mock_crash", limit=1)[0]
        assert latest_sync["status"] == "failed"
        assert latest_sync["ended_at"] is not None
        assert "boom during pull" in (latest_sync["error"] or "")

        conn = psycopg2.connect(omni_db_url)
        with conn.cursor() as cur:
            cur.execute(
                "select status, ended_at, reason from core.runs "
                "where job = 'plugin:mock_crash' order by id desc limit 1"
            )
            status, ended_at, reason = cur.fetchone()
            assert status == "failed"
            assert ended_at is not None
            assert "boom during pull" in (reason or "")
        conn.close()
    finally:
        unregister_plugin("mock_crash")

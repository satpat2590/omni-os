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
import threading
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
        self.retry_after_s: Optional[int] = None
        self.pull_calls = 0
        self.health_calls = 0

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
        self.health_calls += 1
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
        self.pull_calls += 1
        if self.fail_pull:
            return SyncResult(plugin_id=self._id, ok=False, errors=["upstream 503"], retry_after_s=self.retry_after_s)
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


class _OverlappingWearablePlugin:
    """Offline provider whose first (slow) poll blocks on a barrier and returns stale data."""

    def __init__(self, plugin_id: str = "mock_overlap") -> None:
        self._id = plugin_id
        self._lock = threading.Lock()
        self._pull_index = 0
        self.old_pull_blocked = threading.Event()
        self.release_old = threading.Event()

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Mock Overlap",
            description="Test provider",
            auth=AuthSpec(kind="none"),
            streams=(StreamSpec("workouts", "workout"),),
            default_schedule="every 30m",
            atma_compat=AtmaCompatSpec(compatible=False),
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        return HealthResult(ok=True, status="ok")

    def _records(self, strain: float):
        return [
            PluginRecord(
                plugin_id=self._id,
                stream="workouts",
                external_id="workout:overlap-1",
                record_type="workout",
                observed_at=datetime(2026, 4, 10, 14, 0, tzinfo=timezone.utc),
                ended_at=datetime(2026, 4, 10, 14, 45, tzinfo=timezone.utc),
                normalized={"strain": strain, "sport": "weightlifting"},
                raw={"id": "overlap-1"},
            )
        ]

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        with self._lock:
            self._pull_index += 1
            idx = self._pull_index
        if idx == 1:
            # Slow, older poll: capture stale data, then wait until the newer poll commits.
            recs = self._records(14.0)
            self.old_pull_blocked.set()
            if not self.release_old.wait(timeout=20):
                raise RuntimeError("old poll was never released")
            return SyncResult(
                plugin_id=self._id,
                ok=True,
                records=recs,
                next_cursor={"last_sync_at": "2026-04-10T14:00:00Z"},
                counts={"workouts": 1},
            )
        # Fast, newer poll: a legitimate provider correction (strain 14.0 -> 16.5).
        return SyncResult(
            plugin_id=self._id,
            ok=True,
            records=self._records(16.5),
            next_cursor={"last_sync_at": "2026-04-11T00:00:00Z"},
            counts={"workouts": 1},
        )


def test_overlapping_syncs_do_not_regress_records_or_cursor(omni_db_url):
    p = _OverlappingWearablePlugin()
    register_plugin(p, replace=True)
    try:
        mgr = PluginManager(omni_db_url)
        mgr.enable("mock_overlap", consumers=[])

        results: dict = {}

        def old_poll():
            results["old"] = mgr.sync("mock_overlap")

        t = threading.Thread(target=old_poll, daemon=True)
        t.start()
        assert p.old_pull_blocked.wait(timeout=10), "old poll never reached its pull barrier"

        # Newer poll commits fully while the older poll is still blocked.
        new_res = mgr.sync("mock_overlap")
        assert new_res["ok"] is True

        p.release_old.set()
        t.join(timeout=20)
        assert not t.is_alive(), "old poll did not finish after release"
        old_res = results["old"]
        assert old_res["ok"] is True

        conn = psycopg2.connect(omni_db_url)
        try:
            with conn.cursor() as cur:
                # The newer provider correction (16.5) survives; the stale 14.0 is rejected.
                cur.execute(
                    "select normalized->>'strain', sync_version from plugins.records "
                    "where plugin_id = 'mock_overlap'"
                )
                strain, record_version = cur.fetchone()
                assert strain == "16.5"
                cur.execute(
                    "select cursor->>'last_sync_at', cursor_version from plugins.configs "
                    "where plugin_id = 'mock_overlap'"
                )
                cursor_ts, cursor_version = cur.fetchone()
                assert cursor_ts == "2026-04-11T00:00:00Z"
                assert record_version == cursor_version
        finally:
            conn.close()

        # The stale poll's run has an accurate outcome: nothing written, one record skipped.
        assert old_res["sink"]["inserted"] == 0
        assert old_res["sink"]["updated"] == 0
        assert old_res["sink"]["skipped"] == 1
        old_run = next(
            r for r in mgr.list_sync_runs("mock_overlap", limit=5) if r["id"] == old_res["sync_run_id"]
        )
        assert old_run["status"] == "ok"
        assert old_run["records_updated"] == 0
        assert old_run["records_skipped"] == 1
    finally:
        unregister_plugin("mock_overlap")


def test_newer_provider_correction_is_applied(omni_db_url):
    p = _MockWearablePlugin(plugin_id="mock_correct")
    register_plugin(p, replace=True)
    try:
        mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"})
        mgr.enable("mock_correct", storage={"kind": "omni_db"}, consumers=[])

        first = mgr.sync("mock_correct")
        assert first["ok"] is True and first["sink"]["inserted"] == 2

        p.strain = 16.5
        second = mgr.sync("mock_correct")
        assert second["ok"] is True and second["sink"]["updated"] == 2

        conn = psycopg2.connect(omni_db_url)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "select normalized->>'strain' from plugins.records "
                    "where plugin_id = 'mock_correct' and stream = 'workouts'"
                )
                assert cur.fetchone()[0] == "16.5"
        finally:
            conn.close()
    finally:
        unregister_plugin("mock_correct")


def test_failed_handoff_is_retryable_and_preserves_cursor(omni_db_url):
    p = _MockWearablePlugin(plugin_id="mock_retry")
    register_plugin(p, replace=True)
    try:
        state = {"failures_left": 1}

        def flaky_runner(argv, input_text, cwd, timeout_s):
            if state["failures_left"] > 0:
                state["failures_left"] -= 1
                return CommandResult(returncode=1, stdout="", stderr="ingest down")
            return CommandResult(returncode=0, stdout='{"ok": true}\n', stderr="")

        mgr = PluginManager(
            omni_db_url,
            env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"},
            command_runner=flaky_runner,
            atma_bin=Path("/fake/atma/bin/atma"),
        )
        mgr.enable("mock_retry", storage={"kind": "omni_db"}, consumers=["atma"])
        cursor_before = mgr.get_config("mock_retry").cursor

        res1 = mgr.sync("mock_retry", run_dokim=False)
        assert res1["ok"] is False
        assert res1["consumers"]["atma"]["ingest"]["returncode"] == 1
        # Cursor must not advance after a failed handoff, so a retry re-fetches and re-handsoff.
        assert mgr.get_config("mock_retry").cursor == cursor_before
        assert mgr.list_sync_runs("mock_retry", limit=1)[0]["status"] == "failed"

        res2 = mgr.sync("mock_retry", run_dokim=False)
        assert res2["ok"] is True
        assert mgr.get_config("mock_retry").cursor == {"last_sync_at": "2026-04-10T14:00:00Z"}
        assert mgr.list_sync_runs("mock_retry", limit=1)[0]["status"] == "ok"
    finally:
        unregister_plugin("mock_retry")


def test_registry_domain_consumer_receives_jsonl_and_gates_the_cursor(omni_db_url, tmp_path, monkeypatch):
    """A domain that declares `consume` gets each batch the way Atma does, with no core coupling."""
    monkeypatch.setenv("MUSIC_DATABASE_URL", "postgresql:///music")
    monkeypatch.setenv("OMNI_PLUGIN_SOMETHING_REFRESH_TOKEN", "machine-secret")
    p = _MockWearablePlugin(plugin_id="mock_domain")
    register_plugin(p, replace=True)
    try:
        state = {"fail": True}
        invoked = []

        def runner(argv, input_text, cwd, timeout_s, env=None):
            invoked.append((list(argv), input_text, cwd, env))
            if state["fail"]:
                return CommandResult(returncode=3, stdout="", stderr="domain db down")
            return CommandResult(returncode=0, stdout='{"ok": true}\n', stderr="")

        domains = {"music": registry_mod.Domain(name="music", workdir=tmp_path, consume=("bin/music", "ingest"),
                                                consume_env=("MUSIC_DATABASE_URL",))}
        mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"},
                            command_runner=runner, atma_bin=Path("/fake/atma/bin/atma"), domains=domains)

        with pytest.raises(PluginCoreError, match="unknown consumer 'nope'"):
            mgr.enable("mock_domain", storage={"kind": "omni_db"}, consumers=["nope"])
        enabled = mgr.enable("mock_domain", storage={"kind": "omni_db"}, consumers=["music", "music"])
        assert enabled["consumers"] == ["music"]
        cursor_before = mgr.get_config("mock_domain").cursor

        res1 = mgr.sync("mock_domain")
        assert res1["ok"] is False and "music consumer handoff failed" in res1["error"]
        assert mgr.get_config("mock_domain").cursor == cursor_before
        argv, piped, cwd, env = invoked[0]
        assert argv == [str(tmp_path.resolve() / "bin/music"), "ingest", "--provider", "mock_domain"]
        assert cwd == tmp_path.resolve()
        # The consumer sees only base variables and the ones it declared, never core's secrets.
        assert env["MUSIC_DATABASE_URL"] == "postgresql:///music"
        assert "OMNI_PLUGIN_SOMETHING_REFRESH_TOKEN" not in env
        assert set(env) <= set(plugins_mod.CONSUMER_BASE_ENV) | {"MUSIC_DATABASE_URL"}
        assert {r.external_id for r in records_from_jsonl(piped)} == {"workout:900", "cycle:900"}
        # Atma is not listed, so it gets the plugin's status and never a record.
        to_atma = [a for a in invoked if "/fake/atma" in a[0][0]]
        assert len(to_atma) == 1
        assert to_atma[0][0][1:3] == ["plugin", "health-report"] and to_atma[0][1] is None
        assert to_atma[0][0][to_atma[0][0].index("--sync-status") + 1] == "failed"

        state["fail"] = False
        res2 = mgr.sync("mock_domain")
        assert res2["ok"] is True
        assert res2["consumers"]["music"]["ingest"]["returncode"] == 0
        assert mgr.get_config("mock_domain").cursor == {"last_sync_at": "2026-04-10T14:00:00Z"}
        assert mgr.list_sync_runs("mock_domain", limit=1)[0]["consumer_results"]["music"]["ingest"]["returncode"] == 0
        report = invoked[-1][0]
        assert report[1:3] == ["plugin", "health-report"] and invoked[-1][1] is None
        assert report[report.index("--status") + 1] == "ok" and report[report.index("--sync-status") + 1] == "ok"
        assert "--streams" in report and "--poll-schedule" in report

        # A tick on which nothing was due does not start another process for the app's status.
        cursor = mgr.get_config("mock_domain").cursor
        monkeypatch.setattr(p, "pull", lambda config, env, *, since=None, cursor=None: SyncResult(
            "mock_domain", True, records=[], next_cursor=dict(config.cursor), counts={"workouts": 0}))
        before = len(invoked)
        assert mgr.sync("mock_domain")["ok"] is True
        assert all("/fake/atma" not in a[0][0] for a in invoked[before:])
        assert mgr.get_config("mock_domain").cursor == cursor
    finally:
        unregister_plugin("mock_domain")


def test_a_consumer_that_left_the_registry_fails_the_sync_loudly(omni_db_url, tmp_path):
    p = _MockWearablePlugin(plugin_id="mock_gone")
    register_plugin(p, replace=True)
    try:
        domains = {"music": registry_mod.Domain(name="music", workdir=tmp_path, consume=("ingest-music",))}
        calls = []
        mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"}, domains=domains,
                            command_runner=lambda *a, **k: calls.append(a) or CommandResult(0, "", ""))
        mgr.enable("mock_gone", storage={"kind": "omni_db"}, consumers=["music"])
        assert mgr.sync("mock_gone")["ok"] is True
        assert calls[0][0][0] == "ingest-music"   # a bare command name stays on PATH

        later = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"}, domains={},
                              command_runner=lambda *a, **k: CommandResult(0, "", ""))
        res = later.sync("mock_gone")
        assert res["ok"] is False
        assert "no registry domain 'music'" in res["consumers"]["music"]["error"]
    finally:
        unregister_plugin("mock_gone")


def test_a_superseded_sync_does_not_hand_off_to_domains(omni_db_url, tmp_path):
    """An older poll that finishes after a newer one must not re-send stale records downstream."""

    class _Superseded(_MockWearablePlugin):
        def pull(self, config, env, *, since=None, cursor=None):
            # A newer sync committed while this one was pulling.
            conn = psycopg2.connect(omni_db_url)
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("update plugins.configs set cursor_version = 1000000000 where plugin_id = %s", (self._id,))
            conn.close()
            return super().pull(config, env, since=since, cursor=cursor)

    p = _Superseded(plugin_id="mock_superseded")
    register_plugin(p, replace=True)
    try:
        calls = []
        domains = {"music": registry_mod.Domain(name="music", workdir=tmp_path, consume=("ingest-music",))}
        mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok"}, domains=domains,
                            command_runner=lambda *a, **k: calls.append(a) or CommandResult(0, "", ""))
        mgr.enable("mock_superseded", storage={"kind": "omni_db"}, consumers=["music"])
        cursor_before = mgr.get_config("mock_superseded").cursor
        res = mgr.sync("mock_superseded")
        assert res["ok"] is True and res["consumers"] == {}
        assert calls == []
        assert mgr.get_config("mock_superseded").cursor == cursor_before
    finally:
        unregister_plugin("mock_superseded")


@pytest.mark.parametrize(
    "bad_dsn",
    [
        # Assembled at runtime so the source holds no literal credentialed URL (scripts/hygiene.py).
        "postgresql://omni:" + "FAKE%zzsecretword" + "@localhost/omni",
        "host=localhost password=FAKE secretword dbname=omni",
        "postgresql://omni:" + "FAKE/secretword" + "@localhost/omni",
    ],
)
def test_plugin_manager_malformed_dsn_never_echoes_password(bad_dsn):
    mgr = PluginManager(bad_dsn)
    with pytest.raises(PluginCoreError) as err:
        mgr.list_plugins()
    msg = str(err.value)
    assert "secretword" not in msg
    assert "FAKE" not in msg
    assert "OMNI_DATABASE_URL" in msg
    assert "malformed" in msg
    assert err.value.__cause__ is None


def test_plugin_manager_unreachable_host_never_echoes_password():
    secret = "p1ug1n_s3cr3t_42"
    unreachable_dsn = "postgresql://omni:" + secret + "@127.0.0.1:1/omni"
    mgr = PluginManager(env={"OMNI_DATABASE_URL": unreachable_dsn})
    with pytest.raises(PluginCoreError) as err:
        mgr.list_plugins()
    msg = str(err.value)
    assert secret not in msg
    assert "malformed" not in msg
    assert err.value.__cause__ is None


def _cooldown_manager(omni_db_url):
    mgr = PluginManager(omni_db_url, env={"OMNI_PLUGIN_MOCK_WHOOP_TOKEN": "tok-abc"})
    mgr.enable("mock_whoop", storage={"kind": "omni_db"}, consumers=[], poll_schedule="every 30m")
    return mgr


def test_rate_limited_pull_pauses_polling_without_spending_requests(omni_db_url, mock_plugin):
    mgr = _cooldown_manager(omni_db_url)
    mock_plugin.fail_pull, mock_plugin.retry_after_s = True, 3600

    first = mgr.sync("mock_whoop")
    assert first["ok"] is False
    assert mock_plugin.health_calls == 0, "a rate-limited failure must not spend a health probe"
    hold = mgr.cooldown("mock_whoop")
    assert hold and "upstream 503" in hold["reason"]
    assert mgr.get_config("mock_whoop").enabled is True

    runs, pulls = len(mgr.list_sync_runs("mock_whoop", limit=100)), mock_plugin.pull_calls
    for _ in range(3):
        again = mgr.sync("mock_whoop")
        assert again["ok"] is True and again["paused"] is True and again["blocked_until"] == hold["blocked_until"]
    assert mock_plugin.pull_calls == pulls
    assert len(mgr.list_sync_runs("mock_whoop", limit=100)) == runs, "paused polls record no runs"

    health = mgr.health("mock_whoop")
    assert health.status == "rate_limited" and "paused until" in health.detail
    assert mock_plugin.health_calls == 0
    listed = {i["plugin_id"]: i for i in mgr.list_plugins()}["mock_whoop"]
    assert listed["paused"] is True and listed["blocked_until"] == hold["blocked_until"]
    assert listed["last_health_status"] == "rate_limited"

    # The wait passing, or an operator forcing it, resumes polling; a good sync clears the cooldown.
    mock_plugin.fail_pull = False
    forced = mgr.sync("mock_whoop", ignore_cooldown=True)
    assert forced["ok"] is True and "paused" not in forced
    assert mgr.cooldown("mock_whoop") is None
    mgr.disable("mock_whoop")


def test_an_expired_cooldown_lets_the_next_poll_through(omni_db_url, mock_plugin):
    mgr = _cooldown_manager(omni_db_url)
    mock_plugin.fail_pull, mock_plugin.retry_after_s = True, 3600
    mgr.sync("mock_whoop")
    mgr._query("update plugins.configs set blocked_until = now() - interval '1 second' where plugin_id = 'mock_whoop'")
    assert mgr.cooldown("mock_whoop") is None
    mock_plugin.fail_pull = False
    assert mgr.sync("mock_whoop")["ok"] is True
    row = mgr._query("select blocked_until, blocked_reason from plugins.configs where plugin_id = 'mock_whoop'", fetch=True)[0]
    assert row == (None, None)
    mgr.disable("mock_whoop")


def test_failures_without_retry_after_never_set_a_cooldown_and_still_probe_health(omni_db_url, mock_plugin):
    mgr = _cooldown_manager(omni_db_url)
    mock_plugin.fail_pull, mock_plugin.retry_after_s = True, None
    assert mgr.sync("mock_whoop")["ok"] is False
    assert mgr.cooldown("mock_whoop") is None and mock_plugin.health_calls == 1
    mgr.disable("mock_whoop")


def test_a_runaway_retry_after_is_capped(omni_db_url, mock_plugin):
    mgr = _cooldown_manager(omni_db_url)
    mock_plugin.fail_pull, mock_plugin.retry_after_s = True, 10**9
    mgr.sync("mock_whoop")
    secs = mgr._query(
        "select extract(epoch from blocked_until - now()) from plugins.configs where plugin_id = 'mock_whoop'",
        fetch=True)[0][0]
    assert 0 < float(secs) <= plugins_mod.MAX_COOLDOWN_S
    mgr._query("update plugins.configs set blocked_until = null where plugin_id = 'mock_whoop'")
    mgr.disable("mock_whoop")


def test_an_enabled_plugin_with_no_recent_good_sync_is_flagged_stale(omni_db_url, mock_plugin, monkeypatch):
    mgr = _cooldown_manager(omni_db_url)
    assert mgr.sync("mock_whoop")["ok"] is True
    fresh = mgr.staleness()["mock_whoop"]
    assert fresh["stale"] is False and fresh["last_ok_at"] and fresh["stale_after_s"] == 3 * 30 * 60

    # Five hours since the last good sync against a 30 minute schedule.
    mgr._query("update plugins.sync_runs set ended_at = now() - interval '5 hours' where plugin_id = 'mock_whoop'")
    assert mgr.staleness()["mock_whoop"]["stale"] is True
    listed = {i["plugin_id"]: i for i in mgr.list_plugins()}["mock_whoop"]
    assert listed["stale"] is True and listed["paused"] is False

    monkeypatch.setenv("OMNI_DATABASE_URL", omni_db_url)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert cli.main(["plugin", "list", "--check"]) == 1
    assert "STALE" in buf.getvalue()

    # A per-plugin threshold overrides the default, and a disabled plugin is never stale.
    mgr.configure("mock_whoop", options={"stale_after_s": 24 * 3600})
    assert mgr.staleness()["mock_whoop"]["stale"] is False
    mgr.configure("mock_whoop", options={"stale_after_s": 60})
    assert mgr.staleness()["mock_whoop"]["stale"] is True
    mgr.disable("mock_whoop")
    assert mgr.staleness()["mock_whoop"]["stale"] is False

    mgr.enable("mock_whoop", storage={"kind": "omni_db"}, consumers=[])
    assert mgr.sync("mock_whoop")["ok"] is True
    assert mgr.staleness()["mock_whoop"]["stale"] is False
    mgr.disable("mock_whoop")


def test_cli_reports_a_paused_plugin_and_list_check_fails(omni_db_url, mock_plugin, monkeypatch):
    monkeypatch.setenv("OMNI_DATABASE_URL", omni_db_url)
    monkeypatch.setenv("OMNI_PLUGIN_MOCK_WHOOP_TOKEN", "cli-token")
    mgr = _cooldown_manager(omni_db_url)
    mock_plugin.fail_pull, mock_plugin.retry_after_s = True, 600
    assert cli.main(["plugin", "sync", "mock_whoop"]) == 1

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["plugin", "sync", "mock_whoop"])
    assert rc == 0 and "paused" in buf.getvalue() and "upstream 503" in buf.getvalue()

    buf = io.StringIO()
    with redirect_stdout(buf):
        assert cli.main(["plugin", "list", "--check"]) == 1
    assert "PAUSED until" in buf.getvalue()
    mgr._query("update plugins.configs set blocked_until = null, blocked_reason = null where plugin_id = 'mock_whoop'")
    mgr.disable("mock_whoop")


class _GatePlugin:
    """Offline plugin whose pull fails when it has no token, or when ``fail_pull`` is set."""

    def __init__(self, plugin_id: str = "mock_bare") -> None:
        self._id = plugin_id
        self.fail_pull = False

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Gate",
            description="Offline sync-gate plugin",
            auth=AuthSpec(kind="oauth2", env_vars=("OMNI_PLUGIN_MOCK_BARE_TOKEN",)),
            streams=(StreamSpec("files", "document_activity"),),
            default_schedule="every 30m",
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        if not str(env.get("OMNI_PLUGIN_MOCK_BARE_TOKEN", "")).strip():
            return HealthResult(ok=False, status="auth_missing", detail="missing token")
        if self.fail_pull:
            return HealthResult(ok=False, status="error", detail="upstream 503")
        return HealthResult(ok=True, status="ok", detail="ok")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        if not str(env.get("OMNI_PLUGIN_MOCK_BARE_TOKEN", "")).strip():
            return SyncResult(plugin_id=self._id, ok=False, errors=["missing token"])
        if self.fail_pull:
            return SyncResult(plugin_id=self._id, ok=False, errors=["upstream 503"])
        return SyncResult(plugin_id=self._id, ok=True, records=[], next_cursor={}, counts={})


def test_unconfigured_plugin_sync_exits_0_and_a_real_error_exits_nonzero(omni_db_url, monkeypatch):
    plugin = _GatePlugin()
    register_plugin(plugin, replace=True)
    monkeypatch.setenv("OMNI_DATABASE_URL", omni_db_url)
    monkeypatch.delenv("OMNI_PLUGIN_MOCK_BARE_TOKEN", raising=False)
    try:
        mgr = PluginManager(omni_db_url, env={}, command_runner=lambda *a, **k: CommandResult(0, "", ""))
        mgr.enable("mock_bare", storage={"kind": "omni_db"}, consumers=[])

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["plugin", "sync", "mock_bare", "--no-dokim"])
        assert rc == 0
        assert "skipped: not configured" in buf.getvalue()
        assert "failed" not in buf.getvalue()
        listed = {item["plugin_id"]: item for item in mgr.list_plugins()}["mock_bare"]
        assert listed["last_sync_status"] == "not_configured"
        assert listed["last_health_status"] == "not_configured"
        assert mgr.list_sync_runs("mock_bare") == []

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["plugin", "sync", "mock_bare", "--no-dokim"])
        assert rc == 0
        assert buf.getvalue() == ""

        monkeypatch.setenv("OMNI_PLUGIN_MOCK_BARE_TOKEN", "tok")
        plugin.fail_pull = True
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["plugin", "sync", "mock_bare", "--no-dokim"])
        assert rc == 1
        assert "failed" in buf.getvalue()
        assert mgr.list_sync_runs("mock_bare", limit=1)[0]["status"] == "failed"
        listed = {item["plugin_id"]: item for item in mgr.list_plugins()}["mock_bare"]
        assert listed["last_sync_status"] == "failed"
    finally:
        try:
            PluginManager(omni_db_url, env={}).disable("mock_bare")
        except PluginCoreError:
            pass
        unregister_plugin("mock_bare")


def test_hook_error_raises_and_closes_core_sync(omni_db_url, mock_plugin):
    from omnikit.plugins import register_pull_hook, unregister_hook

    def broken(*args):
        raise ValueError("invalid extension record")

    mgr = PluginManager(omni_db_url, env={})
    mgr.enable("mock_whoop", consumers=[])
    register_pull_hook("mock_whoop", "broken", broken)
    try:
        with pytest.raises(PluginCoreError, match="extension hook failed: invalid extension record"):
            mgr.sync("mock_whoop", ignore_cooldown=True, record_core_run=True)
        run = mgr.list_sync_runs("mock_whoop", limit=1)[0]
        assert run["status"] == "failed" and run["ended_at"] is not None

        conn = psycopg2.connect(omni_db_url)
        with conn.cursor() as cur:
            cur.execute(
                "select status, ended_at, reason from core.runs "
                "where job = 'plugin:mock_whoop' order by id desc limit 1"
            )
            status, ended_at, reason = cur.fetchone()
            assert status == "failed"
            assert ended_at is not None
            assert "invalid extension record" in (reason or "")
        conn.close()
    finally:
        unregister_hook("mock_whoop", "broken")
        mgr.disable("mock_whoop")

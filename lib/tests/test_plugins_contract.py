"""Unit tests for the shared omnikit plugin SDK contract, registry, and storage sinks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

import pytest

from omnikit.plugins import (
    NOT_CONFIGURED_STATUS,
    AtmaCompatSpec,
    AuthSpec,
    CompositeSink,
    HealthResult,
    JsonlDumpSink,
    Plugin,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    PostgresSink,
    StreamSpec,
    SyncResult,
    ensure_utc,
    format_utc,
    is_unconfigured_health,
    log_unconfigured_skip,
    get_plugin,
    list_manifests,
    list_plugins,
    records_from_jsonl,
    records_to_jsonl,
    register_plugin,
    unregister_plugin,
)


def _sample_record(external_id: str = "w-1", strain: float = 12.5) -> PluginRecord:
    return PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id=external_id,
        record_type="workout",
        observed_at=datetime(2026, 4, 1, 8, 0, tzinfo=timezone(timedelta(hours=-4))),
        ended_at="2026-04-01T12:45:00Z",
        normalized={"duration_min": 45.0, "strain": strain, "sport": "weightlifting"},
        raw={"id": external_id},
    )


def test_unconfigured_health_is_auth_missing_and_logs_once_at_info(caplog):
    import logging

    assert is_unconfigured_health("auth_missing")
    assert is_unconfigured_health(" auth_missing ")
    for status in ("auth_expired", "error", "ok", "rate_limited", "unreachable", "", None):
        assert not is_unconfigured_health(status)
    assert NOT_CONFIGURED_STATUS == "not_configured"

    with caplog.at_level(logging.INFO, logger="omni.plugin_sync"):
        log_unconfigured_skip("google_drive")
    infos = [rec for rec in caplog.records if rec.levelno == logging.INFO]
    assert len(infos) == 1
    assert infos[0].message.startswith("google_drive")
    assert infos[0].message.endswith("skipped: not configured")


def test_auth_spec_validation_and_missing_env():
    spec = AuthSpec(
        kind="oauth2",
        env_vars=("OMNI_PLUGIN_DEMO_TOKEN",),
        optional_env_vars=("OMNI_PLUGIN_DEMO_REFRESH",),
        refresh_supported=True,
        scopes=("read:profile",),
    )
    assert spec.missing_env_vars({}) == ["OMNI_PLUGIN_DEMO_TOKEN"]
    assert spec.missing_env_vars({"OMNI_PLUGIN_DEMO_TOKEN": "  "}) == ["OMNI_PLUGIN_DEMO_TOKEN"]
    assert spec.missing_env_vars({"OMNI_PLUGIN_DEMO_TOKEN": "present"}) == []
    assert AuthSpec.from_dict(spec.to_dict()) == spec

    with pytest.raises(ValueError, match="auth.kind"):
        AuthSpec(kind="basic")
    with pytest.raises(ValueError, match="invalid env var"):
        AuthSpec(kind="api_key", env_vars=("bad=name",))


def test_manifest_and_config_enforce_non_secret_options():
    manifest = PluginManifest(
        id="demo_src",
        version="1.0.0",
        display_name="Demo Source",
        description="Test plugin",
        auth=AuthSpec(kind="api_key", env_vars=("OMNI_PLUGIN_DEMO_SRC_KEY",)),
        streams=(
            StreamSpec(name="workouts", record_type="workout"),
            StreamSpec(name="daily", record_type="daily_hr", default_enabled=False),
        ),
        atma_compat=AtmaCompatSpec(
            compatible=True,
            dokim_sources=("demo_src",),
            signal_types=("workout",),
            suggested_subtrees=("physical/movement",),
        ),
    )
    assert manifest.default_streams() == ("workouts",)
    assert manifest.stream_names() == ("workouts", "daily")
    assert PluginManifest.from_dict(manifest.to_dict()) == manifest

    # Duplicate stream names rejected
    with pytest.raises(ValueError, match="duplicate stream"):
        PluginManifest(
            id="dup",
            version="1.0.0",
            display_name="Dup",
            description="",
            auth=AuthSpec(kind="none"),
            streams=(StreamSpec("a", "workout"), StreamSpec("a", "daily_hr")),
        )

    # Non-secret option naming an env var is allowed
    cfg = PluginConfig(
        plugin_id="demo_src",
        enabled=True,
        streams=["workouts"],
        options={"lookback_days": 14, "token_env": "OMNI_PLUGIN_DEMO_SRC_KEY"},
    )
    assert cfg.streams == ("workouts",)
    assert PluginConfig.from_dict(cfg.to_dict()).options["lookback_days"] == 14

    # Secret keys are rejected
    for forbidden in ("access_token", "client_secret", "api_key", "password", "refresh_token"):
        with pytest.raises(ValueError, match="secrets must not be stored"):
            PluginConfig(plugin_id="demo_src", options={forbidden: "val"})


def test_plugin_record_utc_hash_and_jsonl_roundtrip():
    r1 = _sample_record("w-1", strain=12.5)
    assert r1.observed_at.tzinfo == timezone.utc
    assert format_utc(r1.observed_at) == "2026-04-01T12:00:00Z"
    assert format_utc(r1.ended_at) == "2026-04-01T12:45:00Z"
    assert r1.content_hash.startswith("sha256:")

    # Key order in normalized does not affect deterministic hash
    r_same = PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="w-1",
        record_type="workout",
        observed_at="2026-04-01T12:00:00Z",
        ended_at="2026-04-01T12:45:00+00:00",
        normalized={"sport": "weightlifting", "strain": 12.5, "duration_min": 45.0},
        raw={"different_raw": True},
    )
    assert r_same.content_hash == r1.content_hash

    r_changed = _sample_record("w-1", strain=14.0)
    assert r_changed.content_hash != r1.content_hash

    jsonl = records_to_jsonl([r1, r_changed])
    parsed = records_from_jsonl(jsonl)
    assert len(parsed) == 2
    assert parsed[0] == r1
    assert parsed[1] == r_changed
    assert records_to_jsonl([]) == ""
    assert records_from_jsonl("\n  \n") == []

    with pytest.raises(ValueError, match="line 1"):
        records_from_jsonl('{"ok": 1}\n')
    with pytest.raises(ValueError, match="line 2"):
        records_from_jsonl(records_to_jsonl([r1]) + "not-json\n")


def test_health_result_validation():
    res = HealthResult(ok=True, status="ok", latency_ms=42, detail="healthy", account_hint="user:123")
    assert HealthResult.from_dict(res.to_dict()).account_hint == "user:123"
    assert ensure_utc(res.checked_at).tzinfo == timezone.utc

    with pytest.raises(ValueError, match="status='ok'"):
        HealthResult(ok=True, status="auth_expired")
    with pytest.raises(ValueError, match="health status"):
        HealthResult(ok=False, status="bogus")


def test_builtin_registry_and_custom_registration():
    ids = [m.id for m in list_manifests()]
    assert "whoop" in ids
    assert "apple_health" in ids
    assert "google_drive" in ids
    assert "spotify" in ids
    assert isinstance(get_plugin("whoop"), Plugin)
    assert isinstance(get_plugin("apple_health"), Plugin)
    assert isinstance(get_plugin("google_drive"), Plugin)
    assert isinstance(get_plugin("spotify"), Plugin)
    assert all(p.manifest().atma_compat.compatible for p in list_plugins(atma_compatible_only=True))

    class _DummyPlugin:
        def manifest(self) -> PluginManifest:
            return PluginManifest(
                id="dummy_test_provider",
                version="0.1.0",
                display_name="Dummy",
                description="Test only",
                auth=AuthSpec(kind="none"),
                streams=(StreamSpec("events", "event"),),
            )

        def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
            return HealthResult(ok=True, status="ok")

        def pull(
            self,
            config: PluginConfig,
            env: Mapping[str, str],
            *,
            since: Optional[datetime] = None,
            cursor: Optional[Mapping[str, Any]] = None,
        ) -> SyncResult:
            return SyncResult(plugin_id="dummy_test_provider", ok=True)

    dummy = _DummyPlugin()
    register_plugin(dummy)
    try:
        assert get_plugin("dummy_test_provider") is dummy
        with pytest.raises(ValueError, match="already registered"):
            register_plugin(dummy)
        register_plugin(dummy, replace=True)
    finally:
        assert unregister_plugin("dummy_test_provider") is True
        with pytest.raises(KeyError, match="unknown plugin"):
            get_plugin("dummy_test_provider")


def test_jsonl_dump_sink_dedupe_update_and_composite(tmp_path):
    p1 = tmp_path / "a" / "dump.jsonl"
    p2 = tmp_path / "b" / "append.jsonl"

    dedupe_sink = JsonlDumpSink(p1, dedupe=True, atomic=True)
    append_sink = JsonlDumpSink(p2, dedupe=False, atomic=False)
    comp = CompositeSink([dedupe_sink, append_sink])

    r1 = _sample_record("w-1", strain=10.0)
    r2 = _sample_record("w-2", strain=12.0)

    res1 = comp.write([r1, r2])
    assert res1.sink_kind == "composite"
    assert len(res1.children) == 2
    assert res1.children[0].inserted == 2 and res1.children[0].skipped == 0
    assert res1.children[1].inserted == 2

    # Second write: r1 unchanged (skipped in dedupe), r2 changed (updated in dedupe)
    r2_updated = _sample_record("w-2", strain=15.0)
    res2 = dedupe_sink.write([r1, r2_updated])
    assert res2.inserted == 0 and res2.updated == 1 and res2.skipped == 1
    stored = dedupe_sink.read_records()
    assert len(stored) == 2
    assert stored[1].normalized["strain"] == 15.0


def test_postgres_sink_identifier_guard_and_mock_upsert():
    with pytest.raises(ValueError, match="schema"):
        PostgresSink("postgresql://localhost/test", schema="bad;drop")
    with pytest.raises(ValueError, match="table"):
        PostgresSink("postgresql://localhost/test", table="records; --")

    class _FakeCursor:
        def __init__(self, responses):
            self.executed = []
            self._responses = list(responses)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params):
            self.executed.append((sql, params))

        def fetchone(self):
            return self._responses.pop(0)

    class _FakeConn:
        autocommit = False

        def __init__(self, cur):
            self._cur = cur
            self.committed = 0

        def cursor(self):
            return self._cur

        def commit(self):
            self.committed += 1

    cur = _FakeCursor([(True,), (False,), None])
    conn = _FakeConn(cur)
    sink = PostgresSink(conn, schema="plugins", table="records")
    res = sink.write([_sample_record("w-1"), _sample_record("w-2"), _sample_record("w-3")])
    assert res.inserted == 1 and res.updated == 1 and res.skipped == 1 and res.written == 2
    assert conn.committed == 1
    assert "INSERT INTO plugins.records" in cur.executed[0][0]

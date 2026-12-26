"""Offline unit tests for plugin Data Contracts and extension hooks (OMNI-146)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from omnikit.plugins import (
    SPOTIFY_DATA_CONTRACT,
    WHOOP_DATA_CONTRACT,
    DataContract,
    FieldSpec,
    HookRegistry,
    PluginConfig,
    PluginRecord,
    PullConfig,
    StreamContract,
    get_data_contract,
    list_data_contracts,
)


def _whoop_workout() -> PluginRecord:
    return PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="workout:1",
        record_type="workout",
        observed_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        normalized={"sport": "running", "duration_min": 42.0, "strain": 13.5},
    )


def _spotify_play() -> PluginRecord:
    return PluginRecord(
        plugin_id="spotify",
        stream="recently_played",
        external_id="play:trk1:2026-12-06T10:00:00Z",
        record_type="listening_event",
        observed_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        normalized={
            "track_id": "trk1",
            "track_name": "Track One",
            "artists": ["Artist A"],
            "album": "Album A",
            "duration_ms": 180000,
            "played_at": "2026-12-06T10:00:00Z",
        },
    )


def test_builtin_contracts_registered() -> None:
    contracts = {c.plugin_id: c for c in list_data_contracts()}
    assert "whoop" in contracts
    assert "spotify" in contracts
    assert get_data_contract("whoop") is WHOOP_DATA_CONTRACT
    assert get_data_contract("spotify") is SPOTIFY_DATA_CONTRACT
    assert set(WHOOP_DATA_CONTRACT.stream_names()) == {"workouts", "cycles", "recovery", "sleep"}
    assert WHOOP_DATA_CONTRACT.get_stream("cycles").record_type == "daily_hr"
    assert WHOOP_DATA_CONTRACT.get_stream("sleep").record_type == "sleep"
    assert "recently_played" in SPOTIFY_DATA_CONTRACT.stream_names()
    assert "profile" in SPOTIFY_DATA_CONTRACT.stream_names()


def test_pull_config_rejects_secrets() -> None:
    with pytest.raises(ValueError, match="secrets must not be stored"):
        PullConfig(streams=("workouts",), options={"access_token": "secret-val"})

    cfg = PullConfig(streams=("workouts",), poll_schedule="every 15m")
    with pytest.raises(ValueError, match="secrets must not be stored"):
        cfg.merge_options({"refresh_token": "secret-val"})

    merged = cfg.merge_options({"lookback_days": 14})
    assert merged.options["lookback_days"] == 14


def test_default_contracts_validate_canonical_records() -> None:
    WHOOP_DATA_CONTRACT.validate_record(_whoop_workout())
    WHOOP_DATA_CONTRACT.validate_record(
        PluginRecord(
            plugin_id="whoop",
            stream="sleep",
            external_id="sleep:1",
            record_type="sleep",
            observed_at=datetime(2026, 12, 6, 2, 0, tzinfo=timezone.utc),
            normalized={
                "cycle_id": 5001,
                "nap": False,
                "duration_min": 480.0,
                "sleep_performance_pct": 92.0,
                "sleep_efficiency_pct": 91.25,
                "respiratory_rate": 15.5,
            },
        )
    )
    SPOTIFY_DATA_CONTRACT.validate_record(_spotify_play())

    bad_whoop = PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="workout:bad",
        record_type="workout",
        observed_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        normalized={"duration_min": 30.0},  # missing required 'sport'
    )
    with pytest.raises(ValueError, match="missing required field 'sport'"):
        WHOOP_DATA_CONTRACT.validate_record(bad_whoop)


def test_strict_stream_contract_allows_extensions_namespace() -> None:
    strict = DataContract(
        plugin_id="custom",
        version="1.0.0",
        streams=(
            StreamContract(
                stream="events",
                record_type="event",
                fields=(FieldSpec("title", "string", required=True),),
                allow_extra_fields=False,
            ),
        ),
        default_pull=PullConfig(streams=("events",)),
    )
    ok_rec = PluginRecord(
        plugin_id="custom",
        stream="events",
        external_id="e1",
        record_type="event",
        observed_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        normalized={"title": "ok", "extensions": {"tag": "v1"}},
    )
    strict.validate_record(ok_rec)

    bad_rec = replace(ok_rec, normalized={"title": "ok", "rogue": 1})
    with pytest.raises(ValueError, match="unexpected field"):
        strict.validate_record(bad_rec)


def test_hook_registry_pull_and_transform_without_altering_default_schema() -> None:
    reg = HookRegistry()
    cfg = PluginConfig(plugin_id="whoop", streams=("workouts",))

    def extra_pull(config, env, since, cursor):
        return [
            PluginRecord(
                plugin_id="whoop",
                stream="workouts",
                external_id="workout:hook1",
                record_type="workout",
                observed_at=datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc),
                normalized={"sport": "cycling", "duration_min": 25.0},
            )
        ]

    def enrich(rec: PluginRecord, config: PluginConfig) -> PluginRecord:
        return replace(rec, normalized={**rec.normalized, "extensions": {"source": "custom-hook"}})

    reg.register_pull_hook("whoop", "extra_workouts", extra_pull)
    reg.register_transform_hook("whoop", "tag_source", enrich)

    hooks = reg.list_hooks("whoop")
    assert hooks["whoop"] == {"pull": ["extra_workouts"], "transform": ["tag_source"]}

    out = reg.apply("whoop", [_whoop_workout()], cfg, {})
    assert len(out) == 2
    assert all(r.normalized["extensions"]["source"] == "custom-hook" for r in out)
    # Default contract remains unchanged
    assert "extensions" not in WHOOP_DATA_CONTRACT.get_stream("workouts").field_names()


def test_hook_cannot_break_default_contract_schema() -> None:
    reg = HookRegistry()
    cfg = PluginConfig(plugin_id="whoop", streams=("workouts",))

    def corrupt(rec: PluginRecord, config: PluginConfig) -> PluginRecord:
        norm = dict(rec.normalized)
        norm.pop("sport", None)
        return replace(rec, normalized=norm)

    reg.register_transform_hook("whoop", "drop_sport", corrupt)
    with pytest.raises(ValueError, match="missing required field 'sport'"):
        reg.apply("whoop", [_whoop_workout()], cfg, {})

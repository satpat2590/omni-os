"""Postgres-backed tests for Omni Core Data Contracts & Extension Hooks (OMNI-146)."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from omnikit.plugins import (
    HealthResult,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    SyncResult,
    default_hook_registry,
    get_plugin,
    register_plugin,
    unregister_plugin,
)
from omni_core import plugins as plugins_mod

from test_plugins_core import omni_db_url  # noqa: F401


class _StubWhoop:
    def __init__(self, base) -> None:
        self._base = base

    def manifest(self) -> PluginManifest:
        return self._base.manifest()

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        return HealthResult(status="ok", ok=True, detail="stub")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        rec = PluginRecord(
            plugin_id="whoop",
            stream="workouts",
            external_id="workout:stub-1",
            record_type="workout",
            observed_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
            normalized={"sport": "running", "duration_min": 30.0},
        )
        return SyncResult(
            plugin_id="whoop",
            ok=True,
            records=[rec],
            counts={"workouts": 1},
            next_cursor={"last_sync_at": "2026-12-06T12:00:00Z"},
        )


def test_manager_data_contracts_and_cli(omni_db_url: str, capsys) -> None:  # noqa: F811
    mgr = plugins_mod.PluginManager(dsn_url=omni_db_url, env={})
    contracts = mgr.list_data_contracts()
    ids = {c["plugin_id"] for c in contracts}
    assert {"whoop", "spotify"} <= ids

    spotify_c = mgr.get_data_contract("spotify")
    assert spotify_c["default_pull"]["poll_schedule"] == "every 1m"

    rc = plugins_mod.run(
        argparse.Namespace(plugin_cmd="contract", plugin_id="whoop", as_json=True),
        manager=mgr,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["plugin_id"] == "whoop"
    assert [s["stream"] for s in payload["streams"]] == ["workouts", "cycles", "recovery", "sleep"]


def test_manager_sync_applies_extension_hooks(omni_db_url: str, tmp_path: Path) -> None:  # noqa: F811
    orig = get_plugin("whoop")
    reg = default_hook_registry()
    jsonl_path = tmp_path / "whoop.jsonl"
    try:
        register_plugin(_StubWhoop(orig), replace=True)
        reg.register_transform_hook(
            "whoop",
            "add_ext",
            lambda rec, cfg: replace(rec, normalized={**rec.normalized, "extensions": {"env": "test"}}),
            replace=True,
        )
        mgr = plugins_mod.PluginManager(dsn_url=omni_db_url, env={})
        mgr.enable(
            "whoop",
            streams=["workouts"],
            storage={"kind": "jsonl", "path": str(jsonl_path)},
            consumers=[],
        )
        res = mgr.sync("whoop", run_dokim=False)
        assert res["ok"] is True
        assert res["records_fetched"] == 1
        lines = [json.loads(line) for line in jsonl_path.read_text().splitlines() if line.strip()]
        assert lines[0]["normalized"]["extensions"] == {"env": "test"}
    finally:
        reg.clear("whoop")
        unregister_plugin("whoop")
        register_plugin(orig, replace=True)

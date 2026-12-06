"""Tests for Dokim cheap SQL pre-flight gate, one-off task auto-completion, and tier gate (OMNI-149)."""
from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

import main
from utils import dokim_rules, dokim_runner, dokim_signals, governance
from utils.data import TaskCreate
from utils.plugins import ingest_plugin_records


def test_preflight_short_circuits_without_fetching_signals(clean_db, monkeypatch):
    called = {"signals": 0}

    def _boom(*args, **kwargs):
        called["signals"] += 1
        raise AssertionError("fetch_signals must not be called when preflight short-circuits")

    monkeypatch.setattr(dokim_signals, "fetch_signals", _boom)

    # Empty DB -> short-circuits immediately
    res = dokim_runner.run_dokim_checks(clean_db, owner_id=1)
    assert res["ok"] is True
    assert res["eligible"] is False
    assert res["short_circuited"] is True
    assert res["tier"] == "deterministic"
    assert called["signals"] == 0

    # Active one-off task WITHOUT any verification rule or subtree rules -> still short-circuits
    governance.create(TaskCreate(title="Call dentist", kind="task"), 1, 1)
    res2 = dokim_runner.run_dokim_checks(clean_db, owner_id=1)
    assert res2["eligible"] is False
    assert res2["short_circuited"] is True
    assert called["signals"] == 0


def test_proactive_one_off_task_auto_completes_once_and_then_short_circuits(clean_db):
    now = datetime(2026, 7, 29, 14, 0, tzinfo=timezone.utc)
    task = governance.create(
        TaskCreate(
            title="Afternoon gym session",
            kind="task",
            verification={"automated": dokim_rules.GYM_VERIFICATION_RULE},
        ),
        1,
        1,
    )

    # Ingest qualifying WHOOP workout
    ingest_plugin_records(
        "whoop",
        json.dumps(
            {
                "plugin_id": "whoop",
                "stream": "workouts",
                "external_id": "workout:oneoff-1",
                "record_type": "workout",
                "observed_at": "2026-07-29T13:00:00Z",
                "ended_at": "2026-07-29T13:45:00Z",
                "normalized": {"duration_min": 45.0, "strain": 11.5, "sport": "weightlifting"},
                "content_hash": "sha256:oneoff1",
            }
        ),
        owner_id=1,
        run_dokim=False,
    )

    res = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=now)
    assert res["short_circuited"] is False
    assert res["eligible"] is True
    assert res["proactive_completed"] == 1
    assert res["results"][0]["task_id"] == task["id"]
    assert res["results"][0]["credit_state"] == "verified"

    # Second run sees the completed one-off task and short-circuits cleanly
    res2 = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=now)
    assert res2["short_circuited"] is True
    assert res2["eligible"] is False
    assert res2["proactive_completed"] == 0


def test_dokim_runner_tier_gate(clean_db, monkeypatch):
    now = datetime(2026, 7, 29, 14, 0, tzinfo=timezone.utc)
    governance.create(
        TaskCreate(
            title="Gym routine",
            kind="task",
            verification={"automated": dokim_rules.GYM_VERIFICATION_RULE},
        ),
        1,
        1,
    )

    with pytest.raises(ValueError, match="Invalid Dokim runner tier"):
        dokim_runner.run_dokim_checks(clean_db, owner_id=1, tier="bogus")

    # Running tier="agentic" skips deterministic-only rules without fetching signals
    called = {"signals": 0}
    monkeypatch.setattr(dokim_signals, "fetch_signals", lambda *a, **kw: called.__setitem__("signals", called["signals"] + 1) or [])
    res = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=now, tier="agentic")
    assert res["tier"] == "agentic"
    assert res["proactive_completed"] == 0
    assert called["signals"] == 0

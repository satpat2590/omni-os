"""Offline check-ins keep their original routine day (OMNI-168).

A client that queues a check-in while offline replays it later with an explicit occurrence time.
The bridge threads that time into the completion writer, and the routine's window and quota are
decided in the routine's home time zone at that occurrence time — so two weekend check-ins replayed
on Monday stay two distinct practice days instead of collapsing into one Monday completion.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from main import complete_task_record
from utils import connections, governance
from utils.data import TaskCreate
from utils.routines import Routine

MCP = Path(__file__).resolve().parents[2] / "mcp"
NEW_YORK = "America/New_York"

# The "now" the whole test sees: Monday 13:00 in New York (18:00 UTC), after the weekend whose
# two queued check-ins (Saturday 2026-12-05 and Sunday 2026-12-06) are replayed.
NOW = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def monday_now(monkeypatch):
    """Pin main.py's clock to NOW so occurrence-time validation and windows are deterministic."""
    import main as main_module

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(main_module, "datetime", Clock)
    return NOW


def _routine(db, kind="weekly", count=2, timezone=NEW_YORK):
    rule = Routine(kind=kind, count=count, timezone=timezone)
    return governance.create(TaskCreate(title="Practice", routine=rule), 1, 1)


def _bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import complete_task
    return complete_task


def _local_days(db, task_id):
    rows = db.query(
        "SELECT check_in FROM task_completions WHERE task_id=%s ORDER BY completed_at", (task_id,)
    )
    return [row["check_in"]["local_day"] for row in rows]


def test_two_weekend_checkins_replayed_monday_stay_two_days(clean_db, monkeypatch, monday_now):
    complete_task = _bridge(monkeypatch)
    _, secret = connections.issue("phone", ["check_in"])
    task = _routine(clean_db, kind="weekly", count=7)
    tid = task["id"]

    saturday = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    sunday = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
    assert complete_task(secret, "q-sat", tid, "Saturday", occurred_at=saturday)["points_earned"] == 10
    assert complete_task(secret, "q-sun", tid, "Sunday", occurred_at=sunday)["points_earned"] == 10

    assert _local_days(clean_db, tid) == ["2026-12-05", "2026-12-06"]


def test_same_request_id_replays_once(clean_db, monkeypatch, monday_now):
    complete_task = _bridge(monkeypatch)
    _, secret = connections.issue("phone", ["check_in"])
    task = _routine(clean_db, kind="weekly", count=7)
    tid = task["id"]

    at = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    first = complete_task(secret, "q-1", tid, "notes", occurred_at=at)
    again = complete_task(secret, "q-1", tid, "notes", occurred_at=at)  # retry: original receipt
    assert again["completion_id"] == first["completion_id"]
    assert again["points_earned"] == first["points_earned"]
    assert len(clean_db.query("SELECT 1 FROM task_completions WHERE task_id=%s", (tid,))) == 1


def test_same_request_id_with_a_different_time_is_refused(clean_db, monkeypatch, monday_now):
    complete_task = _bridge(monkeypatch)
    _, secret = connections.issue("phone", ["check_in"])
    task = _routine(clean_db, kind="weekly", count=7)
    tid = task["id"]

    complete_task(secret, "q-1", tid, occurred_at=datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="different command"):
        complete_task(secret, "q-1", tid, occurred_at=datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc))


def test_local_midnight_splits_days_in_the_home_timezone(clean_db, monday_now):
    task = _routine(clean_db, kind="weekly", count=7)
    tid = task["id"]
    zone = ZoneInfo(NEW_YORK)

    # Sunday 23:30 and Monday 00:30 in New York are the same UTC hour, but different local days.
    sunday_night = datetime(2026, 12, 6, 23, 30, tzinfo=zone)
    monday_early = datetime(2026, 12, 7, 0, 30, tzinfo=zone)
    assert complete_task_record(tid, None, at=sunday_night)["points_earned"] == 10
    assert complete_task_record(tid, None, at=monday_early)["points_earned"] == 10

    assert _local_days(clean_db, tid) == ["2026-12-06", "2026-12-07"]


def test_week_boundary_resets_a_weekly_quota_in_the_home_timezone(clean_db, monday_now):
    task = _routine(clean_db, kind="weekly", count=1)
    tid = task["id"]
    zone = ZoneInfo(NEW_YORK)

    sunday_night = datetime(2026, 12, 6, 23, 30, tzinfo=zone)  # previous week's Sunday
    monday_early = datetime(2026, 12, 7, 0, 30, tzinfo=zone)   # new week's Monday
    assert complete_task_record(tid, None, at=sunday_night)["points_earned"] == 10
    assert complete_task_record(tid, None, at=monday_early)["points_earned"] == 10

    periods = [
        row["check_in"]["period_start"]
        for row in clean_db.query(
            "SELECT check_in FROM task_completions WHERE task_id=%s ORDER BY completed_at", (tid,)
        )
    ]
    assert periods == ["2026-11-30", "2026-12-07"]


def test_a_future_occurrence_time_is_refused(clean_db, monday_now):
    task = _routine(clean_db, kind="weekly", count=7)
    tid = task["id"]
    future = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(HTTPException) as refused:
        complete_task_record(tid, None, at=future)
    assert refused.value.status_code == 400

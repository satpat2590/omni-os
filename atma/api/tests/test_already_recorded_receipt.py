"""Already-recorded receipts name the matching day's completion (OMNI-180).

A duplicate check-in for a day or period that is already recorded must return that
record's ``completed_at`` (and completion id), even when later days also have
completions. The receipt used to copy the latest completion overall.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from utils.dharma import complete_task_record
from utils import connections, governance
from utils.data import TaskCreate
from utils.routines import Routine

MCP = Path(__file__).resolve().parents[2] / "mcp"
NEW_YORK = "America/New_York"
UTC = timezone.utc

# Monday 13:00 in New York, after a weekend of check-ins that can be replayed.
NOW = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


@pytest.fixture
def monday_now(monkeypatch):
    from utils import dharma

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(dharma, "datetime", Clock)
    return NOW


def _routine(kind="weekly", count=7, timezone=NEW_YORK):
    rule = Routine(kind=kind, count=count, timezone=timezone)
    return governance.create(TaskCreate(title="Practice", routine=rule), 1, 1)


def _stamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def test_daily_routine_duplicate_for_an_earlier_day_returns_that_days_receipt(clean_db, monday_now):
    task = _routine(kind="interval", count=1)
    tid = task["id"]
    zone = ZoneInfo(NEW_YORK)
    saturday = datetime(2026, 12, 5, 15, 0, tzinfo=zone)
    sunday = datetime(2026, 12, 6, 15, 0, tzinfo=zone)
    monday = datetime(2026, 12, 7, 12, 0, tzinfo=zone)

    sat = complete_task_record(tid, None, at=saturday)
    complete_task_record(tid, None, at=sunday)
    mon = complete_task_record(tid, None, at=monday)
    again = complete_task_record(tid, None, at=saturday)

    assert sat["points_earned"] == 10 and mon["points_earned"] == 10
    assert again["message"] == "Already recorded"
    assert again["points_earned"] == 0
    assert _stamp(again["completed_at"]) == _stamp(sat["completed_at"])
    assert _stamp(again["completed_at"]) != _stamp(mon["completed_at"])
    assert again["completion_id"] == sat["completion_id"]


def test_weekly_routine_duplicate_for_an_earlier_day_returns_that_days_receipt(clean_db, monday_now):
    task = _routine(kind="weekly", count=7)
    tid = task["id"]
    zone = ZoneInfo(NEW_YORK)
    saturday = datetime(2026, 12, 5, 15, 0, tzinfo=zone)
    sunday = datetime(2026, 12, 6, 16, 0, tzinfo=zone)

    sat = complete_task_record(tid, None, at=saturday)
    sun = complete_task_record(tid, None, at=sunday)
    again = complete_task_record(tid, None, at=saturday)

    assert again["message"] == "Already recorded"
    assert _stamp(again["completed_at"]) == _stamp(sat["completed_at"])
    assert _stamp(again["completed_at"]) != _stamp(sun["completed_at"])
    assert again["completion_id"] == sat["completion_id"]


def test_home_timezone_day_picks_the_matching_local_completion(clean_db, monday_now):
    task = _routine(kind="weekly", count=7, timezone=NEW_YORK)
    tid = task["id"]
    zone = ZoneInfo(NEW_YORK)
    sunday_night = datetime(2026, 12, 6, 23, 30, tzinfo=zone)
    monday_early = datetime(2026, 12, 7, 0, 30, tzinfo=zone)

    sunday = complete_task_record(tid, None, at=sunday_night)
    monday = complete_task_record(tid, None, at=monday_early)
    again = complete_task_record(tid, None, at=sunday_night)

    assert again["message"] == "Already recorded"
    assert _stamp(again["completed_at"]) == _stamp(sunday["completed_at"])
    assert _stamp(again["completed_at"]) != _stamp(monday["completed_at"])
    assert again["completion_id"] == sunday["completion_id"]


def test_mcp_duplicate_occurred_at_returns_the_matching_day(clean_db, monkeypatch, monday_now):
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import complete_task

    _, secret = connections.issue("phone", ["check_in"])
    task = _routine(kind="weekly", count=7)
    tid = task["id"]
    saturday = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    sunday = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)

    sat = complete_task(secret, "q-sat", tid, "Saturday", occurred_at=saturday)
    sun = complete_task(secret, "q-sun", tid, "Sunday", occurred_at=sunday)
    again = complete_task(secret, "q-sat-again", tid, "Saturday retry", occurred_at=saturday)

    assert again["message"] == "Already recorded"
    assert _stamp(again["completed_at"]) == _stamp(sat["completed_at"])
    assert _stamp(again["completed_at"]) != _stamp(sun["completed_at"])
    assert again["completion_id"] == sat["completion_id"]


def test_recurring_task_duplicate_for_an_earlier_day_returns_that_days_receipt(clean_db, monday_now):
    task = governance.create(
        TaskCreate(title="Stretch", is_recurring=True, recurrence_pattern="daily"), 1, 1
    )
    tid = task["id"]
    friday = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    sunday = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    first = complete_task_record(tid, None, at=friday)
    later = complete_task_record(tid, None, at=sunday)
    again = complete_task_record(tid, None, at=friday)

    assert first["points_earned"] > 0 and later["points_earned"] > 0
    assert again["message"] == "Already recorded"
    assert _stamp(again["completed_at"]) == _stamp(first["completed_at"])
    assert _stamp(again["completed_at"]) != _stamp(later["completed_at"])
    assert again["completion_id"] == first["completion_id"]


def test_rest_same_day_duplicate_still_returns_already_recorded(clean_db, owner_app, monday_now):
    created = owner_app.post("/api/tasks", json={
        "title": "Practice",
        "routine": {"kind": "weekly", "count": 7, "timezone": "UTC"},
    })
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    first = owner_app.post(f"/api/tasks/{tid}/complete", json={"notes": "done"})
    again = owner_app.post(f"/api/tasks/{tid}/complete", json={"notes": "again"})
    assert first.status_code == 200 and again.status_code == 200
    body = again.json()
    assert body["message"] == "Already recorded"
    assert body["points_earned"] == 0
    assert _stamp(body["completed_at"]) == _stamp(first.json()["completed_at"])
    assert body["completion_id"] == first.json()["completion_id"]

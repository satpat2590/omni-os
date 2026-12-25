"""The Google adapter only sees the dated projection. All HTTP is simulated."""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import requests

from utils import calendar_sync as sync
from utils.agenda import CalendarItem
from utils.data import TaskCreate
from utils.governance import create
from utils.routines import Routine

START = date(2027, 1, 4)
END = START + timedelta(days=7)


def item(**values):
    return CalendarItem(**(dict(task_id=1, title="Gym", day=START, kind="routine", weekly=False, current=False,
                                at=None, done=0, target=1) | values))


def response(**body):
    result = Mock(status_code=200)
    result.json.return_value = body
    return result


def test_publish_uses_dharma_with_weekly_goals_and_no_private_details(clean_db):
    today = datetime.now(timezone.utc).date()
    create(TaskCreate(title="Practice", routine=Routine(kind="weekly", count=3)), 1, 1)
    create(TaskCreate(title="Parcel", description="Private details", kind="errand", scheduled_on=today), 1, 1)
    provider = Mock()
    sync.publish(provider, "UTC")
    items, start, end = provider.reconcile.call_args.args
    assert start <= today < end and (end-start).days == 42
    assert start.weekday() == 0     # weekly goals are keyed by Monday, so none may fall before the window
    assert [i.day for i in items if i.title == "Parcel"] == [today]
    weeks = [i.day for i in items if i.weekly]
    assert weeks and all(start <= day < end and day.weekday() == 0 for day in weeks)
    assert "Private details" not in str(items)


def test_google_reconciles_only_tagged_items_and_retries_after_lost_response(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock(return_value=response(access_token="dummy")))
    req = Mock()
    monkeypatch.setattr(requests, "request", req)
    google = sync.GoogleCalendar("team/calendar", "host-a", "client", "secret", "refresh")
    req.side_effect = [response(items=[]), requests.Timeout()]
    with pytest.raises(requests.Timeout):
        google.reconcile([item()], START, END)
    insert = req.call_args
    assert insert.args[0] == "POST" and "team%2Fcalendar" in insert.args[1]
    body = insert.kwargs["json"]
    assert body["start"] == {"date": "2027-01-04"}
    assert body["end"] == {"date": "2027-01-05"} and body["transparency"] == "transparent"
    saved = dict(body, id="own")
    foreign = dict(body, id="other", extendedProperties={"private":{"dharmaSource":"host-b","dharmaKey":"1/2027-01-04"}})
    history = dict(sync._event(item(day=START-timedelta(days=1)), "host-a"), id="old")
    req.reset_mock()
    req.side_effect = [response(items=[foreign, history, {"id":"unrelated"}], nextPageToken="next"),
                       response(items=[saved])]
    google.reconcile([item()], START, END)
    assert [c.args[0] for c in req.call_args_list] == ["GET", "GET"]
    assert req.call_args.kwargs["params"]["pageToken"] == "next"
    req.side_effect = [response(items=[saved]), response()]
    google.reconcile([item(done=1)], START, END)
    assert req.call_args.args[0] == "PATCH" and req.call_args.kwargs["json"]["summary"] == "✓ Gym"
    req.side_effect = [response(items=[saved, foreign, history]), response()]
    google.reconcile([], START, END)
    assert req.call_args.args[0] == "DELETE" and req.call_args.args[1].endswith("/own")


def test_weekly_goal_spans_its_week_and_shows_progress():
    goal = item(title="Climb", weekly=True, done=1, target=3)
    event = sync._event(goal, "source")
    assert event["summary"] == "Climb (1/3 this week)"
    assert event["start"] == {"date": "2027-01-04"} and event["end"] == {"date": "2027-01-11"}
    assert sync.summary(goal.model_copy(update={"done": 3})) == "✓ Climb"


def test_timed_deadline_compares_instants_after_google_normalizes_offset():
    at = datetime.fromisoformat("2027-01-04T09:00:00-05:00")
    event = sync._event(item(at=at), "source")
    assert event["end"]["dateTime"] == "2027-01-04T14:15:00+00:00"
    assert sync._same(dict(event, start={"dateTime": at.isoformat()}), event)
    assert not sync._same(dict(event, summary="changed"), event)


def test_ics_escapes_folds_and_keeps_an_occurrences_uid():
    now = datetime(2027, 1, 4, 9, tzinfo=timezone.utc)
    title = "Read; think, write \\ " + "日本語" * 20 + "\r\nEND:VEVENT"
    text = sync.ics([item(title=title), item(title="Climb", weekly=True, done=1, target=3),
                     item(title="Call", at=datetime.fromisoformat("2027-01-04T09:00:00-05:00"))], now)
    lines = text.split("\r\n")
    assert text.endswith("END:VCALENDAR\r\n") and "\n" not in text.replace("\r\n", "")
    assert all(len(line.encode()) <= 75 for line in lines)
    whole = text.replace("\r\n ", "").split("\r\n")
    assert "SUMMARY:Read\\; think\\, write \\\\ " + "日本語" * 20 + "\\nEND:VEVENT" in whole
    assert whole.count("BEGIN:VEVENT") == whole.count("END:VEVENT") == 3    # a title can't end its event
    assert "SUMMARY:Climb (1/3 this week)" in whole and "DTEND;VALUE=DATE:20270111" in whole
    assert "DTSTART:20270104T140000Z" in whole and "DTEND:20270104T141500Z" in whole
    uid = next(line for line in whole if line.startswith("UID"))
    assert uid in sync.ics([item(title="Renamed", done=1)], now)

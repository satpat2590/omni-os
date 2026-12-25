"""One-way publication of dated Dharma occurrences. No calendar can write to Atma."""
from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from .agenda import CalendarItem, schedule
from .connections import owner_id


class Calendar(Protocol):
    def reconcile(self, items: list[CalendarItem], start: date, end: date) -> None: ...


def publish(calendar: Calendar, zone: str):
    today = datetime.now(ZoneInfo(zone)).date()
    # Whole weeks from last Monday: a weekly goal is keyed by its Monday, so a window that
    # started mid-week would create that goal again on every pass.
    start = today - timedelta(days=today.weekday() + 7)
    calendar.reconcile(schedule(owner_id(), start, 42, zone), start, start + timedelta(days=42))


def summary(item):
    """The event title: a tick once done, and progress while a weekly goal is open."""
    if item.done >= item.target:
        return "✓ " + item.title
    return f"{item.title} ({item.done}/{item.target} this week)" if item.weekly else item.title


def _event(item, source):
    if item.at:
        start = item.at.astimezone(timezone.utc)
        left = {"dateTime": start.isoformat()}
        right = {"dateTime": (start + timedelta(minutes=15)).isoformat()}
    else:
        left = {"date": item.day.isoformat()}
        right = {"date": (item.day + timedelta(days=7 if item.weekly else 1)).isoformat()}
    return {
        "summary": summary(item),
        "start": left, "end": right, "transparency": "transparent",
        "extendedProperties": {"private": {"dharmaSource": source,
                                           "dharmaKey": f"{item.task_id}/{item.day}"}},
    }


def _same(remote, desired):
    if any(remote.get(k) != desired[k] for k in ("summary", "transparency")):
        return False
    for key in ("start", "end"):
        wanted, actual = desired[key], remote.get(key, {})
        if "date" in wanted:
            if actual.get("date") != wanted["date"]:
                return False
        elif not actual.get("dateTime") or (datetime.fromisoformat(actual["dateTime"])
                                            != datetime.fromisoformat(wanted["dateTime"])):
            return False
    return True


class GoogleCalendar:
    """Only manage this publisher's tagged events. Re-list before retrying any failed run."""

    def __init__(self, calendar_id, source, client_id, client_secret, refresh_token):
        if not all((calendar_id, source, client_id, client_secret, refresh_token)) or len(source) > 128:
            raise ValueError("Incomplete Google calendar configuration")
        self.url = "https://www.googleapis.com/calendar/v3/calendars/" + quote(calendar_id, safe="") + "/events"
        self.source = source
        self.oauth = dict(client_id=client_id, client_secret=client_secret,
                          refresh_token=refresh_token, grant_type="refresh_token")

    def reconcile(self, items, start, end):
        token = requests.post("https://oauth2.googleapis.com/token", data=self.oauth,
                              timeout=20, allow_redirects=False)
        token.raise_for_status()
        headers = {"Authorization": "Bearer " + token.json()["access_token"]}

        def request(method, suffix="", **kwargs):
            response = requests.request(method, self.url + suffix, headers=headers,
                                        timeout=20, allow_redirects=False, **kwargs)
            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                raise ValueError("Unexpected calendar response")
            return response

        desired = {f"{item.task_id}/{item.day}": _event(item, self.source) for item in items}
        params = {"privateExtendedProperty": "dharmaSource=" + self.source,
                  "fields": "nextPageToken,items(id,summary,start,end,transparency,extendedProperties)"}
        managed = []
        while True:
            page = request("GET", params=params).json()
            for event in page.get("items", []):
                meta = event.get("extendedProperties", {}).get("private", {})
                key = meta.get("dharmaKey", "")
                task, _, day = key.partition("/")
                if meta.get("dharmaSource") != self.source or not task.isdecimal():
                    continue
                try:
                    when = date.fromisoformat(day)
                except ValueError:
                    continue
                if start <= when < end:
                    managed.append((key, event))
            if not page.get("nextPageToken"):
                break
            params["pageToken"] = page["nextPageToken"]

        # Finish reading first so writes cannot perturb pagination. Create replacements
        # before removing stale entries, including duplicates from interrupted attempts.
        stale = []
        for key, event in managed:
            body = desired.pop(key, None)
            path = "/" + quote(event["id"], safe="")
            if body is None:
                stale.append(path)
            elif not _same(event, body):
                request("PATCH", path, json=body)
        for body in desired.values():
            request("POST", json=body)
        for path in stale:
            request("DELETE", path)

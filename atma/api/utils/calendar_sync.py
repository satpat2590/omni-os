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


def upcoming(zone: str):
    """What every external calendar shows, as (items, start, end): six whole weeks from last Monday."""
    today = datetime.now(ZoneInfo(zone)).date()
    # Whole weeks from last Monday: a weekly goal is keyed by its Monday, so a window that
    # started mid-week would create that goal again on every pass.
    start = today - timedelta(days=today.weekday() + 7)
    return schedule(owner_id(), start, 42, zone), start, start + timedelta(days=42)


def publish(calendar: Calendar, zone: str):
    calendar.reconcile(*upcoming(zone))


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


def _ics_line(name, value):
    """One iCalendar line (RFC 5545), folded so that none is longer than 75 bytes."""
    parts, size = [""], 0
    for char in f"{name}:{value}":
        width = len(char.encode())
        if size + width > 75:
            parts.append(" ")
            size = 1
        parts[-1] += char
        size += width
    return "\r\n".join(parts) + "\r\n"


def _ics_text(value):
    value = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    value = "\\n".join(value.splitlines())
    return "".join(char for char in value if char >= " " and char != "\x7f")


def ics(items, now):
    """The items as an iCalendar file any calendar app can subscribe to. An occurrence keeps its UID,
    so an app updates it in place when it is done or renamed."""
    stamp = "%Y%m%dT%H%M%SZ"
    lines = [("BEGIN", "VCALENDAR"), ("VERSION", "2.0"), ("PRODID", "-//Omni//Atma Dharma//EN"),
             ("METHOD", "PUBLISH"), ("X-WR-CALNAME", "Dharma"),
             ("REFRESH-INTERVAL;VALUE=DURATION", "PT1H"), ("X-PUBLISHED-TTL", "PT1H")]
    for item in items:
        lines += [("BEGIN", "VEVENT"), ("UID", f"{item.task_id}-{item.day}@dharma.atma"),
                  ("DTSTAMP", now.astimezone(timezone.utc).strftime(stamp))]
        if item.at:
            at = item.at.astimezone(timezone.utc)
            lines += [("DTSTART", at.strftime(stamp)), ("DTEND", (at + timedelta(minutes=15)).strftime(stamp))]
        else:
            last = item.day + timedelta(days=7 if item.weekly else 1)
            lines += [("DTSTART;VALUE=DATE", f"{item.day:%Y%m%d}"), ("DTEND;VALUE=DATE", f"{last:%Y%m%d}")]
        lines += [("SUMMARY", _ics_text(summary(item))), ("TRANSP", "TRANSPARENT"), ("END", "VEVENT")]
    return "".join(_ics_line(*line) for line in [*lines, ("END", "VCALENDAR")])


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

"""Dharma's calendar projection. All caller ranges are half-open local dates."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel

from . import routines
from .db import db

DAY = timedelta(days=1)


class CalendarItem(BaseModel):
    task_id: int
    title: str
    kind: Literal["task", "routine", "errand"]
    day: date
    at: datetime | None
    weekly: bool
    current: bool
    done: int
    target: int


def schedule(owner, start, days, zone_name):
    try:
        zone = ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("Choose a valid calendar time zone") from None
    if not 1 <= days <= 42 or not 2 <= start.year <= 9998:
        raise ValueError("Invalid calendar range")
    end = start + days * DAY
    with db.cursor() as cur:
        # Completed one-offs are inactive. Keep those on the calendar, but omit archives.
        cur.execute("""
            SELECT t.id, t.title, t.kind, t.created_at, t.routine, t.scheduled_on, t.due_date,
                   NOT t.is_active AS completed
              FROM public.tasks t
             WHERE (t.assigned_to = %s OR t.assigned_to IS NULL)
               AND (t.is_active OR (NOT t.is_recurring AND EXISTS
                    (SELECT 1 FROM public.task_completions c WHERE c.task_id = t.id)))
               AND (t.routine IS NOT NULL OR t.scheduled_on BETWEEN %s AND %s
                    OR (t.due_date >= %s AND t.due_date < %s))
        """, (owner, start, end - DAY, datetime.combine(start, time.min, zone),
              datetime.combine(end, time.min, zone)))
        tasks = cur.fetchall()
        rules = [t for t in tasks if t["routine"]]
        stamps = defaultdict(list)
        if rules:
            # Include complete quota windows on both sides, even across local midnight.
            margin = max(7, *(t["routine"]["count"] for t in rules)) + 1
            cur.execute("""SELECT task_id, completed_at FROM public.task_completions
                           WHERE task_id = ANY(%s) AND completed_at >= %s AND completed_at < %s""",
                        ([t["id"] for t in rules],
                         datetime.combine(start, time.min, timezone.utc) - margin * DAY,
                         datetime.combine(end, time.min, timezone.utc) + margin * DAY))
            for row in cur.fetchall():
                stamps[row["task_id"]].append(row["completed_at"])

    now = datetime.now(timezone.utc)
    items = []
    for task in tasks:
        base = dict(task_id=task["id"], title=task["title"], kind=task["kind"])
        rule = task["routine"]
        if not rule:
            at = None if task["scheduled_on"] else task["due_date"].astimezone(zone)
            day = task["scheduled_on"] or at.date()
            if start <= day < end:
                items.append(CalendarItem(**base, day=day, at=at, weekly=False,
                                          current=day == now.astimezone(zone).date(), done=int(task["completed"]), target=1))
            continue

        home = ZoneInfo(rule["timezone"])
        created = task["created_at"]
        first = routines.anchor_day(rule, created)
        seen = set()
        for offset in range(days):
            day = start + offset * DAY
            local = datetime.combine(day, time(12), home)
            if day < first or not routines.in_range(rule, local):
                continue
            left, right, target = routines.window(rule, created, local)
            weekly = rule["kind"] == "weekly" and target < 7
            if weekly:
                # A quota is one goal per week, never seven invented appointments.
                if left.date() in seen:
                    continue
                seen.add(left.date())
                day = left.date()
            elif rule["kind"] == "weekly":
                left = datetime.combine(day, time.min, home)
                right, target = left + DAY, 1
            elif day != left.date():
                continue
            done = len({s.astimezone(home).date() for s in stamps[task["id"]] if left <= s < right and routines.in_range(rule, s)})
            items.append(CalendarItem(**base, day=day, at=None, weekly=weekly,
                                      current=left <= now < right and routines.in_range(rule, now),
                                      done=min(target, done), target=target))
    return sorted(items, key=lambda i: (i.day, i.at is not None, i.at, i.title.casefold(), i.task_id))

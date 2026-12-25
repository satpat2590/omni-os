"""What a check-in earns (OMNI-319): 10 x path level x routine streak; quality adjusts one-off tasks.

**Path level.** A path is a skill: the second level of the Soul Tree, such as Languages > Japanese,
with everything under it. Its level comes from the days it was practised before today, so splitting
the work into many small tasks doesn't raise it. Levels never drop. A task tagged only on a broad area
("Go to the gym" on Movement) is on no path and stays at level 1.

**Streak.** Each week a routine is kept adds 10%, up to double. A missed week takes one step back
instead of starting over.

The award is worked out once, from what happened before the check-in, and stored with its parts in the
completion's ``check_in.award``. Later changes to a tag, a routine or this formula don't rewrite it.
Dokim decides separately whether the points are verified.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from math import ceil
from typing import Any, Dict, Iterable, Mapping, Optional
from zoneinfo import ZoneInfo

from . import routines

BASE = 10
MAX_LEVEL = 10
LEVEL_STEP = 0.2      # level 10 earns 2.8x
DAYS_PER_LEVEL = 5    # level 2 after 5 days, 3 after 15, 4 after 30 ... 10 after 225
STREAK_STEP = 0.1
MAX_STREAK = 10       # double
LATE = 0.5
KEPT = 0.8            # share of an interval routine's week that keeps it


@dataclass(frozen=True)
class Award:
    points: int
    base: int = BASE
    path: Optional[str] = None
    path_days: int = 0
    level: int = 1
    streak: int = 0
    quality: float = 1.0
    late: bool = False

    def snapshot(self) -> Dict[str, Any]:
        return asdict(self)

    def message(self) -> str:
        why = []
        if self.path:
            why.append(f"{self.path} level {self.level}")
        if self.streak:
            why.append(f"+{round(self.streak * STREAK_STEP * 100)}% streak")
        if self.late:
            why.append("half for late")
        return f"Recorded {self.points} points" + (f": {', '.join(why)}" if why else "")


def level_for(days: int) -> int:
    """The path level after practising on ``days`` earlier days. Each level takes longer than the last."""
    level = 1
    while level < MAX_LEVEL and days >= DAYS_PER_LEVEL * level * (level + 1) // 2:
        level += 1
    return level


def streak(rule: Mapping[str, Any], created: datetime, now: datetime, stamps: Iterable[datetime]) -> int:
    """Streak steps from the finished weeks before ``now``; the current week doesn't count yet.

    A weekly routine keeps a calendar week by meeting its target. An interval routine is judged on the
    shortest run of whole periods that covers a week, and 80% of them keeps it.
    """
    zone = ZoneInfo(rule["timezone"])
    anchor = routines.anchor_day(rule, created)
    if rule["kind"] == "weekly":
        anchor -= timedelta(days=anchor.weekday())
        period, per_week, need = 1, 7, rule["count"]
    else:
        period = rule["count"]
        per_week = ceil(7 / period)
        need = ceil(per_week * KEPT)
    # periods checked in, numbered from the routine's start
    done = {(stamp.astimezone(zone).date() - anchor).days // period for stamp in stamps if routines.in_range(rule, stamp)}
    steps = 0
    for week in range((now.astimezone(zone).date() - anchor).days // (period * per_week)):
        kept = sum(1 for n in range(week * per_week, (week + 1) * per_week) if n in done) >= need
        steps = min(MAX_STREAK, steps + 1) if kept else max(0, steps - 1)
    return steps


def calculate(*, quality: int = 3, late: bool = False, path: Optional[str] = None, path_days: int = 0,
              streak_steps: int = 0) -> Award:
    level = level_for(path_days)
    factor = 1.2 if quality >= 4 else 0.8 if quality <= 2 else 1.0
    earned = BASE * (1 + LEVEL_STEP * (level - 1)) * (1 + STREAK_STEP * streak_steps) * factor * (LATE if late else 1)
    return Award(points=max(1, int(earned + 0.5 + 1e-9)), path=path, path_days=path_days, level=level,
                 streak=streak_steps, quality=factor, late=late)


def _best_path(cur, task_id: int, holder: int, now: datetime) -> tuple[Optional[str], int]:
    """The task's most practised path and its practice days before today (UTC)."""
    cur.execute(
        """WITH RECURSIVE up AS (
               SELECT t.id, t.parent_tag_id, t.name FROM public.tags t
                 JOIN public.task_tags l ON l.tag_id = t.id WHERE l.task_id = %s
               UNION
               SELECT p.id, p.parent_tag_id, p.name FROM up JOIN public.tags p ON p.id = up.parent_tag_id
           ), under AS (
               SELECT up.id AS path_id, up.name, up.id FROM up
                 JOIN public.tags area ON area.id = up.parent_tag_id AND area.parent_tag_id IS NULL
               UNION
               SELECT u.path_id, u.name, t.id FROM under u JOIN public.tags t ON t.parent_tag_id = u.id
           )
           SELECT u.name, count(DISTINCT (c.completed_at AT TIME ZONE 'UTC')::date) AS days
             FROM under u
             LEFT JOIN public.task_tags l ON l.tag_id = u.id
             LEFT JOIN public.tasks k ON k.id = l.task_id AND (k.assigned_to = %s OR k.assigned_to IS NULL)
             LEFT JOIN public.task_completions c ON c.task_id = k.id AND c.points > 0 AND c.completed_at < %s
            GROUP BY u.path_id, u.name ORDER BY days DESC, u.path_id LIMIT 1""",
        (task_id, holder, now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)),
    )
    row = cur.fetchone()
    return (row["name"], int(row["days"])) if row else (None, 0)


def award(cur, task: Mapping[str, Any], *, holder: int, now: datetime, quality: int, late: bool) -> Award:
    """What completing ``task`` at ``now`` earns, given everything recorded before it."""
    path, days = _best_path(cur, task["id"], holder, now)
    steps = 0
    if task.get("routine"):
        quality = 3  # a routine pays for showing up, however the session went
        cur.execute("SELECT completed_at FROM public.task_completions WHERE task_id = %s AND completed_at < %s",
                    (task["id"], now))
        steps = streak(task["routine"], task["created_at"], now, [r["completed_at"] for r in cur.fetchall()])
    return calculate(quality=quality, late=late, path=path, path_days=days, streak_steps=steps)

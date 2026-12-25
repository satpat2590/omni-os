"""Points grow with a path's level and a routine's streak (OMNI-319)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from psycopg2.extras import Json

from utils.dharma import complete_task_record
from utils import points
from utils.data import CompletionData

UTC = timezone.utc
MONDAY = datetime(2026, 1, 5, 12, tzinfo=UTC)
WEEKLY = {"kind": "weekly", "count": 3, "timezone": "UTC"}
DAILY = {"kind": "interval", "count": 1, "timezone": "UTC"}
JAPANESE = ("Languages", "Japanese")


def days(*offsets):
    return [MONDAY + timedelta(days=n) for n in offsets]


# ---------------------------------------------------------------- the formula

def test_each_level_takes_longer_and_the_last_is_ten():
    starts = [next(d for d in range(400) if points.level_for(d) == level) for level in range(1, 11)]
    assert starts == [0, 5, 15, 30, 50, 75, 105, 140, 180, 225]
    assert points.level_for(10_000) == 10


@pytest.mark.parametrize("kwargs, earned", [
    ({}, 10), ({"path_days": 5}, 12), ({"path_days": 225}, 28), ({"streak_steps": 3}, 13),
    ({"path_days": 30, "streak_steps": 10}, 32), ({"quality": 5}, 12), ({"quality": 1}, 8),
    ({"late": True}, 5), ({"late": True, "quality": 1}, 4),
    ({"path_days": 225, "streak_steps": 10, "quality": 5}, 67),
])
def test_what_a_check_in_earns(kwargs, earned):
    assert points.calculate(**kwargs).points == earned


def test_the_message_says_why():
    assert points.calculate().message() == "Recorded 10 points"
    award = points.calculate(path="Japanese", path_days=15, streak_steps=2, late=True)
    assert award.message() == "Recorded 8 points: Japanese level 3, +20% streak, half for late"


# ---------------------------------------------------------------- streaks

def test_a_weekly_streak_steps_up_when_kept_and_one_back_when_missed():
    kept = days(0, 2, 4, 7, 9, 11)                     # weeks 1 and 2 kept, week 3 has two days
    stamps = kept + days(14, 16)
    at = lambda n: points.streak(WEEKLY, MONDAY, MONDAY + timedelta(days=n), stamps)
    assert [at(4), at(7), at(14), at(20), at(21), at(28), at(35)] == [0, 1, 2, 2, 1, 0, 0]


def test_two_check_ins_on_one_day_are_one_day():
    same_day = [MONDAY, MONDAY + timedelta(hours=1), MONDAY + timedelta(hours=2)]
    assert points.streak(WEEKLY, MONDAY, MONDAY + timedelta(days=7), same_day) == 0


def test_a_daily_routine_survives_one_missed_day_a_week_but_not_two():
    week_later = MONDAY + timedelta(days=7)
    assert points.streak(DAILY, MONDAY, week_later, days(0, 1, 2, 3, 4, 5)) == 1
    assert points.streak(DAILY, MONDAY, week_later, days(0, 1, 2, 3, 4)) == 0


def test_long_intervals_and_the_cap():
    monthly = {"kind": "interval", "count": 30, "timezone": "UTC"}
    assert points.streak(monthly, MONDAY, MONDAY + timedelta(days=61), days(3, 40)) == 2
    assert points.streak(DAILY, MONDAY, MONDAY + timedelta(days=200), days(*range(200))) == points.MAX_STREAK


def test_a_streak_uses_the_routine_home_time_zone():
    rule = {**WEEKLY, "count": 1, "timezone": "America/New_York"}
    sunday_night_in_new_york = datetime(2026, 1, 12, 3, tzinfo=UTC)
    assert points.streak(rule, MONDAY, MONDAY + timedelta(days=7), [sunday_night_in_new_york]) == 1


# ---------------------------------------------------------------- on a real database

def make_task(db, path=(), *, category="mental", routine=None, due=None, owner=1, created=MONDAY):
    tid = db.query(
        """INSERT INTO public.tasks (title, category, assigned_to, routine, is_recurring, recurrence_pattern, due_date, created_at)
           VALUES ('t', %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (category, owner, Json(routine) if routine else None, bool(routine), "weekly" if routine else None, due, created),
    )[0]["id"]
    parent = None
    for name in path:
        found = db.query("SELECT id FROM public.tags WHERE category=%s AND name=%s AND parent_tag_id IS NOT DISTINCT FROM %s",
                         (category, name, parent))
        parent = (found or db.query("INSERT INTO public.tags (name, category, parent_tag_id) VALUES (%s,%s,%s) RETURNING id",
                                    (name, category, parent)))[0]["id"]
    if parent:
        db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s,%s)", (tid, parent))
    return tid


def done(tid, at, quality=None):
    return complete_task_record(tid, CompletionData(quality=quality, notes=""), at=at)


def practise(db, path, offsets, **kwargs):
    for n in offsets:
        done(make_task(db, path, **kwargs), MONDAY + timedelta(days=n))


def stored(db, completion_id):
    return db.query("SELECT points, check_in FROM public.task_completions WHERE id=%s", (completion_id,))[0]


def test_practice_anywhere_under_a_path_raises_the_whole_path(clean_db):
    practise(clean_db, (*JAPANESE, "Reading"), range(5))
    result = done(make_task(clean_db, (*JAPANESE, "Listening")), MONDAY + timedelta(days=5))
    assert result["points_earned"] == 12
    assert result["message"] == "Recorded 12 points: Japanese level 2"
    row = stored(clean_db, result["completion_id"])
    assert row["points"] == 12
    award = row["check_in"]["award"]
    assert (award["path"], award["path_days"], award["level"]) == ("Japanese", 5, 2)
    # A different language is a different path.
    assert done(make_task(clean_db, ("Languages", "Spanish")), MONDAY + timedelta(days=5))["points_earned"] == 10


def test_many_tasks_in_one_day_are_one_day_of_practice(clean_db):
    for _ in range(8):
        assert done(make_task(clean_db, JAPANESE), MONDAY)["points_earned"] == 10
    result = done(make_task(clean_db, JAPANESE), MONDAY + timedelta(days=1))
    assert stored(clean_db, result["completion_id"])["check_in"]["award"]["path_days"] == 1


def test_a_broad_area_is_not_a_path(clean_db):
    practise(clean_db, ("Movement",), range(6), category="physical")
    result = done(make_task(clean_db, ("Movement",), category="physical"), MONDAY + timedelta(days=6))
    assert (result["points_earned"], result["message"]) == (10, "Recorded 10 points")


def test_an_untagged_task_and_an_errand(clean_db):
    assert done(make_task(clean_db), MONDAY)["points_earned"] == 10
    errand = done(make_task(clean_db, category="errand"), MONDAY)
    assert errand["points_earned"] == 0
    assert "award" not in stored(clean_db, errand["completion_id"])["check_in"]


def test_another_persons_practice_does_not_raise_your_level(clean_db):
    other = clean_db.query("INSERT INTO public.users (name) VALUES ('Someone else') RETURNING id")[0]["id"]
    practise(clean_db, JAPANESE, range(5), owner=other)
    assert done(make_task(clean_db, JAPANESE), MONDAY + timedelta(days=6))["points_earned"] == 10


def test_a_kept_routine_earns_more_each_week_and_old_awards_stay(clean_db):
    gym = make_task(clean_db, ("Movement",), category="physical", routine=WEEKLY)
    earned = [done(gym, MONDAY + timedelta(days=7 * week + day))["points_earned"] for week in range(4) for day in (0, 2, 4)]
    assert earned == [10] * 3 + [11] * 3 + [12] * 3 + [13] * 3
    assert [r["points"] for r in clean_db.query("SELECT points FROM public.task_completions ORDER BY completed_at")] == earned


def test_a_routine_pays_for_showing_up_whatever_the_quality(clean_db):
    gym = make_task(clean_db, routine=WEEKLY)
    assert [done(gym, MONDAY + timedelta(days=n), quality=q)["points_earned"] for n, q in ((0, 5), (1, 1))] == [10, 10]
    assert done(make_task(clean_db), MONDAY, quality=5)["points_earned"] == 12


def test_a_late_task_earns_half_and_never_takes_points_away(clean_db):
    result = done(make_task(clean_db, JAPANESE, due=MONDAY), MONDAY + timedelta(days=1))
    assert (result["points_earned"], result["message"]) == (5, "Recorded 5 points: Japanese level 1, half for late")


def test_a_back_dated_check_in_only_counts_what_came_before_it(clean_db):
    practise(clean_db, JAPANESE, range(5))
    assert done(make_task(clean_db, JAPANESE), MONDAY + timedelta(days=2))["points_earned"] == 10


def test_streak_uses_planned_start():
    rule = dict(DAILY, starts_on="2026-01-08")
    assert points.streak(rule, MONDAY, MONDAY + timedelta(days=10), days(*range(3, 10))) == 1

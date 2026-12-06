"""Tests for migration 018 (dokim.daily_workouts) and Zone 3+ gym verification logic (OMNI-148)."""
from __future__ import annotations

import io
from datetime import date, datetime, timezone

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from migrate import migrate, migrations
from utils import dokim_rules, dokim_signals
from utils.dokim_signals import SignalRecord


def _exec(db_or_url, statement, params=()):
    url = db_or_url.url() if callable(getattr(db_or_url, "url", None)) else db_or_url
    con = psycopg2.connect(url)
    try:
        with con.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(statement, params)
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


def test_migration_018_upgrades_is_idempotent_under_empty_search_path(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version <= "017":
            (tmp_path / path.name).write_text(path.read_text())
    assert migrate(url, directory=tmp_path, out=io.StringIO())[-1] == "017"

    applied = migrate(url, out=io.StringIO())
    assert "018" in applied

    # Re-running 018 under search_path = '' must be completely harmless.
    sql_018 = dict(migrations())["018"].read_text()
    _exec(url, "SET LOCAL search_path = '';\n" + sql_018)

    # Empty DB queries return 0 rows cleanly.
    assert _exec(url, "SELECT * FROM dokim.daily_workouts") == []
    assert _exec(url, "SELECT * FROM dokim.whoop_daily_workouts") == []


def test_dokim_daily_workouts_projection_and_nullability(clean_db):
    # 1. Two WHOOP workouts on the same UTC date (2026-07-29)
    _exec(
        clean_db,
        """
        INSERT INTO public.plugin_records
            (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized, content_hash)
        VALUES
            (1, 'whoop', 'workouts', 'w-1', 'workout',
             '2026-07-29T14:00:00Z', '2026-07-29T14:40:00Z',
             %s, 'hash-w-1'),
            (1, 'whoop', 'workouts', 'w-2', 'workout',
             '2026-07-29T20:00:00Z', '2026-07-29T20:20:00Z',
             %s, 'hash-w-2'),
            (1, 'whoop', 'cycles', 'c-1', 'daily_hr',
             '2026-07-29T05:00:00Z', '2026-07-30T05:00:00Z',
             %s, 'hash-c-1'),
            (1, 'apple_health', 'workouts', 'ah-1', 'workout',
             '2026-07-30T10:00:00Z', NULL,
             %s, 'hash-ah-1'),
            (1, 'whoop', 'workouts', 'w-3', 'workout',
             '2026-07-31T08:00:00Z', '2026-07-31T08:30:00Z',
             %s, 'hash-w-3')
        """,
        (
            Json({
                "duration_min": 40.0,
                "kilojoules": 1673.6,  # 400.00 kcal
                "strain": 11.2,
                "sport": "weightlifting",
                "zone_duration_ms": {"zone_2": 600000, "zone_3": 900000, "zone_4": 300000, "zone_5": 0},
            }),
            Json({
                "kilojoules": 418.4,  # 100.00 kcal; duration_min omitted -> derived from ended_at (20 min)
                "strain": 7.5,
                "sport": "cycling",
                "zone_duration_ms": {"zone_three_milli": 300000},  # legacy key: 5 min
            }),
            Json({"strain": 14.0, "max_hr_bpm": 175}),
            Json({"sport": "yoga", "zone_duration_ms": {}}),  # optional duration/calories/zones -> NULL
            Json({"duration_min": 30.0, "sport": "walking", "zone_duration_ms": {"zone_1": 1800000}}),
        ),
    )

    rows = _exec(
        clean_db,
        "SELECT owner_id, plugin_id, as_of_date, did_workout, workout_duration, "
        "calories_burned, zone3_plus_minutes, strain, sport "
        "FROM dokim.daily_workouts ORDER BY as_of_date ASC, plugin_id ASC",
    )
    assert len(rows) == 3

    day1 = rows[0]
    assert day1["owner_id"] == 1
    assert day1["plugin_id"] == "whoop"
    assert day1["as_of_date"] == date(2026, 7, 29)
    assert day1["did_workout"] is True
    assert day1["workout_duration"] == 60.0
    assert day1["calories_burned"] == 500.0
    assert day1["zone3_plus_minutes"] == 25.0
    assert day1["strain"] == 11.2
    assert day1["sport"] == "weightlifting"

    day2 = rows[1]
    assert day2["plugin_id"] == "apple_health"
    assert day2["as_of_date"] == date(2026, 7, 30)
    assert day2["did_workout"] is True
    assert day2["workout_duration"] is None
    assert day2["calories_burned"] is None
    assert day2["zone3_plus_minutes"] is None
    assert day2["strain"] is None
    assert day2["sport"] == "yoga"

    day3 = rows[2]
    assert day3["plugin_id"] == "whoop"
    assert day3["as_of_date"] == date(2026, 7, 31)
    assert day3["workout_duration"] == 30.0
    assert day3["calories_burned"] is None
    assert day3["zone3_plus_minutes"] == 0.0

    whoop_rows = _exec(clean_db, "SELECT plugin_id, as_of_date FROM dokim.whoop_daily_workouts ORDER BY as_of_date")
    assert [r["as_of_date"] for r in whoop_rows] == [date(2026, 7, 29), date(2026, 7, 31)]


def test_zone3_plus_gym_verification_rules_and_signal_enrichment(clean_db):
    now = datetime(2026, 7, 29, 14, 0, tzinfo=timezone.utc)

    # Backward compatibility: default GYM_VERIFICATION_RULE unchanged (2 clauses)
    assert len(dokim_rules.GYM_VERIFICATION_RULE["clauses"]) == 2

    # Go to the gym preset mapping
    mapped = dokim_rules.preset_rule_for_task("  Go to the gym ")
    assert mapped is not None
    assert mapped == dokim_rules.GO_TO_THE_GYM_RULE
    assert dokim_rules.preset_rule_for_task("Read a book") is None

    # Workout with 18 min in Zone 3+4+5 (1080000 ms) but short duration_min (18 < 20)
    z3_workout = SignalRecord(
        provider_id="whoop",
        signal_type="workout",
        external_id="w-z3",
        observed_at=now,
        metrics={
            "duration_min": 18,
            "strain": 7.0,
            "zone_duration_ms": {"zone_2": 120000, "zone_3": 720000, "zone_4": 360000},
        },
    )
    # Default GYM_VERIFICATION_RULE (requires duration_min >= 20) misses 18 min
    assert dokim_rules.evaluate_rule(dokim_rules.GYM_VERIFICATION_RULE, [z3_workout]).matched is False

    # GO_TO_THE_GYM_RULE (min_zone3_plus_minutes=15) matches via Zone 3+ clause!
    res = dokim_rules.evaluate_rule(dokim_rules.GO_TO_THE_GYM_RULE, [z3_workout])
    assert res.matched is True
    assert res.quality == 3
    assert "zone3_plus_minutes=18" in res.rationale

    # Strict require_zone3_plus=True requires BOTH duration_min >= 20 AND zone3_plus_minutes >= 20
    strict_rule = dokim_rules.go_to_the_gym_verification_rule(
        min_workout_minutes=20,
        min_zone3_plus_minutes=20,
        require_zone3_plus=True,
    )
    assert dokim_rules.evaluate_rule(strict_rule, [z3_workout]).matched is False

    long_z3_workout = SignalRecord(
        provider_id="whoop",
        signal_type="workout",
        external_id="w-z3-long",
        observed_at=now,
        metrics={
            "duration_min": 45,
            "strain": 11.0,
            "zone_duration_ms": {"zone_3": 900000, "zone_4": 600000, "zone_5": 60000},  # 26 min
        },
    )
    res_strict = dokim_rules.evaluate_rule(strict_rule, [long_z3_workout])
    assert res_strict.matched is True
    assert res_strict.quality == 5

    # Verify fetch_signals() populates zone3_plus_minutes from plugin_records
    _exec(
        clean_db,
        "INSERT INTO public.plugin_configs (owner_id, plugin_id, enabled, dokim_registered) "
        "VALUES (1, 'whoop', TRUE, TRUE) ON CONFLICT (owner_id, plugin_id) DO UPDATE SET enabled = TRUE, dokim_registered = TRUE",
    )
    _exec(
        clean_db,
        "INSERT INTO public.plugin_records "
        "(owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, content_hash) "
        "VALUES (1, 'whoop', 'workouts', 'w-sig-1', 'workout', %s, %s, 'hash-sig-1')",
        (
            now,
            Json({"duration_min": 35, "zone_duration_ms": {"zone_3": 900000, "zone_4": 300000}}),
        ),
    )
    signals = dokim_signals.fetch_signals(
        1,
        datetime(2026, 7, 29, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 29, 23, 59, tzinfo=timezone.utc),
        provider_id="whoop",
    )
    assert len(signals) == 1
    assert signals[0].metrics["zone3_plus_minutes"] == 20.0

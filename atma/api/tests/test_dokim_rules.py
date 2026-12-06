"""Tests for Dokim migration 016, declarative rule validation, subtree ancestry, predicates, and signal adapter."""
from __future__ import annotations

import io
from datetime import datetime, timezone

import psycopg2
import pytest
from psycopg2.extras import Json

from migrate import migrate, migrations
from utils import dokim, dokim_rules, dokim_signals
from utils.dokim_signals import SignalRecord


def _exec(url, statement, params=()):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(statement, params)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


# ---------------------------------------------------------------- migration 016

def test_migration_016_upgrades_is_idempotent_under_empty_search_path_and_enforces_indexes(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version <= "015":
            (tmp_path / path.name).write_text(path.read_text())
    assert migrate(url, directory=tmp_path, out=io.StringIO())[-1] == "015"

    applied = migrate(url, out=io.StringIO())
    assert "016" in applied

    # Re-running 016 under search_path = '' must be completely harmless.
    sql_016 = dict(migrations())["016"].read_text()
    _exec(url, "SET LOCAL search_path = '';\n" + sql_016)

    # Seed task & completion to test constraints on dokim_checks.
    tid = _exec(url, "INSERT INTO public.tasks (title, category) VALUES ('Gym', 'physical') RETURNING id")[0][0]
    cid = _exec(url, "INSERT INTO public.task_completions (task_id, points) VALUES (%s, 10) RETURNING id", (tid,))[0][0]

    # Invalid status rejected.
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.dokim_checks (task_id, completion_id, window_start, window_end, status) "
            "VALUES (%s, %s, NOW(), NOW(), 'bogus')",
            (tid, cid),
        )

    # Partial unique index prevents duplicate pending checks for the same (owner_id, completion_id).
    _exec(
        url,
        "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, provider_id, window_start, window_end, status) "
        "VALUES (1, %s, %s, 'whoop', NOW(), NOW(), 'pending')",
        (tid, cid),
    )
    with pytest.raises(psycopg2.errors.UniqueViolation):
        _exec(
            url,
            "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, provider_id, window_start, window_end, status) "
            "VALUES (1, %s, %s, 'whoop', NOW(), NOW(), 'pending')",
            (tid, cid),
        )

    # Once verified/expired, another historical row is allowed; and non-plugin provider_id works (no FK).
    _exec(url, "UPDATE public.dokim_checks SET status = 'expired' WHERE completion_id = %s", (cid,))
    _exec(
        url,
        "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, provider_id, window_start, window_end, status) "
        "VALUES (1, %s, %s, 'git_ship', NOW(), NOW(), 'pending')",
        (tid, cid),
    )


# ---------------------------------------------------------------- rule validation

def test_validate_verification_rule_and_task_verification():
    gym = dokim_rules.validate_verification_rule(dokim_rules.GYM_VERIFICATION_RULE)
    assert gym["match"] == "any" and len(gym["clauses"]) == 2
    assert gym["auto_complete"] is True

    # Combined policy + automated + legacy keys
    spec = dokim_rules.validate_task_verification({
        "accept": ["owner", "agent", "verifier"],
        "agent": {"sources": ["whoop", "apple_health"], "min_duration": 20},
        "confirm_above_quality": 4,
        "automated": gym,
    })
    assert spec["confirm_above_quality"] == 4 and "automated" in spec

    # "rules" alias normalizes to "automated"
    aliased = dokim_rules.validate_task_verification({"rules": gym})
    assert "automated" in aliased

    # Legacy verifier spec remains valid
    legacy = dokim_rules.validate_task_verification({"verifier": "whoop_workout"})
    assert legacy == {"verifier": "whoop_workout"}

    # Invalid specs rejected cleanly
    for bad_rule in (
        "not-a-dict",
        {"match": "xor", "clauses": [{"signal": "workout"}]},
        {"clauses": []},
        {"clauses": [{"signal": "workout", "predicates": [{"field": "duration_min", "op": "~=", "value": 10}]}]},
        {"clauses": [{"signal": "workout", "predicates": [{"field": "duration_min", "op": ">=", "value": "twenty"}]}]},
        {"clauses": [{"signal": "workout", "predicates": [{"field": "sport", "op": "in", "value": "running"}]}]},
        {"clauses": [{"signal": "workout", "quality_from": 9}]},
        {"window_hours": 0, "clauses": [{"signal": "workout"}]},
    ):
        with pytest.raises(ValueError):
            dokim_rules.validate_verification_rule(bad_rule)

    for bad_spec in (
        {"unknown_key": 1},
        {"accept": ["hacker"]},
        {"confirm_above_quality": 6},
        {"automated": gym, "rules": gym},
    ):
        with pytest.raises(ValueError):
            dokim_rules.validate_task_verification(bad_spec)


# ---------------------------------------------------------------- predicate & rule evaluation

def test_evaluate_rule_operators_any_all_and_quality_bands():
    now = datetime(2026, 7, 29, 14, 0, tzinfo=timezone.utc)
    workout_short = SignalRecord(
        provider_id="whoop",
        signal_type="workout",
        external_id="w-short",
        observed_at=now,
        metrics={"duration_min": 12, "strain": 4.2, "sport": "stretching"},
    )
    workout_good = SignalRecord(
        provider_id="whoop",
        signal_type="workout",
        external_id="w-good",
        observed_at=now,
        metrics={"duration_min": 45, "strain": 11.5, "sport": "weightlifting", "nested": {"zone": 4}},
    )
    daily_hr = SignalRecord(
        provider_id="whoop",
        signal_type="daily_hr",
        external_id="c-1",
        observed_at=now,
        metrics={"hr_delta_bpm": 58, "strain": 10.2, "max_hr_bpm": 172},
    )

    # Gym preset matches workout
    res = dokim_rules.evaluate_rule(dokim_rules.GYM_VERIFICATION_RULE, [workout_short, workout_good])
    assert res.matched is True
    assert res.quality == 5
    assert res.provider_id == "whoop"
    assert res.evidence["external_id"] == "w-good"

    # Gym preset falls back to daily_hr when no qualifying workout exists
    res_hr = dokim_rules.evaluate_rule(dokim_rules.GYM_VERIFICATION_RULE, [workout_short, daily_hr])
    assert res_hr.matched is True
    assert res_hr.quality == 4
    assert res_hr.evidence["external_id"] == "c-1"
    assert "hr_delta_bpm" in res_hr.rationale

    # All operators including dotted paths, in, exists, !=, ==, <, <=
    all_rule = {
        "match": "all",
        "clauses": [
            {
                "provider": ["whoop", "apple_health"],
                "signal": "workout",
                "predicates": [
                    {"field": "duration_min", "op": ">", "value": 20},
                    {"field": "duration_min", "op": "<=", "value": 60},
                    {"field": "sport", "op": "in", "value": ["weightlifting", "running"]},
                    {"field": "sport", "op": "!=", "value": "walking"},
                    {"field": "nested.zone", "op": "==", "value": 4},
                    {"field": "strain", "op": "exists", "value": True},
                    {"field": "missing_field", "op": "exists", "value": False},
                ],
                "quality_from": 4,
            },
            {
                "provider": "*",
                "signal": "daily_hr",
                "predicates": [{"field": "hr_delta_bpm", "op": "<", "value": 100}],
                "quality_from": 5,
            },
        ],
    }
    res_all = dokim_rules.evaluate_rule(all_rule, [workout_good, daily_hr])
    assert res_all.matched is True
    assert res_all.quality == 5
    assert len(res_all.matched_signals) == 2

    # Missing second clause fails match="all"
    res_miss = dokim_rules.evaluate_rule(all_rule, [workout_good])
    assert res_miss.matched is False


# ---------------------------------------------------------------- subtree ancestry & precedence

def test_rule_resolution_precedence_task_over_specific_subtree_over_broad_subtree(clean_db):
    # Create Soul Tree tags: Physical -> Movement -> Strength
    move_id = clean_db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Movement', 'physical') RETURNING id"
    )[0]["id"]
    strength_id = clean_db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id) VALUES ('Strength', 'physical', %s) RETURNING id",
        (move_id,),
    )[0]["id"]

    tid = clean_db.query(
        "INSERT INTO public.tasks (title, category, is_active) VALUES ('Squat session', 'physical', true) RETURNING id"
    )[0]["id"]
    clean_db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (tid, strength_id))

    rule_physical = {
        "match": "any",
        "clauses": [{"provider": "whoop", "signal": "daily_hr", "predicates": [{"field": "strain", "op": ">=", "value": 6}]}],
    }
    rule_movement = dokim_rules.GYM_VERIFICATION_RULE
    rule_strength = {
        "match": "any",
        "clauses": [{"provider": "whoop", "signal": "workout", "predicates": [{"field": "duration_min", "op": ">=", "value": 30}]}],
    }

    dokim.upsert_subtree_rule(1, subtree_slug="physical", name="phys-default", rule=rule_physical, priority=10)
    dokim.upsert_subtree_rule(1, subtree_slug="physical/movement", name="move-default", rule=rule_movement, priority=50)
    r_str = dokim.upsert_subtree_rule(
        1, subtree_slug="physical/movement/strength", name="str-default", rule=rule_strength, priority=100
    )

    task = clean_db.query("SELECT * FROM public.tasks WHERE id = %s", (tid,))[0]
    with clean_db.cursor() as cur:
        ancestry = dokim_rules.task_subtree_ancestry(cur, task)
        assert ancestry == ["physical/movement/strength", "physical/movement", "physical"]

        # Most-specific subtree wins even if broader subtree has lower priority number
        resolved = dokim_rules.resolve_task_rule(cur, task, 1)
        assert resolved is not None and resolved.source == "subtree"
        assert resolved.subtree_slug == "physical/movement/strength" and resolved.rule_name == "str-default"

        # Disable strength rule -> falls back to physical/movement
        dokim.upsert_subtree_rule(
            1, subtree_slug="physical/movement/strength", name="str-default", rule=rule_strength, enabled=False, cursor=cur
        )
        resolved2 = dokim_rules.resolve_task_rule(cur, task, 1)
        assert resolved2.subtree_slug == "physical/movement" and resolved2.rule_name == "move-default"

        # Task-level legacy verifier overrides subtree rules
        task_legacy = {**task, "verification": {"verifier": "whoop_workout"}}
        resolved3 = dokim_rules.resolve_task_rule(cur, task_legacy, 1)
        assert resolved3.source == "task_legacy" and resolved3.legacy_verifier == "whoop_workout"

        # Task-level declarative rule overrides subtree rules
        task_decl = {**task, "verification": {"automated": rule_physical}}
        resolved4 = dokim_rules.resolve_task_rule(cur, task_decl, 1)
        assert resolved4.source == "task" and resolved4.rule["clauses"][0]["signal"] == "daily_hr"

    assert dokim.delete_subtree_rule(1, r_str["id"]) is True


# ---------------------------------------------------------------- signal adapter recovery join

def test_signal_adapter_derives_hr_delta_bpm_from_same_day_recovery_and_filters_disabled_plugins(clean_db):
    # Enable & register whoop; add a disabled plugin to ensure it is ignored.
    clean_db.query(
        "INSERT INTO public.plugin_configs (owner_id, plugin_id, enabled, dokim_registered, atma_compat) "
        "VALUES (1, 'whoop', true, true, '{\"compatible\": true, \"signal_types\": [\"workout\", \"daily_hr\", \"recovery\"]}'::jsonb), "
        "       (1, 'apple_health', false, true, '{\"compatible\": true}'::jsonb)"
    )
    # Insert a daily_hr record WITHOUT hr_delta_bpm or resting_hr_bpm, plus matching recovery record.
    clean_db.query(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, raw, content_hash)
           VALUES
               (1, 'whoop', 'cycles', 'cycle:900', 'daily_hr', '2026-07-29T05:00:00Z',
                '{"cycle_id": 900, "max_hr_bpm": 170, "strain": 10.5}'::jsonb, '{}'::jsonb, 'sha256:c900'),
               (1, 'whoop', 'recovery', 'recovery:900', 'recovery', '2026-07-29T06:00:00Z',
                '{"cycle_id": 900, "resting_hr_bpm": 52, "recovery_score": 84}'::jsonb, '{}'::jsonb, 'sha256:r900'),
               (1, 'apple_health', 'workouts', 'ah:disabled', 'workout', '2026-07-29T12:00:00Z',
                '{"duration_min": 45}'::jsonb, '{}'::jsonb, 'sha256:ah1')"""
    )

    signals = dokim_signals.fetch_signals(
        1,
        datetime(2026, 7, 29, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 7, 30, 0, 0, tzinfo=timezone.utc),
    )
    providers_seen = {s.provider_id for s in signals}
    assert providers_seen == {"whoop"}  # disabled apple_health excluded

    hr_sig = next(s for s in signals if s.signal_type == "daily_hr")
    assert hr_sig.metrics["resting_hr_bpm"] == 52.0
    assert hr_sig.metrics["hr_delta_bpm"] == 118.0  # 170 - 52 derived from recovery

    # Provider discovery returns enabled+registered plugin + built-in verifiers (no duplicate table).
    providers = dokim.list_providers(owner_id=1)
    by_id = {p["provider_id"]: p for p in providers}
    assert "whoop" in by_id and by_id["whoop"]["kind"] == "plugin"
    assert "apple_health" not in by_id
    assert "whoop_workout" in by_id and by_id["whoop_workout"]["kind"] == "builtin_verifier"

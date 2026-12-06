"""Tests for OMNI-143: migration 019, cross-provider entity resolution, precedence, and observability."""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest
from fastapi.testclient import TestClient
from psycopg2.extras import Json, RealDictCursor

from migrate import migrate, migrations
from utils import dokim, dokim_precedence, dokim_rules, dokim_runner, dokim_signals
from utils.db import Database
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


def _seed_plugin(url, plugin_id: str, *, signal_types=("workout", "daily_hr")):
    _exec(
        url,
        """INSERT INTO public.plugin_configs (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat)
           VALUES (1, %s, TRUE, 'atma', TRUE, %s)
           ON CONFLICT (owner_id, plugin_id) DO UPDATE SET enabled = TRUE, dokim_registered = TRUE""",
        (plugin_id, Json({"signal_types": list(signal_types), "suggested_subtrees": ["physical/movement"]})),
    )


def _seed_record(
    url,
    plugin_id: str,
    external_id: str,
    record_type: str,
    observed_at: datetime,
    normalized: dict,
    *,
    ended_at: datetime | None = None,
    entity_group_key: str | None = None,
):
    _exec(
        url,
        """INSERT INTO public.plugin_records
           (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized, content_hash, entity_group_key)
           VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            plugin_id,
            record_type + "s",
            external_id,
            record_type,
            observed_at,
            ended_at,
            Json(normalized),
            f"sha256:{plugin_id}-{external_id}",
            entity_group_key,
        ),
    )


def _seed_tag(url, name: str, *, category: str = "physical", parent_tag_id: int | None = None) -> int:
    rows = _exec(
        url,
        """INSERT INTO public.tags (name, category, parent_tag_id)
           VALUES (%s, %s, %s)
           RETURNING id""",
        (name, category, parent_tag_id),
    )
    return rows[0][0]


# ---------------------------------------------------------------- migration 019

def test_migration_019_idempotent_and_constraints(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version <= "017":
            (tmp_path / path.name).write_text(path.read_text())
    assert migrate(url, directory=tmp_path, out=io.StringIO())[-1] == "017"

    applied = migrate(url, out=io.StringIO())
    assert "019" in applied

    sql_019 = dict(migrations())["019"].read_text()
    _exec(url, "SET LOCAL search_path = '';\n" + sql_019)

    # Empty providers array rejected.
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.dokim_provider_precedence (owner_id, subtree_slug, record_type, providers) "
            "VALUES (1, '*', '*', ARRAY[]::text[])",
        )

    # Invalid mode rejected.
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.dokim_provider_precedence (owner_id, subtree_slug, record_type, providers, mode) "
            "VALUES (1, '*', '*', ARRAY['whoop'], 'bogus')",
        )

    # Unique (owner_id, subtree_slug, record_type) enforced.
    _exec(
        url,
        "INSERT INTO public.dokim_provider_precedence (owner_id, subtree_slug, record_type, providers) "
        "VALUES (1, 'physical', 'workout', ARRAY['whoop', 'apple_health'])",
    )
    with pytest.raises(psycopg2.errors.UniqueViolation):
        _exec(
            url,
            "INSERT INTO public.dokim_provider_precedence (owner_id, subtree_slug, record_type, providers) "
            "VALUES (1, 'physical', 'workout', ARRAY['apple_health', 'whoop'])",
        )

    # plugin_records.entity_group_key exists.
    cols = _exec(
        url,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'plugin_records' AND column_name = 'entity_group_key'",
    )
    assert cols == [("entity_group_key",)]


# ---------------------------------------------------------------- entity resolution

def test_entity_resolution_matches_same_workout_across_providers():
    t0 = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    whoop_run = SignalRecord(
        provider_id="whoop",
        signal_type="workout",
        external_id="w-1",
        observed_at=t0,
        metrics={"sport": "running", "duration_min": 42.0, "strain": 13.4},
    )
    apple_run = SignalRecord(
        provider_id="apple_health",
        signal_type="workout",
        external_id="a-1",
        observed_at=t0 + timedelta(minutes=3),
        metrics={"sport": "run", "duration_min": 44.0, "avg_hr_bpm": 152},
    )
    apple_cycle_later = SignalRecord(
        provider_id="apple_health",
        signal_type="workout",
        external_id="a-2",
        observed_at=t0 + timedelta(minutes=2),
        metrics={"sport": "cycling", "duration_min": 45.0},
    )

    groups = dokim_signals.resolve_signal_groups([whoop_run, apple_run, apple_cycle_later])
    assert len(groups) == 2
    run_group = next(g for g in groups if len(g) == 2)
    assert {s.provider_id for s in run_group} == {"whoop", "apple_health"}
    assert whoop_run.entity_group_key is not None
    assert whoop_run.entity_group_key == apple_run.entity_group_key


def test_entity_resolution_groups_daily_hr_by_utc_date():
    d1 = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
    d2 = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    s1 = SignalRecord("whoop", "daily_hr", "w-d1", d1, metrics={"strain": 12.0})
    s2 = SignalRecord("apple_health", "daily_hr", "a-d1", d1 + timedelta(hours=10), metrics={"elevated_minutes": 40})
    s3 = SignalRecord("apple_health", "daily_hr", "a-d2", d2, metrics={"elevated_minutes": 30})

    groups = dokim_signals.resolve_signal_groups([s1, s2, s3])
    assert len(groups) == 2
    assert any({s.provider_id for s in g} == {"whoop", "apple_health"} for g in groups)


# ---------------------------------------------------------------- precedence resolution & modes

def test_precedence_resolution_hierarchy_task_subtree_default(make_database, monkeypatch):
    url = make_database()
    migrate(url, out=io.StringIO())
    test_db = Database(url)
    monkeypatch.setattr(dokim_precedence, "default_db", test_db)

    move_tag_id = _seed_tag(url, "Movement", category="physical")

    tid = _exec(url, "INSERT INTO public.tasks (title, category) VALUES ('Morning Run', 'physical') RETURNING id")[0][0]
    _exec(url, "INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (tid, move_tag_id))

    # Global default: apple_health > whoop
    dokim_precedence.upsert_provider_precedence(1, subtree_slug="*", record_type="*", providers=["apple_health", "whoop"])
    # Parent subtree physical: whoop > apple_health for *
    dokim_precedence.upsert_provider_precedence(1, subtree_slug="physical", record_type="*", providers=["whoop", "apple_health"])
    # Specific subtree physical/movement for workout: apple_health > whoop
    dokim_precedence.upsert_provider_precedence(1, subtree_slug="physical/movement", record_type="workout", providers=["apple_health", "whoop"])

    con = psycopg2.connect(url)
    try:
        with con.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, category, verification FROM public.tasks WHERE id = %s", (tid,))
            task = dict(cur.fetchone())

            # workout resolves to physical/movement (exact record_type) -> apple_health > whoop
            p_workout = dokim_precedence.resolve_precedence_for_task(cur, task, 1, record_type="workout")
            assert p_workout is not None
            assert p_workout.providers == ["apple_health", "whoop"]
            assert p_workout.source == "subtree"
            assert p_workout.subtree_slug == "physical/movement"

            # daily_hr falls back to physical -> whoop > apple_health
            p_hr = dokim_precedence.resolve_precedence_for_task(cur, task, 1, record_type="daily_hr")
            assert p_hr is not None
            assert p_hr.providers == ["whoop", "apple_health"]
            assert p_hr.subtree_slug == "physical"

            # Task-level override beats everything
            task["verification"] = {"provider_precedence": {"providers": ["whoop", "apple_health"], "mode": "strict"}}
            p_task = dokim_precedence.resolve_precedence_for_task(cur, task, 1, record_type="workout")
            assert p_task is not None
            assert p_task.source == "task"
            assert p_task.mode == "strict"
            assert p_task.providers == ["whoop", "apple_health"]
    finally:
        con.close()


def test_apply_precedence_fallback_vs_strict():
    t0 = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    whoop_sig = SignalRecord("whoop", "workout", "w-1", t0, metrics={"sport": "running", "duration_min": 30})
    apple_sig = SignalRecord("apple_health", "workout", "a-1", t0 + timedelta(minutes=1), metrics={"sport": "running", "duration_min": 31})
    apple_only = SignalRecord("apple_health", "workout", "a-2", t0 + timedelta(hours=5), metrics={"sport": "yoga", "duration_min": 45})

    prec_fallback = dokim_precedence.ResolvedPrecedence(providers=["whoop", "apple_health"], mode="fallback")
    kept_fb, stats_fb = dokim_signals.apply_provider_precedence([whoop_sig, apple_sig, apple_only], prec_fallback)
    assert stats_fb["groups_count"] == 2
    assert stats_fb["deduped_count"] == 1
    assert [(s.provider_id, s.external_id) for s in kept_fb] == [("whoop", "w-1"), ("apple_health", "a-2")]

    prec_strict = dokim_precedence.ResolvedPrecedence(providers=["whoop", "apple_health"], mode="strict")
    kept_st, stats_st = dokim_signals.apply_provider_precedence([whoop_sig, apple_sig, apple_only], prec_strict)
    assert stats_st["deduped_count"] == 2
    assert [(s.provider_id, s.external_id) for s in kept_st] == [("whoop", "w-1")]


# ---------------------------------------------------------------- E2E runner + CLI/API observability

def test_runner_verifies_against_precedence_winner_and_observability(make_database, monkeypatch):
    url = make_database()
    migrate(url, out=io.StringIO())
    test_db = Database(url)
    monkeypatch.setattr(dokim, "db", test_db)
    monkeypatch.setattr(dokim_precedence, "default_db", test_db)
    monkeypatch.setattr(dokim_signals, "default_db", test_db)
    monkeypatch.setattr(dokim_runner, "default_db", test_db)
    monkeypatch.setenv("ATMA_DATABASE_URL", url)

    _seed_plugin(url, "whoop")
    _seed_plugin(url, "apple_health")
    move_tag_id = _seed_tag(url, "Movement", category="physical")

    rule = dokim_rules.gym_verification_rule(providers=None, auto_complete=False)
    dokim.upsert_subtree_rule(1, subtree_slug="physical/movement", name="gym", rule=rule)
    # Prefer apple_health over whoop for physical/movement workouts
    dokim_precedence.upsert_provider_precedence(
        1,
        subtree_slug="physical/movement",
        record_type="workout",
        providers=["apple_health", "whoop"],
        mode="fallback",
    )

    tid = _exec(url, "INSERT INTO public.tasks (title, category) VALUES ('Gym Session', 'physical') RETURNING id")[0][0]
    _exec(url, "INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)", (tid, move_tag_id))
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    cid = _exec(
        url,
        "INSERT INTO public.task_completions (task_id, completed_at, points, credit_state, source) "
        "VALUES (%s, %s, 10, 'unverified', 'human') RETURNING id",
        (tid, now),
    )[0][0]
    _exec(
        url,
        "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, window_start, window_end, status) "
        "VALUES (1, %s, %s, %s, %s, 'pending')",
        (tid, cid, now - timedelta(hours=12), now + timedelta(hours=1)),
    )

    # Seed overlapping workout from BOTH whoop (higher strain) and apple_health (precedence winner)
    _seed_record(
        url,
        "whoop",
        "whoop-w1",
        "workout",
        now - timedelta(hours=2),
        {"sport": "running", "duration_min": 40, "strain": 14.5},
    )
    _seed_record(
        url,
        "apple_health",
        "apple-w1",
        "workout",
        now - timedelta(hours=2) + timedelta(minutes=2),
        {"sport": "run", "duration_min": 41, "strain": 8.0},
    )

    # Checks list shows effective precedence even before running
    pending_checks = dokim.list_checks(owner_id=1, task_id=tid)
    assert len(pending_checks) == 1
    assert pending_checks[0]["precedence"]["workout"]["providers"] == ["apple_health", "whoop"]

    summary = dokim_runner.run_dokim_checks(owner_id=1, task_id=tid, now=now, proactive=False, force_due=True)
    assert summary["verified"] == 1
    assert summary["results"][0]["provider_id"] == "apple_health"

    # Providers list exposes precedence metadata
    providers = {p["provider_id"]: p for p in dokim.list_providers(owner_id=1)}
    assert providers["apple_health"]["precedence"]["best_rank"] == 1
    assert providers["whoop"]["precedence"]["best_rank"] == 2

    # FastAPI endpoints expose precedence
    import main as main_module

    monkeypatch.setattr(main_module, "db", test_db)

    client = TestClient(main_module.app)
    resp_prov = client.get("/api/dokim/providers")
    assert resp_prov.status_code == 200
    prov_by_id = {p["provider_id"]: p for p in resp_prov.json()}
    assert prov_by_id["apple_health"]["precedence"]["best_rank"] == 1

    resp_checks = client.get("/api/dokim/checks", params={"task_id": tid})
    assert resp_checks.status_code == 200
    assert resp_checks.json()[0]["precedence"]["workout"]["providers"] == ["apple_health", "whoop"]

    resp_prec = client.get("/api/dokim/precedence")
    assert resp_prec.status_code == 200
    assert len(resp_prec.json()) == 1
    assert resp_prec.json()[0]["providers"] == ["apple_health", "whoop"]

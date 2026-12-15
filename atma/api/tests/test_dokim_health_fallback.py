"""Tests for OMNI-147: plugin health propagation, degraded Dokim flagging, and automatic fallback."""
from __future__ import annotations

import io
import json
import subprocess
from datetime import datetime, timedelta, timezone

import psycopg2
from psycopg2.extras import Json

from migrate import migrate
from utils import dokim, dokim_precedence, dokim_rules, dokim_runner, dokim_signals, plugins
from utils.db import Database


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


def _seed_plugin(
    url,
    plugin_id: str,
    *,
    health_status: str | None = "ok",
    health_detail: str | None = None,
):
    _exec(
        url,
        """INSERT INTO public.plugin_configs
           (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, last_health_status, last_health_detail)
           VALUES (1, %s, TRUE, 'omni', TRUE, %s, %s, %s)
           ON CONFLICT (owner_id, plugin_id) DO UPDATE SET
             enabled = TRUE,
             dokim_registered = TRUE,
             last_health_status = EXCLUDED.last_health_status,
             last_health_detail = EXCLUDED.last_health_detail""",
        (
            plugin_id,
            Json({"signal_types": ["workout", "daily_hr"], "suggested_subtrees": ["physical/movement"]}),
            health_status,
            health_detail,
        ),
    )


def _seed_workout(url, plugin_id: str, external_id: str, observed_at: datetime, *, duration_min: float = 35):
    _exec(
        url,
        """INSERT INTO public.plugin_records
           (owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, content_hash)
           VALUES (1, %s, 'workouts', %s, 'workout', %s, %s, %s)""",
        (
            plugin_id,
            external_id,
            observed_at,
            Json({"sport": "running", "duration_min": duration_min, "strain": 10.5}),
            f"sha256:{plugin_id}-{external_id}",
        ),
    )


def test_health_classification_and_provider_observability(make_database, monkeypatch):
    url = make_database()
    migrate(url, out=io.StringIO())
    test_db = Database(url)
    monkeypatch.setattr(dokim, "db", test_db)
    monkeypatch.setattr(dokim_signals, "default_db", test_db)
    monkeypatch.setattr(dokim_precedence, "default_db", test_db)
    monkeypatch.setattr(plugins, "default_db", test_db)

    assert dokim_signals.classify_health_state("ok") == "healthy"
    assert dokim_signals.classify_health_state(None) == "healthy"
    assert dokim_signals.classify_health_state("auth_expired") == "non_functional"
    assert dokim_signals.classify_health_state("auth_missing") == "non_functional"
    assert dokim_signals.classify_health_state("not_configured") == "non_functional"
    assert dokim_signals.classify_health_state("unreachable") == "degraded"
    assert dokim_signals.classify_health_state("rate_limited") == "degraded"

    _seed_plugin(url, "whoop", health_status="ok")
    _seed_plugin(url, "apple_health", health_status="ok")

    # Report degraded health from Core propagation
    rep = plugins.report_plugin_health(
        "whoop",
        status="auth_expired",
        detail="WHOOP refresh token expired",
        owner_id=1,
        database=test_db,
    )
    assert rep["ok"] is False
    assert rep["status"] == "auth_expired"

    provs = {p["provider_id"]: p for p in dokim.list_providers(owner_id=1)}
    assert provs["whoop"]["health_state"] == "non_functional"
    assert provs["whoop"]["healthy"] is False
    assert provs["whoop"]["last_health_detail"] == "WHOOP refresh token expired"
    assert provs["apple_health"]["health_state"] == "healthy"
    assert provs["apple_health"]["healthy"] is True


def test_unhealthy_primary_flags_non_functional_when_no_fallback(make_database, monkeypatch):
    url = make_database()
    migrate(url, out=io.StringIO())
    test_db = Database(url)
    monkeypatch.setattr(dokim, "db", test_db)
    monkeypatch.setattr(dokim_signals, "default_db", test_db)
    monkeypatch.setattr(dokim_precedence, "default_db", test_db)
    monkeypatch.setattr(dokim_runner, "default_db", test_db)

    _seed_plugin(url, "whoop", health_status="auth_expired", health_detail="OAuth token expired")

    rule = dokim_rules.gym_verification_rule(providers=("whoop",), auto_complete=False)
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    tid = _exec(
        url,
        "INSERT INTO public.tasks (title, category, verification) VALUES ('Gym', 'physical', %s) RETURNING id",
        (Json({"automated": rule}),),
    )[0][0]
    cid = _exec(
        url,
        "INSERT INTO public.task_completions (task_id, completed_at, points, credit_state, source) "
        "VALUES (%s, %s, 10, 'unverified', 'human') RETURNING id",
        (tid, now),
    )[0][0]
    _exec(
        url,
        "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, provider_id, window_start, window_end, status) "
        "VALUES (1, %s, %s, 'whoop', %s, %s, 'pending')",
        (tid, cid, now - timedelta(hours=12), now + timedelta(hours=1)),
    )

    summary = dokim_runner.run_dokim_checks(owner_id=1, task_id=tid, now=now, proactive=False, force_due=True)
    assert summary["degraded"] == 1
    assert summary["verified"] == 0
    assert summary["results"][0]["health_state"] == "non_functional"
    assert "non_functional: missing source data from whoop (auth_expired)" in summary["results"][0]["detail"]

    checks = dokim.list_checks(owner_id=1, task_id=tid)
    assert checks[0]["health_state"] == "non_functional"
    assert checks[0]["degraded_providers"][0]["provider_id"] == "whoop"
    assert "missing source data" in checks[0]["last_error"]


def test_unhealthy_primary_runs_precedence_fallback_provider(make_database, monkeypatch):
    url = make_database()
    migrate(url, out=io.StringIO())
    test_db = Database(url)
    monkeypatch.setattr(dokim, "db", test_db)
    monkeypatch.setattr(dokim_signals, "default_db", test_db)
    monkeypatch.setattr(dokim_precedence, "default_db", test_db)
    monkeypatch.setattr(dokim_runner, "default_db", test_db)

    _seed_plugin(url, "whoop", health_status="auth_expired", health_detail="Refresh failed")
    _seed_plugin(url, "apple_health", health_status="ok")

    # Precedence: whoop primary, apple_health backup
    dokim_precedence.upsert_provider_precedence(
        1,
        subtree_slug="*",
        record_type="workout",
        providers=["whoop", "apple_health"],
        mode="fallback",
    )

    # Task explicitly asks for whoop, but whoop is non_functional and apple_health has the workout!
    rule = dokim_rules.gym_verification_rule(providers=("whoop",), auto_complete=False)
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    tid = _exec(
        url,
        "INSERT INTO public.tasks (title, category, verification) VALUES ('Run', 'physical', %s) RETURNING id",
        (Json({"automated": rule}),),
    )[0][0]
    cid = _exec(
        url,
        "INSERT INTO public.task_completions (task_id, completed_at, points, credit_state, source) "
        "VALUES (%s, %s, 10, 'unverified', 'human') RETURNING id",
        (tid, now),
    )[0][0]
    _exec(
        url,
        "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, provider_id, window_start, window_end, status) "
        "VALUES (1, %s, %s, 'whoop', %s, %s, 'pending')",
        (tid, cid, now - timedelta(hours=12), now + timedelta(hours=1)),
    )
    _seed_workout(url, "apple_health", "ah-1", now - timedelta(hours=2))

    summary = dokim_runner.run_dokim_checks(owner_id=1, task_id=tid, now=now, proactive=False, force_due=True)
    assert summary["verified"] == 1
    assert summary["degraded"] == 1
    res = summary["results"][0]
    assert res["provider_id"] == "apple_health"
    assert res["used_fallback"] is True
    assert res["health_state"] == "non_functional"
    assert "fallback:" in res["detail"]

    checks = dokim.list_checks(owner_id=1, task_id=tid)
    assert checks[0]["status"] == "verified"
    assert checks[0]["provider_id"] == "apple_health"
    assert checks[0]["used_fallback"] is True
    assert checks[0]["health_state"] == "non_functional"


def test_unhealthy_primary_runs_explicit_fallback_rule(make_database, monkeypatch):
    url = make_database()
    migrate(url, out=io.StringIO())
    test_db = Database(url)
    monkeypatch.setattr(dokim, "db", test_db)
    monkeypatch.setattr(dokim_signals, "default_db", test_db)
    monkeypatch.setattr(dokim_precedence, "default_db", test_db)
    monkeypatch.setattr(dokim_runner, "default_db", test_db)

    _seed_plugin(url, "whoop", health_status="rate_limited", health_detail="429 Too Many Requests")
    _seed_plugin(url, "apple_health", health_status="ok")

    rule = dokim_rules.gym_verification_rule(providers=("whoop",), auto_complete=False)
    rule["fallback"] = dokim_rules.gym_verification_rule(
        providers=("apple_health",),
        min_workout_minutes=15,
        auto_complete=False,
    )

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    tid = _exec(
        url,
        "INSERT INTO public.tasks (title, category, verification) VALUES ('Cardio', 'physical', %s) RETURNING id",
        (Json({"automated": rule}),),
    )[0][0]
    cid = _exec(
        url,
        "INSERT INTO public.task_completions (task_id, completed_at, points, credit_state, source) "
        "VALUES (%s, %s, 10, 'unverified', 'human') RETURNING id",
        (tid, now),
    )[0][0]
    _exec(
        url,
        "INSERT INTO public.dokim_checks (owner_id, task_id, completion_id, provider_id, window_start, window_end, status) "
        "VALUES (1, %s, %s, 'whoop', %s, %s, 'pending')",
        (tid, cid, now - timedelta(hours=12), now + timedelta(hours=1)),
    )
    _seed_workout(url, "apple_health", "ah-2", now - timedelta(hours=1), duration_min=20)

    summary = dokim_runner.run_dokim_checks(owner_id=1, task_id=tid, now=now, proactive=False, force_due=True)
    assert summary["verified"] == 1
    assert summary["degraded"] == 1
    assert summary["results"][0]["health_state"] == "degraded"
    assert summary["results"][0]["used_fallback"] is True
    assert summary["results"][0]["provider_id"] == "apple_health"


def test_core_health_propagates_to_atma_command(monkeypatch, tmp_path):
    """Verify PluginManager.health() invokes `atma plugin health-report` for atma-compatible plugins."""
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    for p in (str(repo_root / "core"), str(repo_root / "lib" / "src")):
        if p not in sys.path:
            sys.path.insert(0, p)

    from omni_core.plugins import PluginManager
    from omnikit.plugins.contract import HealthResult

    calls = []

    def fake_runner(cmd, stdin_text, cwd, timeout):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

    mgr = PluginManager(
        dsn_url="postgresql://unused",
        env={},
        repo_root=repo_root,
        command_runner=fake_runner,
    )
    monkeypatch.setattr(mgr, "_load_db_config", lambda pid: None)
    monkeypatch.setattr(mgr, "_upsert_config", lambda *a, **kw: None)
    monkeypatch.setattr(mgr, "_query", lambda *a, **kw: [])

    fake_plugin = mgr._resolve_plugin("whoop")
    monkeypatch.setattr(
        fake_plugin,
        "health_check",
        lambda cfg, env: HealthResult(ok=False, status="auth_expired", detail="token expired"),
    )

    res = mgr.health("whoop")
    assert res.status == "auth_expired"
    assert any("health-report" in c and "--provider" in c and "whoop" in c and "auth_expired" in c for c in calls)

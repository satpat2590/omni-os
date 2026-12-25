"""Tests for Dokim check queueing, corroboration, double-claim guard, expiry, idempotency, and proactive sweep."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from zoneinfo import ZoneInfo

import psycopg2
import pytest

from utils.dharma import complete_task_record
from utils import dokim, dokim_rules, dokim_runner, governance
from utils.data import CompletionData, TaskCreate
from utils.routines import Routine


def _enable_whoop(db):
    db.query(
        """INSERT INTO public.plugin_configs (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
           VALUES (1, 'whoop', true, 'atma', true,
                   '{"compatible": true, "dokim_sources": ["whoop"], "signal_types": ["workout", "daily_hr", "recovery"],
                     "suggested_subtrees": ["physical", "physical/movement"]}'::jsonb,
                   ARRAY['workouts', 'cycles', 'recovery'])
           ON CONFLICT (owner_id, plugin_id) DO UPDATE SET enabled = true, dokim_registered = true"""
    )


def _insert_whoop_workout(db, ext_id, observed_at, *, duration_min=45.0, strain=11.4, sport="weightlifting"):
    db.query(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized, raw, content_hash)
           VALUES (1, 'whoop', 'workouts', %s, 'workout', %s, %s, %s::jsonb, '{}'::jsonb, %s)""",
        (
            ext_id,
            observed_at,
            observed_at + timedelta(minutes=duration_min),
            f'{{"duration_min": {duration_min}, "strain": {strain}, "sport": "{sport}", "sport_id": 45}}',
            f"sha256:{ext_id}",
        ),
    )


def _insert_whoop_daily_hr(db, ext_id, observed_at, *, max_hr=168.0, resting_hr=None, hr_delta=None, strain=10.2, cycle_id=101):
    norm = {"cycle_id": cycle_id, "max_hr_bpm": max_hr, "strain": strain}
    if resting_hr is not None:
        norm["resting_hr_bpm"] = resting_hr
    if hr_delta is not None:
        norm["hr_delta_bpm"] = hr_delta
    import json

    db.query(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, raw, content_hash)
           VALUES (1, 'whoop', 'cycles', %s, 'daily_hr', %s, %s::jsonb, '{}'::jsonb, %s)""",
        (ext_id, observed_at, json.dumps(norm), f"sha256:{ext_id}"),
    )


def _insert_whoop_recovery(db, ext_id, observed_at, *, resting_hr=54.0, cycle_id=101):
    import json

    db.query(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, normalized, raw, content_hash)
           VALUES (1, 'whoop', 'recovery', %s, 'recovery', %s, %s::jsonb, '{}'::jsonb, %s)""",
        (ext_id, observed_at, json.dumps({"cycle_id": cycle_id, "resting_hr_bpm": resting_hr}), f"sha256:{ext_id}"),
    )


def _gym_routine(db, *, verification=None, tag_movement=True):
    tag_id = None
    if tag_movement:
        rows = db.query("SELECT id FROM public.tags WHERE category='physical' AND name='Movement'")
        if rows:
            tag_id = rows[0]["id"]
        else:
            tag_id = db.query(
                "INSERT INTO public.tags (name, category) VALUES ('Movement', 'physical') RETURNING id"
            )[0]["id"]
    draft = TaskCreate(
        title="Go to the gym",
        routine=Routine(kind="weekly", count=3, timezone="UTC"),
        tag_id=tag_id,
        verification=verification,
    )
    return governance.create(draft, assigned=1, creator=1)


# ---------------------------------------------------------------- workout corroboration + no double points

def test_unverified_checkin_queues_check_and_whoop_workout_corroborates_without_double_points(clean_db):
    _enable_whoop(clean_db)
    dokim.upsert_subtree_rule(1, subtree_slug="physical/movement", name="gym-whoop", rule=dokim_rules.GYM_VERIFICATION_RULE)
    task = _gym_routine(clean_db)
    day = datetime(2026, 7, 29, 17, 0, tzinfo=timezone.utc)

    # 1. Agent/bot logs an unverified check-in (10 routine points booked once)
    res = complete_task_record(task["id"], CompletionData(notes="hit the gym"), source="mcp", at=day)
    cid = res["completion_id"]
    assert res["credit_state"] == "unverified"
    assert res["points_earned"] == 10

    # A single pending dokim_check was automatically enqueued
    checks = dokim.list_checks(owner_id=1, status="pending")
    assert len(checks) == 1
    assert checks[0]["completion_id"] == cid and checks[0]["task_id"] == task["id"]

    # 2. First Dokim run before Whoop syncs: still pending, attempts=1
    run1 = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=day + timedelta(minutes=5), proactive=False)
    assert run1["checked"] == 1 and run1["pending"] == 1 and run1["verified"] == 0
    assert dokim.list_checks(owner_id=1)[0]["attempts"] == 1

    # Capture atma_change_clock revision before corroboration
    rev_before = clean_db.query("SELECT revision FROM public.atma_change_clock")[0]["revision"]

    # 3. Whoop workout arrives; force_due post-sync sweep corroborates immediately
    _insert_whoop_workout(clean_db, "workout:gym-1", day - timedelta(hours=2), duration_min=45.0, strain=12.1)
    run2 = dokim_runner.run_dokim_checks(
        clean_db, owner_id=1, provider_id="whoop", now=day + timedelta(minutes=10), proactive=False, force_due=True
    )
    assert run2["verified"] == 1 and run2["pending"] == 0

    # Completion is now verified, points unchanged (10 — NO double award!), and invalidate_atma fired
    comp = clean_db.query("SELECT id, credit_state, points FROM public.task_completions WHERE id = %s", (cid,))[0]
    assert comp["credit_state"] == "verified"
    assert comp["points"] == 10
    rev_after = clean_db.query("SELECT revision FROM public.atma_change_clock")[0]["revision"]
    assert rev_after > rev_before

    # Immutable evidence linked & dynamic assessment recorded
    assessments = dokim.list_assessments(cid, owner_id=1)
    assert len(assessments) == 1
    assert assessments[0]["tier"] == "dynamic" and assessments[0]["verdict"] == "accepted"
    assert assessments[0]["actor"] == "dokim:whoop"
    ev_links = clean_db.query("SELECT * FROM public.completion_evidence WHERE completion_id = %s", (cid,))
    assert len(ev_links) == 1

    # 4. Re-running Dokim is completely idempotent
    run3 = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=day + timedelta(minutes=20), proactive=True)
    assert run3["verified"] == 0 and run3["proactive_completed"] == 0
    assert len(dokim.list_assessments(cid, owner_id=1)) == 1
    assert len(clean_db.query("SELECT id FROM public.task_completions WHERE task_id = %s", (task["id"],))) == 1


# ---------------------------------------------------------------- daily_hr corroboration (without workout)

def test_whoop_daily_hr_with_recovery_join_corroborates_gym_without_logged_workout(clean_db):
    _enable_whoop(clean_db)
    dokim.upsert_subtree_rule(1, subtree_slug="physical/movement", name="gym-whoop", rule=dokim_rules.GYM_VERIFICATION_RULE)
    task = _gym_routine(clean_db)
    day = datetime(2026, 7, 29, 19, 0, tzinfo=timezone.utc)

    res = complete_task_record(task["id"], CompletionData(notes="forgot to start workout on strap"), source="self_report", at=day)
    cid = res["completion_id"]

    # Insert daily_hr (without hr_delta_bpm) + same-day recovery (resting_hr=52, max_hr=168 -> delta=116 >= 35, strain=10.2 >= 8)
    _insert_whoop_daily_hr(clean_db, "cycle:hr-1", datetime(2026, 7, 29, 5, 0, tzinfo=timezone.utc), max_hr=168.0, strain=10.2, cycle_id=777)
    _insert_whoop_recovery(clean_db, "rec:hr-1", datetime(2026, 7, 29, 6, 0, tzinfo=timezone.utc), resting_hr=52.0, cycle_id=777)

    summary = dokim_runner.run_dokim_checks(clean_db, owner_id=1, provider_id="whoop", now=day + timedelta(minutes=5), proactive=False, force_due=True)
    assert summary["verified"] == 1
    comp = clean_db.query("SELECT credit_state, points FROM public.task_completions WHERE id = %s", (cid,))[0]
    assert comp["credit_state"] == "verified" and comp["points"] == 10
    assessments = dokim.list_assessments(cid, owner_id=1)
    assert "daily_hr" in assessments[0]["rationale"]
    assert "hr_delta_bpm" in assessments[0]["rationale"]


# ---------------------------------------------------------------- double-claim guard

def test_same_evidence_cannot_corroborate_two_completions_of_same_task(clean_db):
    _enable_whoop(clean_db)
    task = _gym_routine(clean_db, verification={"automated": dokim_rules.GYM_VERIFICATION_RULE})
    day = datetime(2026, 7, 29, 12, 0, tzinfo=timezone.utc)

    # Create two completions for the same task directly so we can test the double-claim guard explicitly.
    c1 = clean_db.query(
        "INSERT INTO public.task_completions (task_id, completed_at, points, credit_state, source) "
        "VALUES (%s, %s, 10, 'unverified', 'mcp') RETURNING id",
        (task["id"], day),
    )[0]["id"]
    c2 = clean_db.query(
        "INSERT INTO public.task_completions (task_id, completed_at, points, credit_state, source) "
        "VALUES (%s, %s, 10, 'unverified', 'mcp') RETURNING id",
        (task["id"], day + timedelta(minutes=5)),
    )[0]["id"]

    ev = {
        "kind": "telemetry",
        "source": "whoop",
        "external_id": "workout:single-claim",
        "summary": "Weightlifting 45 min",
        "meta": {"duration_min": 45.0, "strain": 11.0},
    }

    with clean_db.cursor() as cur:
        first = dokim.corroborate(
            cur, c1, owner_id=1, provider_id="whoop", evidence_item=ev,
            policy=dokim_rules.GYM_VERIFICATION_RULE, rationale="matched workout",
        )
        assert first["credit_state"] == "verified"

        # Re-corroborating c1 with the same evidence is idempotent
        again = dokim.corroborate(
            cur, c1, owner_id=1, provider_id="whoop", evidence_item=ev,
            policy=dokim_rules.GYM_VERIFICATION_RULE, rationale="matched workout",
        )
        assert again["already_recorded"] is True

        # Trying to claim the same evidence for c2 on the same task MUST fail
        with pytest.raises(dokim.EvidenceAlreadyClaimed):
            dokim.corroborate(
                cur, c2, owner_id=1, provider_id="whoop", evidence_item=ev,
                policy=dokim_rules.GYM_VERIFICATION_RULE, rationale="reuse attempt",
            )

    # Also verify via dokim_runner: enqueuing a check for c2 with only that claimed workout does NOT verify c2!
    _insert_whoop_workout(clean_db, "workout:single-claim", day - timedelta(hours=1), duration_min=45.0, strain=11.0)
    with clean_db.cursor() as cur:
        dokim.enqueue_check(
            cur,
            owner_id=1,
            task_id=task["id"],
            completion_id=c2,
            window_start=datetime(2026, 7, 29, 0, 0, tzinfo=timezone.utc),
            window_end=datetime(2026, 7, 30, 0, 0, tzinfo=timezone.utc),
            provider_id="whoop",
        )
    run_res = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=day + timedelta(hours=1), proactive=False, force_due=True)
    assert run_res["verified"] == 0 and run_res["pending"] == 1
    assert clean_db.query("SELECT credit_state FROM public.task_completions WHERE id = %s", (c2,))[0]["credit_state"] == "unverified"


# ---------------------------------------------------------------- lock ordering vs hard delete (OMNI-172)

def test_concurrent_completion_delete_and_corroboration_finish_consistently(clean_db, atma_db):
    """A hard completion delete and Dokim corroboration must finish without deadlocking.

    ``run_dokim_checks`` locks the completion before the check row, matching the
    ``task_completions -> dokim_checks`` ON DELETE CASCADE order. If it locked the check
    first, the delete (holding the completion while its cascade removes the check) and the
    runner (holding the check while corroborate locks the completion) would deadlock.
    """
    _enable_whoop(clean_db)
    dokim.upsert_subtree_rule(
        1, subtree_slug="physical/movement", name="gym-whoop", rule=dokim_rules.GYM_VERIFICATION_RULE
    )
    task = _gym_routine(clean_db)
    day = datetime(2026, 7, 29, 17, 0, tzinfo=timezone.utc)

    res = complete_task_record(task["id"], CompletionData(notes="hit the gym"), source="mcp", at=day)
    cid = res["completion_id"]
    assert res["credit_state"] == "unverified"
    check_id = dokim.list_checks(owner_id=1, status="pending")[0]["id"]

    _insert_whoop_workout(clean_db, "workout:lock-order", day - timedelta(hours=2), duration_min=45.0, strain=12.1)

    delete_con = psycopg2.connect(atma_db)
    try:
        with delete_con.cursor() as dcur:
            # Transaction B: hold the completion row, the hard delete's first effect.
            dcur.execute("SELECT pg_backend_pid() AS pid")
            delete_pid = dcur.fetchone()[0]
            dcur.execute("SELECT id FROM public.task_completions WHERE id = %s FOR UPDATE", (cid,))

            def _run():
                return dokim_runner.run_dokim_checks(
                    clean_db,
                    owner_id=1,
                    provider_id="whoop",
                    now=day + timedelta(minutes=10),
                    proactive=False,
                    force_due=True,
                )

            with ThreadPoolExecutor(max_workers=1) as executor:
                fut = executor.submit(_run)
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    blocked, = clean_db.query(
                        """SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                                          WHERE %s = ANY(pg_blocking_pids(pid))) AS waiting""",
                        (delete_pid,),
                    )
                    if blocked["waiting"]:
                        break
                    sleep(0.01)
                else:
                    pytest.fail("corroboration never waited for the in-flight completion deletion")

                # Now the hard delete proceeds; its cascade removes the pending check.
                dcur.execute("DELETE FROM public.task_completions WHERE id = %s", (cid,))
                delete_con.commit()

                out = fut.result(timeout=10)

        # Both finished, consistently: completion and its check are gone; the task remains.
        assert out["ok"] is True
        assert clean_db.query("SELECT id FROM public.task_completions WHERE id = %s", (cid,)) == []
        assert clean_db.query("SELECT id FROM public.dokim_checks WHERE id = %s", (check_id,)) == []
        assert clean_db.query("SELECT id FROM public.tasks WHERE id = %s", (task["id"],)) == [{"id": task["id"]}]
    finally:
        delete_con.close()


# ---------------------------------------------------------------- expiry

def test_pending_check_expires_past_grace_or_max_attempts(clean_db):
    _enable_whoop(clean_db)
    rule = {**dokim_rules.GYM_VERIFICATION_RULE, "grace_hours": 6}
    task = _gym_routine(clean_db, verification={"automated": rule})
    day = datetime(2026, 7, 29, 12, 0, tzinfo=timezone.utc)

    res = complete_task_record(task["id"], CompletionData(notes="maybe"), source="mcp", at=day)
    cid = res["completion_id"]

    # After window_end (2026-07-30 00:00Z) + grace_hours (6h) -> 2026-07-30 07:00Z -> expires
    run_exp = dokim_runner.run_dokim_checks(
        clean_db, owner_id=1, now=datetime(2026, 7, 30, 7, 0, tzinfo=timezone.utc), proactive=False, force_due=True
    )
    assert run_exp["expired"] == 1
    check = dokim.list_checks(owner_id=1)[0]
    assert check["status"] == "expired"
    assert clean_db.query("SELECT credit_state FROM public.task_completions WHERE id = %s", (cid,))[0]["credit_state"] == "unverified"


# ---------------------------------------------------------------- proactive auto-complete without duplicates

def test_proactive_sweep_auto_completes_once_and_never_duplicates(clean_db):
    _enable_whoop(clean_db)
    dokim.upsert_subtree_rule(1, subtree_slug="physical/movement", name="gym-auto", rule=dokim_rules.GYM_VERIFICATION_RULE)
    task = _gym_routine(clean_db)
    # Anchor routine created_at before test day
    day = datetime(2026, 7, 29, 16, 0, tzinfo=timezone.utc)
    clean_db.query("UPDATE public.tasks SET created_at = %s WHERE id = %s", (day - timedelta(days=7), task["id"]))
    _insert_whoop_workout(clean_db, "workout:proactive-1", day - timedelta(hours=2), duration_min=50.0, strain=13.0)

    # First proactive sweep creates 1 verified completion
    r1 = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=day, proactive=True)
    assert r1["proactive_completed"] == 1
    rows = clean_db.query("SELECT id, credit_state, source, points FROM public.task_completions WHERE task_id = %s", (task["id"],))
    assert len(rows) == 1
    assert (rows[0]["credit_state"], rows[0]["source"], rows[0]["points"]) == ("verified", "verifier", 10)

    # Second proactive sweep (even with a second workout same day) creates ZERO duplicates
    _insert_whoop_workout(clean_db, "workout:proactive-2", day - timedelta(hours=1), duration_min=35.0, strain=9.5)
    r2 = dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=day + timedelta(minutes=30), proactive=True)
    assert r2["proactive_completed"] == 0
    assert len(clean_db.query("SELECT id FROM public.task_completions WHERE task_id = %s", (task["id"],))) == 1


def test_weekly_routine_backfills_current_period_before_task_creation(clean_db):
    """A weekly routine credits one qualifying day in the current period, including days
    before the task existed. A missing sibling provider does not drop the healthy one.

    Mirrors the Dec 2026 gym week: target 6, America/New_York, task created Sunday afternoon,
    weightlifting sessions Monday through Saturday, Apple Health unset.
    """
    et = ZoneInfo("America/New_York")
    _enable_whoop(clean_db)
    rule = dokim_rules.gym_verification_rule(
        providers=("whoop", "apple_health"),
        window_hours=24,
        grace_hours=12,
        auto_complete=True,
    )
    task = governance.create(
        TaskCreate(
            title="Gym workout",
            routine=Routine(kind="weekly", count=6, timezone="America/New_York"),
            verification={"credit_mode": "verified_only", "automated": rule},
        ),
        1,
        1,
    )
    created = datetime(2026, 12, 6, 12, 28, tzinfo=et)
    clean_db.query("UPDATE public.tasks SET created_at = %s WHERE id = %s", (created, task["id"]))

    # Sunday of the previous week must stay outside this Monday-Sunday period.
    _insert_whoop_workout(clean_db, "workout:prior-sunday", datetime(2026, 11, 29, 15, 0, tzinfo=et), duration_min=90)
    durations = {
        datetime(2026, 11, 30, 15, 0, tzinfo=et): 74,
        datetime(2026, 12, 1, 15, 0, tzinfo=et): 80,
        datetime(2026, 12, 2, 15, 0, tzinfo=et): 96,
        datetime(2026, 12, 3, 15, 0, tzinfo=et): 110,
        datetime(2026, 12, 4, 15, 0, tzinfo=et): 128,
        datetime(2026, 12, 5, 15, 0, tzinfo=et): 142,
    }
    for observed, minutes in durations.items():
        _insert_whoop_workout(
            clean_db,
            f"workout:{observed.date().isoformat()}",
            observed,
            duration_min=minutes,
            sport="weightlifting",
        )
    # Sunday of this week has only a short session, which must not become a seventh credit.
    _insert_whoop_workout(
        clean_db, "workout:sunday-short", datetime(2026, 12, 6, 9, 0, tzinfo=et), duration_min=15, sport="walking"
    )

    now = datetime(2026, 12, 6, 18, 0, tzinfo=et)
    dry = dokim_runner.run_dokim_checks(
        clean_db, owner_id=1, task_id=task["id"], now=now, proactive=True, dry_run=True, force_due=True
    )
    assert dry["preflight"]["has_proactive_candidates"] is True
    assert dry["checked"] == 0
    assert dry["proactive_completed"] == 6
    assert [row["status"] for row in dry["results"]] == ["would_complete"] * 6
    assert clean_db.query("SELECT id FROM public.task_completions WHERE task_id = %s", (task["id"],)) == []

    live = dokim_runner.run_dokim_checks(
        clean_db, owner_id=1, task_id=task["id"], now=now, proactive=True, dry_run=False, force_due=True
    )
    assert live["proactive_completed"] == 6
    rows = clean_db.query(
        "SELECT completed_at, credit_state, source, points FROM public.task_completions WHERE task_id = %s ORDER BY completed_at",
        (task["id"],),
    )
    assert len(rows) == 6
    credited_days = [
        datetime.fromisoformat(row["completed_at"]).astimezone(et).date().isoformat() for row in rows
    ]
    assert credited_days == [
        "2026-11-30",
        "2026-12-01",
        "2026-12-02",
        "2026-12-03",
        "2026-12-04",
        "2026-12-05",
    ]
    assert {(row["credit_state"], row["source"], row["points"]) for row in rows} == {("verified", "verifier", 10)}

    again = dokim_runner.run_dokim_checks(
        clean_db, owner_id=1, task_id=task["id"], now=now, proactive=True, force_due=True
    )
    assert again["proactive_completed"] == 0
    assert len(clean_db.query("SELECT id FROM public.task_completions WHERE task_id = %s", (task["id"],))) == 6


def test_weekly_routine_backfill_stops_at_period_quota(clean_db):
    et = ZoneInfo("America/New_York")
    _enable_whoop(clean_db)
    task = governance.create(
        TaskCreate(
            title="Gym workout",
            routine=Routine(kind="weekly", count=2, timezone="America/New_York"),
            verification={"automated": dokim_rules.gym_verification_rule(providers=("whoop",), auto_complete=True)},
        ),
        1,
        1,
    )
    created = datetime(2026, 12, 6, 12, 28, tzinfo=et)
    clean_db.query("UPDATE public.tasks SET created_at = %s WHERE id = %s", (created, task["id"]))
    for observed in (
        datetime(2026, 11, 30, 15, 0, tzinfo=et),
        datetime(2026, 12, 1, 15, 0, tzinfo=et),
        datetime(2026, 12, 2, 15, 0, tzinfo=et),
    ):
        _insert_whoop_workout(
            clean_db,
            f"workout:quota-{observed.date().isoformat()}",
            observed,
            duration_min=40,
        )
    now = datetime(2026, 12, 6, 18, 0, tzinfo=et)
    summary = dokim_runner.run_dokim_checks(
        clean_db, owner_id=1, task_id=task["id"], now=now, proactive=True, force_due=True
    )
    assert summary["proactive_completed"] == 2
    days = [
        datetime.fromisoformat(row["completed_at"]).astimezone(et).date().isoformat()
        for row in clean_db.query(
            "SELECT completed_at FROM public.task_completions WHERE task_id = %s ORDER BY completed_at",
            (task["id"],),
        )
    ]
    assert days == ["2026-11-30", "2026-12-01"]

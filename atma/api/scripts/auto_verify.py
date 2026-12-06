#!/usr/bin/env python3
"""Nightly auto-verification job for Atma growth tasks (SPEC §3, OMNI-126).

Delegates pending corroboration checks and declarative Dokim rules to ``utils.dokim_runner`` while
preserving legacy ``verification->>'verifier'`` task verification, CLI flags (``--dry-run``,
``--date``), and unit-test helpers.

Usage:
    cd ~/omni/atma/api && python3 scripts/auto_verify.py [--dry-run] [--date YYYY-MM-DD]
"""

import argparse
import json
import os
import sys
from datetime import date, datetime, time, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

import psycopg2  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from utils import dokim, dokim_runner  # noqa: E402
from utils.data import CompletionData, CompletionEvidence  # noqa: E402
from utils.db import Database, db  # noqa: E402

# Reuse the existing completion rules — import, don't copy.
import main as main_module  # noqa: E402
from utils.verifiers import VERIFIERS  # noqa: E402


def get_client() -> Database:
    """Atma's database (ATMA_DATABASE_URL), the same layer main.py uses."""
    return Database()


def execute_with_retry(builder, attempts=3, delay=15):
    """Retry a statement whose connection dropped (Postgres restarting, network blip)."""
    import time as _time

    for attempt in range(1, attempts + 1):
        try:
            return builder.execute()
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
            if attempt == attempts:
                raise
            print(
                f"database connection error ({type(e).__name__}), "
                f"retry {attempt}/{attempts - 1} in {delay}s",
                file=sys.stderr,
            )
            _time.sleep(delay)


def verification_spec(task):
    """Parsed verification dict for a task row, or None."""
    spec = task.get("verification")
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            return None
    if isinstance(spec, dict) and spec.get("verifier"):
        return spec
    return None


def load_verifiable_tasks(client):
    """Active recurring tasks and routines where verification->>'verifier' is not null."""
    resp = execute_with_retry(client.table("tasks").select("*").eq("is_active", True))
    return [
        t
        for t in (resp.data or [])
        if (t.get("is_recurring") or t.get("routine")) and verification_spec(t)
    ]


def day_window(on_date):
    """A routine is verified one local day at a time; the writer applies its period quota."""
    return datetime.combine(on_date, time.min), datetime.combine(on_date, time.max)


def completion_time(window_start, window_end, now=None):
    """When the completion is recorded: now if the window is current, else the window's last moment,
    so a back-dated run (--date) lands in the period it verified."""
    now = now or datetime.now(timezone.utc)
    end = window_end.astimezone()
    return now if window_start.astimezone() <= now <= end else min(now, end)


def period_window(task, on_date):
    """Current period window for a task as naive local datetimes.

    daily: that calendar day; weekly: Mon-Sun containing the date. The task's
    due_date is respected as the period end; if the task is overdue relative
    to on_date, the window anchors on the due date's period instead.
    """
    pattern = (task.get("recurrence_pattern") or "").strip().lower()
    due = main_module.parse_datetime(task.get("due_date"))
    due_day = due.astimezone().date() if due else None

    anchor = on_date
    if due_day and due_day < on_date:
        anchor = due_day

    if pattern == "weekly":
        monday = anchor - timedelta(days=anchor.weekday())
        start = datetime.combine(monday, time.min)
        end = datetime.combine(monday + timedelta(days=6), time.max)
    else:  # daily (default) and any other pattern: single-day window
        start = datetime.combine(anchor, time.min)
        end = datetime.combine(anchor, time.max)

    if due_day:
        due_end = datetime.combine(due_day, time.max)
        if due_end < end:
            end = due_end
    return start, end


def already_completed(client, task_id, window_start, window_end, grace=True):
    """True if a completion for this task already covers this period.

    A completion counts if it landed within the window or within one period
    after it (the SPEC's late-grace window) — so post-midnight auto-completions
    still idempotently block re-runs for the period they verified. A routine's
    day has no grace: the next day is its own check-in.
    """
    grace_end = window_end + (window_end - window_start) if grace else window_end
    resp = execute_with_retry(
        client.table("task_completions")
        .select("id")
        .eq("task_id", task_id)
        .gte("completed_at", window_start.astimezone().isoformat())
        .lte("completed_at", grace_end.astimezone().isoformat())
        .limit(1)
    )
    return bool(resp.data)


def record_verified_completion(task, verifier_name, quality, summary, evidence, at):
    """Write one verified completion through the shared writer, with its evidence and assessment."""
    data = CompletionData(
        notes=f"auto: {summary}",
        quality=quality,
        evidence=CompletionEvidence.model_validate(evidence) if evidence else None,
    )
    with db.cursor() as cur:
        result = main_module.complete_task_record(
            task["id"],
            data,
            cursor=cur,
            source=main_module.VERIFIER,
            at=at,
            actor={"kind": "verifier", "verifier": verifier_name},
        )
        if result.get("completion_id") and not result["message"].startswith("Already recorded"):
            dokim.assess(
                cur,
                completion_id=result["completion_id"],
                task_id=task["id"],
                tier="dynamic",
                policy=verification_spec(task),
                actor=f"verifier:{verifier_name}",
                skill=verifier_name,
                verdict="accepted",
                credit_state="verified",
                rationale=summary,
                inputs={
                    "evidence": [str(result["evidence_id"])] if result.get("evidence_id") else [],
                    "window_end": at.isoformat(),
                },
            )
            result["credit_state"] = "verified"
        return result


def run(client, on_date, dry_run=False, record=None):
    """Verify all eligible tasks for the period containing on_date.

    When backed by a real ``Database`` instance (not a test double), also processes pending
    ``dokim_checks`` and declarative/subtree Dokim rules via ``dokim_runner.run_dokim_checks``.
    """
    record = record or record_verified_completion
    results = []
    seen_legacy_task_ids = set()

    for task in load_verifiable_tasks(client):
        seen_legacy_task_ids.add(task.get("id"))
        verifier_name = verification_spec(task)["verifier"]
        verifier = VERIFIERS.get(verifier_name)
        if verifier is None:
            results.append({"task": task, "status": "skipped", "detail": f"unknown verifier '{verifier_name}'"})
            continue

        routine = bool(task.get("routine"))
        window_start, window_end = day_window(on_date) if routine else period_window(task, on_date)
        if already_completed(client, task["id"], window_start, window_end, grace=not routine):
            results.append({"task": task, "status": "skipped", "detail": "already completed this period"})
            continue

        found = verifier(task, window_start, window_end)
        done, quality, summary = found[:3]
        evidence = found[3] if len(found) > 3 else None
        if not done:
            results.append({"task": task, "status": "not_done", "detail": summary})
            continue

        quality = quality if quality is not None else 3
        points = main_module.routines.POINTS if routine else main_module.calculate_points(task, quality, False)
        status = "would_complete" if dry_run else "completed"

        if not dry_run:
            try:
                outcome = record(
                    task,
                    verifier_name,
                    quality,
                    summary,
                    evidence,
                    completion_time(window_start, window_end),
                )
            except HTTPException as refused:  # archived meanwhile, or the policy refuses verifiers
                results.append({"task": task, "status": "skipped", "detail": str(refused.detail)})
                continue
            if outcome["message"].startswith("Already recorded"):
                results.append({"task": task, "status": "skipped", "detail": outcome["message"]})
                continue
            points = outcome["points_earned"]

        results.append(
            {"task": task, "status": status, "detail": summary, "quality": quality, "points": points}
        )

    # Also delegate pending corroboration checks + declarative/subtree rules to dokim_runner
    # when running against a real Postgres Database instance.
    if isinstance(client, Database):
        owner_id = int(os.environ.get("ATMA_OWNER_ID", "1"))
        ref_now = datetime.combine(on_date, time(23, 59, 59)).astimezone().astimezone(timezone.utc)
        dokim_summary = dokim_runner.run_dokim_checks(
            client,
            owner_id=owner_id,
            now=ref_now,
            proactive=True,
            dry_run=dry_run,
        )
        for item in dokim_summary.get("results", []):
            if item.get("task_id") in seen_legacy_task_ids:
                continue
            if item.get("status") in ("verified", "would_verify", "completed", "would_complete"):
                results.append({
                    "task": {"id": item.get("task_id"), "title": item.get("task_title") or f"task {item.get('task_id')}"},
                    "status": item["status"],
                    "detail": item.get("detail", ""),
                    "quality": item.get("quality", 3),
                    "points": item.get("points", 0),
                })
    return results


def print_digest(results, on_date, dry_run=False):
    mode = "[dry-run] " if dry_run else ""
    print(f"{mode}auto-verify digest for {on_date.isoformat()}")
    completions = 0
    for r in results:
        title = r["task"].get("title", f"task {r['task'].get('id')}")
        if r["status"] in ("completed", "would_complete", "verified", "would_verify"):
            completions += 1
            print(f"✅ {title} (q{r['quality']}) — {r['detail']}")
        elif r["status"] == "skipped":
            print(f"skip: {title} — {r['detail']}")
        else:
            print(f"miss: {title} — {r['detail']}")
    verb = "would be recorded" if dry_run else "recorded"
    print(f"{completions} completion(s) {verb}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Auto-verify recurring growth tasks and run Dokim checks.")
    parser.add_argument("--dry-run", action="store_true", help="print what would complete; write nothing")
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        default=date.today(),
        help="period date, YYYY-MM-DD (default: today)",
    )
    args = parser.parse_args(argv)

    client = get_client()
    results = run(client, args.date, dry_run=args.dry_run)
    print_digest(results, args.date, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

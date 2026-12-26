"""MVP listening-rhythm jobs driven by telemetry already stored in ``raga.*``.

Jobs read plays and playback samples. They never call a provider and never run as part of
``raga ingest``. Each invocation is ledgered in ``raga.rhythm_runs``. Optional Soul Tree
hooks stay off unless enabled.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

from . import db, hooks

JOBS = ("daily", "sessions", "completion")


def _parse_day(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    return date.fromisoformat(value)


def _rows(conn, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r)) for r in cur.fetchall()]
    conn.rollback()
    return rows


def _ledger_start(conn, provider: str, job: str, day: Optional[date], hooks_on: bool) -> int:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into raga.rhythm_runs (provider, job, day, hooks_enabled)
                values (%s, %s, %s, %s) returning id
                """,
                (provider, job, day, hooks_on),
            )
            return int(cur.fetchone()[0])


def _ledger_finish(conn, run_id: int, *, ok: bool, rows_written: int, hook_rows: int,
                   error: Optional[str] = None, notes: Optional[List[str]] = None) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update raga.rhythm_runs
                   set finished_at = now(), ok = %s, rows_written = %s, hook_rows = %s,
                       error = %s, notes = %s::jsonb
                 where id = %s
                """,
                (ok, rows_written, hook_rows, error, json.dumps(notes or []), run_id),
            )


def run_daily(conn, provider: str, day: Optional[date]) -> int:
    args: List[Any] = [provider]
    day_filter = ""
    if day is not None:
        day_filter = "and (p.played_at at time zone 'utc')::date = %s"
        args.append(day)
    plays = _rows(conn, f"""
        select (p.played_at at time zone 'utc')::date as day,
               count(*) as plays,
               coalesce(sum(p.duration_ms), 0) as listened_ms,
               count(distinct p.item_id) as distinct_items,
               min(p.played_at) as first_played_at,
               max(p.played_at) as last_played_at
        from raga.plays p
        where p.provider = %s {day_filter}
        group by 1
        order by 1
    """, args)
    sessions = {r["day"]: r["sessions"] for r in _rows(conn, f"""
        select (s.first_played_at at time zone 'utc')::date as day, count(*) as sessions
        from raga.listening_sessions s
        where s.provider = %s
          {"and (s.first_played_at at time zone 'utc')::date = %s" if day is not None else ""}
        group by 1
    """, args)}
    written = 0
    with conn:
        with conn.cursor() as cur:
            if day is not None and not plays:
                cur.execute(
                    """
                    insert into raga.rhythm_days
                        (provider, day, plays, listened_ms, distinct_items, sessions,
                         first_played_at, last_played_at, computed_at)
                    values (%s, %s, 0, 0, 0, 0, null, null, now())
                    on conflict (provider, day) do update set
                        plays = excluded.plays, listened_ms = excluded.listened_ms,
                        distinct_items = excluded.distinct_items, sessions = excluded.sessions,
                        first_played_at = excluded.first_played_at,
                        last_played_at = excluded.last_played_at, computed_at = now()
                    """,
                    (provider, day),
                )
                written = 1
            for row in plays:
                cur.execute(
                    """
                    insert into raga.rhythm_days
                        (provider, day, plays, listened_ms, distinct_items, sessions,
                         first_played_at, last_played_at, computed_at)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, now())
                    on conflict (provider, day) do update set
                        plays = excluded.plays, listened_ms = excluded.listened_ms,
                        distinct_items = excluded.distinct_items, sessions = excluded.sessions,
                        first_played_at = excluded.first_played_at,
                        last_played_at = excluded.last_played_at, computed_at = now()
                    """,
                    (provider, row["day"], row["plays"], row["listened_ms"], row["distinct_items"],
                     sessions.get(row["day"], 0), row["first_played_at"], row["last_played_at"]),
                )
                written += 1
    return written


def run_sessions(conn, provider: str, day: Optional[date]) -> int:
    args: List[Any] = [provider]
    day_filter = ""
    if day is not None:
        day_filter = "and (first_played_at at time zone 'utc')::date = %s"
        args.append(day)
    rows = _rows(conn, f"""
        select session_no, first_played_at, last_played_at, plays, listened_ms, distinct_items
        from raga.listening_sessions
        where provider = %s {day_filter}
        order by session_no
    """, args)
    with conn:
        with conn.cursor() as cur:
            if day is None:
                cur.execute("delete from raga.rhythm_sessions where provider = %s", (provider,))
            else:
                cur.execute(
                    """
                    delete from raga.rhythm_sessions
                     where provider = %s
                       and (first_played_at at time zone 'utc')::date = %s
                    """,
                    (provider, day),
                )
            for row in rows:
                cur.execute(
                    """
                    insert into raga.rhythm_sessions
                        (provider, session_no, first_played_at, last_played_at, plays,
                         listened_ms, distinct_items, computed_at)
                    values (%s, %s, %s, %s, %s, %s, %s, now())
                    on conflict (provider, session_no) do update set
                        first_played_at = excluded.first_played_at,
                        last_played_at = excluded.last_played_at,
                        plays = excluded.plays, listened_ms = excluded.listened_ms,
                        distinct_items = excluded.distinct_items, computed_at = now()
                    """,
                    (provider, row["session_no"], row["first_played_at"], row["last_played_at"],
                     row["plays"], row["listened_ms"], row["distinct_items"]),
                )
    return len(rows)


def run_completion(conn, provider: str, day: Optional[date]) -> int:
    args: List[Any] = [provider]
    day_filter = ""
    if day is not None:
        day_filter = "and (started_at at time zone 'utc')::date = %s"
        args.append(day)
    rows = _rows(conn, f"""
        select (started_at at time zone 'utc')::date as day,
               count(*) as segments,
               count(*) filter (where completed is true) as completed,
               count(*) filter (where completed is false) as skipped,
               count(*) filter (where completed is null) as unknown
        from raga.playback_segments
        where provider = %s {day_filter}
        group by 1
        order by 1
    """, args)
    written = 0
    with conn:
        with conn.cursor() as cur:
            if day is not None and not rows:
                cur.execute(
                    """
                    insert into raga.rhythm_completion
                        (provider, day, segments, completed, skipped, unknown, computed_at)
                    values (%s, %s, 0, 0, 0, 0, now())
                    on conflict (provider, day) do update set
                        segments = 0, completed = 0, skipped = 0, unknown = 0, computed_at = now()
                    """,
                    (provider, day),
                )
                written = 1
            for row in rows:
                cur.execute(
                    """
                    insert into raga.rhythm_completion
                        (provider, day, segments, completed, skipped, unknown, computed_at)
                    values (%s, %s, %s, %s, %s, %s, now())
                    on conflict (provider, day) do update set
                        segments = excluded.segments, completed = excluded.completed,
                        skipped = excluded.skipped, unknown = excluded.unknown, computed_at = now()
                    """,
                    (provider, row["day"], row["segments"], row["completed"],
                     row["skipped"], row["unknown"]),
                )
                written += 1
    return written


RUNNERS = {"daily": run_daily, "sessions": run_sessions, "completion": run_completion}


def run(conn, *, provider: str = "spotify", job: str = "all", day: Optional[str] = None,
        hooks_flag: bool = False) -> Dict[str, Any]:
    db.require_current(conn)
    if job != "all" and job not in JOBS:
        raise db.RagaDBError(f"unknown rhythm job {job!r}; known: all, {', '.join(JOBS)}")
    target_day = _parse_day(day)
    jobs = JOBS if job == "all" else (job,)
    hooks_on = hooks.enabled(hooks_flag)
    run_id = _ledger_start(conn, provider, job, target_day, hooks_on)
    written = 0
    hook_rows = 0
    notes: List[str] = []
    try:
        for name in jobs:
            written += RUNNERS[name](conn, provider, target_day)
        if hooks_on:
            days = [target_day] if target_day is not None else [
                r["day"] for r in _rows(conn, "select day from raga.rhythm_days where provider = %s",
                                        (provider,))
            ]
            payloads: List[Dict[str, Any]] = []
            for d in days:
                if d is not None:
                    payloads.extend(hooks.candidates_for_day(conn, provider, d))
            with conn:
                hook_rows = hooks.write_candidates(conn, run_id, provider, payloads)
            notes.append("hooks enabled: candidates stay in raga.hook_candidates")
        else:
            notes.append("hooks disabled")
        _ledger_finish(conn, run_id, ok=True, rows_written=written, hook_rows=hook_rows, notes=notes)
    except Exception as exc:
        _ledger_finish(conn, run_id, ok=False, rows_written=written, hook_rows=hook_rows,
                       error=str(exc).splitlines()[0][:300], notes=notes)
        raise
    return {
        "run_id": run_id,
        "provider": provider,
        "job": job,
        "day": str(target_day) if target_day else None,
        "rows_written": written,
        "hooks_enabled": hooks_on,
        "hook_rows": hook_rows,
        "ok": True,
    }


def status(conn, limit: int = 10) -> Dict[str, Any]:
    db.require_current(conn)
    runs = _rows(conn, """
        select id, provider, job, day, started_at, finished_at, rows_written,
               hooks_enabled, hook_rows, ok, error
        from raga.rhythm_runs order by id desc limit %s
    """, (limit,))
    counts = _rows(conn, """
        select (select count(*) from raga.rhythm_days) as days,
               (select count(*) from raga.rhythm_sessions) as sessions,
               (select count(*) from raga.rhythm_completion) as completion_days,
               (select count(*) from raga.hook_candidates) as hook_candidates
    """)[0]
    return {"counts": counts, "runs": runs}


def parsers(sub) -> None:
    p = sub.add_parser("rhythm", help="listening rhythm jobs derived from ingested telemetry")
    cmd = p.add_subparsers(dest="rhythm_cmd", required=True)
    run_p = cmd.add_parser("run", help="run rhythm jobs and ledger the result")
    run_p.add_argument("--provider", default="spotify")
    run_p.add_argument("--job", default="all", choices=("all",) + JOBS)
    run_p.add_argument("--day", help="UTC day YYYY-MM-DD; default is every day with data")
    run_p.add_argument("--hooks", action="store_true",
                       help="write optional Soul Tree hook candidates (off by default)")
    run_p.add_argument("--json", action="store_true", help="machine-readable output")
    st = cmd.add_parser("status", help="recent rhythm runs and derived counts")
    st.add_argument("--limit", type=int, default=10)
    st.add_argument("--json", action="store_true", help="machine-readable output")


def manage(conn, opts) -> int:
    if opts.rhythm_cmd == "run":
        summary = run(conn, provider=opts.provider, job=opts.job, day=opts.day, hooks_flag=opts.hooks)
        print(json.dumps(summary, indent=2, sort_keys=True, default=str) if opts.json
              else (f"rhythm {summary['job']} run #{summary['run_id']}: "
                    f"{summary['rows_written']} rows, hooks "
                    f"{'on' if summary['hooks_enabled'] else 'off'} ({summary['hook_rows']})"))
        return 0
    data = status(conn, opts.limit)
    if opts.json:
        print(json.dumps(data, indent=2, sort_keys=True, default=str))
    else:
        c = data["counts"]
        print(f"days: {c['days']}  sessions: {c['sessions']}  completion: {c['completion_days']}  "
              f"hooks: {c['hook_candidates']}")
        for r in data["runs"]:
            print(f"#{r['id']} {r['job']} {'ok' if r['ok'] else 'FAILED'} "
                  f"{r['rows_written']} rows hooks={r['hook_rows']}")
    return 0

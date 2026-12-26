"""``raga``: the Raga domain's command line.

    raga migrate [--dry-run]            apply raga/migrations to Raga's database
    raga ingest --provider spotify      read canonical plugin JSONL on stdin (core's handoff)
    raga status                         schema, data and feed health
    raga plays [--limit N]              latest plays
    raga sessions [--limit N]           latest listening sessions
    raga rhythm run [--job NAME]        derive listening rhythm from ingested telemetry
    raga rhythm status                  recent rhythm runs

Every command takes --json. The database is RAGA_DATABASE_URL, else OMNI_DATABASE_URL.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from . import db, host, rhythm
from .ingest import PROVIDERS, Ingestor


def _print(data: Any, as_json: bool, text: Optional[str] = None) -> None:
    if as_json or text is None:
        print(json.dumps(data, indent=2, sort_keys=True, default=str))
    else:
        print(text)


def _rows(conn, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r)) for r in cur.fetchall()]
    conn.rollback()
    return rows


def cmd_migrate(conn, opts) -> int:
    done = db.migrate(conn, dry_run=opts.dry_run)
    key = "pending" if opts.dry_run else "applied"
    _print({key: done}, opts.json, f"{key}: {', '.join(done) or 'nothing'}")
    return 0


def cmd_ingest(conn, opts) -> int:
    db.require_current(conn)
    summary = Ingestor(conn, opts.provider).run(sys.stdin)
    print(json.dumps(summary, sort_keys=True, default=str))
    return 0


def cmd_status(conn, opts) -> int:
    pending = [p.stem for p in db.pending(conn)]
    if pending and not db.applied(conn):
        status = {"schema": "missing", "pending": pending,
                  "hint": "run `raga migrate` (with the owner's OK outside a test database)"}
        _print(status, opts.json, f"Raga's schema is not installed. {status['hint']}.")
        return 1
    counts = _rows(conn, """
        select (select count(*) from raga.plays)            as plays,
               (select count(*) from raga.playback_samples) as playback_samples,
               (select count(*) from raga.items)            as items,
               (select count(*) from raga.artists)          as artists,
               (select count(*) from raga.current_library)  as library_items,
               (select count(*) from raga.playlists)        as playlists,
               (select max(played_at) from raga.plays)      as last_played_at
    """)[0]
    last = _rows(conn, "select id, provider, finished_at, received, applied, ignored, rejected, ok, error "
                       "from raga.ingest_runs order by id desc limit 1")
    status: Dict[str, Any] = {"schema": "behind" if pending else "current", "pending": pending,
                              "counts": counts, "last_ingest": last[0] if last else None}
    if not last:
        status["hint"] = ("no data yet: connect Spotify (`omni plugin connect spotify`), declare "
                          "`domains.raga.consume` in the registry and add `raga` to the plugin's consumers")
    elif last[0]["ok"] is False:
        status["hint"] = "the last handoff failed; core will re-send the batch on its next sync"
    if opts.json:
        _print(status, True)
    else:
        print(f"schema: {status['schema']}" + (f" ({', '.join(pending)} pending)" if pending else ""))
        for k, v in counts.items():
            print(f"  {k}: {v}")
        if last:
            r = last[0]
            print(f"last ingest: #{r['id']} {r['provider']} at {r['finished_at']}: "
                  f"{'ok' if r['ok'] else 'FAILED'}, {r['applied']} applied, {r['ignored']} ignored, "
                  f"{r['rejected']} rejected" + (f" ({r['error']})" if r["error"] else ""))
        if status.get("hint"):
            print("hint: " + status["hint"])
    return 0 if not pending else 1


def cmd_plays(conn, opts) -> int:
    rows = _rows(conn, """
        select p.played_at, p.item_id, i.name, i.artist_names, i.album_name, p.duration_ms, p.context_type
        from raga.plays p
        left join raga.items i on i.provider = p.provider and i.item_type = p.item_type and i.item_id = p.item_id
        order by p.played_at desc limit %s
    """, (opts.limit,))
    if opts.json:
        _print(rows, True)
    else:
        for r in rows:
            artists = ", ".join(r["artist_names"] or [])
            print(f"{r['played_at']:%Y-%m-%d %H:%M}  {r['name'] or r['item_id']}" + (f"  ({artists})" if artists else ""))
    return 0


def cmd_sessions(conn, opts) -> int:
    rows = _rows(conn, "select * from raga.listening_sessions order by first_played_at desc limit %s", (opts.limit,))
    if opts.json:
        _print(rows, True)
    else:
        for r in rows:
            print(f"{r['first_played_at']:%Y-%m-%d %H:%M} -> {r['last_played_at']:%H:%M}  "
                  f"{r['plays']} plays, {round(r['listened_ms'] / 60000)} min")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="raga", description="Raga: the music and listening domain.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("migrate", help="apply pending raga migrations")
    p.add_argument("--dry-run", action="store_true", help="list pending migrations without applying")
    p = sub.add_parser("ingest", help="ingest canonical plugin JSONL from stdin")
    p.add_argument("--provider", required=True, help=f"plugin id ({', '.join(PROVIDERS)})")
    sub.add_parser("status", help="schema, data and feed health")
    for name in ("plays", "sessions"):
        p = sub.add_parser(name, help=f"latest {name}")
        p.add_argument("--limit", type=int, default=20)
    rhythm.parsers(sub)
    host.parsers(sub)
    for name, p in sub.choices.items():
        if name == "rhythm":
            continue  # rhythm's subcommands carry --json
        p.add_argument("--json", action="store_true", help="machine-readable output")
    return parser


COMMANDS = {"migrate": cmd_migrate, "ingest": cmd_ingest, "status": cmd_status,
            "plays": cmd_plays, "sessions": cmd_sessions}


def main(argv: Optional[Sequence[str]] = None) -> int:
    opts = build_parser().parse_args(argv)
    if opts.cmd == "ingest" and opts.provider not in PROVIDERS:
        print(f"raga: no adapter for provider {opts.provider!r}; known: {', '.join(PROVIDERS)}", file=sys.stderr)
        return 2
    try:
        conn = db.connect(db.dsn())
    except db.RagaDBError as exc:
        print(f"raga: {exc}", file=sys.stderr)
        return 3
    try:
        if opts.cmd == "rhythm":
            return rhythm.manage(conn, opts)
        return COMMANDS.get(opts.cmd, host.manage)(conn, opts)
    except db.RagaDBError as exc:
        print(f"raga: {exc}", file=sys.stderr)
        return 3
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

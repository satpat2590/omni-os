"""``bhasa``: the Bhasa domain's command line.

    bhasa migrate [--dry-run]                       apply bhasa/migrations to Bhasa's database
    bhasa status                                    schema and data counts
    bhasa packs                                     list installed language packs
    bhasa sessions [--limit N] [--owner OWNER]      list recent practice sessions
    bhasa diagnostics [--pack P] [--owner O]        accuracy, error tags, confused pairs, and pins

Every command takes --json. The database is BHASA_DATABASE_URL, else OMNI_DATABASE_URL.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from . import db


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


def cmd_status(conn, opts) -> int:
    pending = [p.stem for p in db.pending(conn)]
    if pending and not db.applied(conn):
        status = {
            "schema": "missing",
            "pending": pending,
            "hint": "run `bhasa migrate` (with the owner's OK outside a test database)",
        }
        _print(status, opts.json, f"Bhasa's schema is not installed. {status['hint']}.")
        return 1
    counts = _rows(conn, """
        select (select count(*) from bhasa.packs)                               as packs,
               (select count(*) from bhasa.items)                               as items,
               (select count(*) from bhasa.fsrs_state)                          as fsrs_cards,
               (select count(*) from bhasa.sessions)                            as sessions,
               (select count(*) from bhasa.attempts)                            as attempts,
               (select count(*) from bhasa.focus_pins where active)             as active_pins,
               (select count(*) from bhasa.mined_sentences)                     as mined_sentences
    """)[0]
    status: Dict[str, Any] = {
        "schema": "behind" if pending else "current",
        "pending": pending,
        "counts": counts,
    }
    if opts.json:
        _print(status, True)
    else:
        print(f"schema: {status['schema']}" + (f" ({', '.join(pending)} pending)" if pending else ""))
        for k, v in counts.items():
            print(f"  {k}: {v}")
    return 0 if not pending else 1


def cmd_packs(conn, opts) -> int:
    db.require_current(conn)
    rows = _rows(conn, """
        select p.pack_id,
               p.locale,
               p.version,
               p.title,
               p.content_hash,
               p.updated_at,
               count(i.item_id)::integer as item_count
        from bhasa.packs p
        left join bhasa.items i on i.pack_id = p.pack_id
        group by p.pack_id
        order by p.pack_id
    """)
    if opts.json:
        _print(rows, True)
    elif not rows:
        print("no packs installed")
    else:
        for r in rows:
            print(f"{r['pack_id']} ({r['locale']}) v{r['version']}  {r['title']}  [{r['item_count']} items]")
    return 0


def cmd_sessions(conn, opts) -> int:
    db.require_current(conn)
    where = ""
    params: List[Any] = []
    if opts.owner:
        where = "where owner_id = %s"
        params.append(opts.owner)
    params.append(opts.limit)
    rows = _rows(conn, f"""
        select session_id, owner_id, pack_id, dharma_task_id, modality,
               started_at, finished_at, item_count, correct_count
        from bhasa.sessions
        {where}
        order by started_at desc
        limit %s
    """, params)
    if opts.json:
        _print(rows, True)
    elif not rows:
        print("no sessions recorded")
    else:
        for r in rows:
            task = f" dharma=#{r['dharma_task_id']}" if r["dharma_task_id"] is not None else ""
            print(f"{r['started_at']:%Y-%m-%d %H:%M}  {r['pack_id']}/{r['modality']}  "
                  f"{r['correct_count']}/{r['item_count']}{task}  ({r['session_id']})")
    return 0


def cmd_diagnostics(conn, opts) -> int:
    db.require_current(conn)
    clauses = []
    params: List[Any] = []
    if opts.pack:
        clauses.append("pack_id = %s")
        params.append(opts.pack)
    if opts.owner:
        clauses.append("owner_id = %s")
        params.append(opts.owner)
    where = ("where " + " and ".join(clauses)) if clauses else ""

    modalities = _rows(conn, f"""
        select owner_id, pack_id, modality, total_attempts, correct_attempts,
               hint_attempts, accuracy, last_attempt_at
        from bhasa.error_diagnostics
        {where}
        order by pack_id, modality, owner_id
    """, params)

    tag_clauses = ["not correct", *clauses]
    tag_where = "where " + " and ".join(tag_clauses)
    top_error_tags = _rows(conn, f"""
        select pack_id, tag, count(*)::integer as count
        from bhasa.attempts, unnest(error_tags) as tag
        {tag_where}
        group by pack_id, tag
        order by count desc, pack_id, tag
        limit %s
    """, [*params, opts.limit])

    pair_clauses = ["not correct", "confused_with is not null", *clauses]
    pair_where = "where " + " and ".join(pair_clauses)
    confused_pairs = _rows(conn, f"""
        select pack_id, item_id, confused_with, count(*)::integer as count
        from bhasa.attempts
        {pair_where}
        group by pack_id, item_id, confused_with
        order by count desc, pack_id, item_id, confused_with
        limit %s
    """, [*params, opts.limit])

    pin_clauses = ["active", *clauses]
    pin_where = "where " + " and ".join(pin_clauses)
    active_pins = _rows(conn, f"""
        select pin_id, owner_id, pack_id, target_kind, target_id, reason, source, created_at
        from bhasa.focus_pins
        {pin_where}
        order by created_at desc, pin_id desc
        limit %s
    """, [*params, opts.limit])

    payload = {
        "modalities": modalities,
        "top_error_tags": top_error_tags,
        "confused_pairs": confused_pairs,
        "active_pins": active_pins,
    }
    if opts.json:
        _print(payload, True)
    else:
        print("modalities:")
        for m in modalities:
            acc = f"{m['accuracy']}%" if m["accuracy"] is not None else "n/a"
            print(f"  {m['pack_id']}/{m['modality']}: {m['correct_attempts']}/{m['total_attempts']} ({acc})")
        if top_error_tags:
            print("top error tags:")
            for t in top_error_tags:
                print(f"  {t['pack_id']} #{t['tag']}: {t['count']}")
        if confused_pairs:
            print("confused pairs:")
            for p in confused_pairs:
                print(f"  {p['pack_id']} {p['item_id']} <-> {p['confused_with']}: {p['count']}")
        if active_pins:
            print("active pins:")
            for pin in active_pins:
                print(f"  [{pin['source']}] {pin['pack_id']} {pin['target_kind']}:{pin['target_id']} {pin['reason']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bhasa",
        description="Bhasa: the language and linguistics learning domain.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("migrate", help="apply pending bhasa migrations")
    p.add_argument("--dry-run", action="store_true", help="list pending migrations without applying")
    sub.add_parser("status", help="schema and data counts")
    sub.add_parser("packs", help="list installed language packs")
    p = sub.add_parser("sessions", help="list recent practice sessions")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--owner", default=None)
    p = sub.add_parser("diagnostics", help="modality accuracy, error tags, confused pairs, and active pins")
    p.add_argument("--pack", default=None)
    p.add_argument("--owner", default=None)
    p.add_argument("--limit", type=int, default=20)
    for p in sub.choices.values():
        p.add_argument("--json", action="store_true", help="machine-readable output")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    opts = build_parser().parse_args(argv)
    handlers = {
        "migrate": cmd_migrate,
        "status": cmd_status,
        "packs": cmd_packs,
        "sessions": cmd_sessions,
        "diagnostics": cmd_diagnostics,
    }
    try:
        conn = db.connect(db.dsn())
    except db.BhasaDBError as exc:
        print(f"bhasa: {exc}", file=sys.stderr)
        return 2
    try:
        return handlers[opts.cmd](conn, opts)
    except db.BhasaDBError as exc:
        print(f"bhasa: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

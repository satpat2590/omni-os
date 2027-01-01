"""Bhasa REST surface (``/api/bhasa/*``) and Atma Guiding Agent MCP tools.

Bhasa owns practice, FSRS scheduling, stroke evaluation, morphology drills, and
structured error diagnostics inside its own ``bhasa`` Postgres schema. Practice
sessions emit participation-only ``study_session`` evidence into Atma Dokim so
Atma Level Exams remain the sole verified stage gate.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, Mapping

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from bridge_registry import NotFound, Operation, QueryModel, credential_of
from utils import connections, japanese_evidence
from utils.db import db

ROOT = Path(__file__).resolve().parents[2]

# Set per HTTP request by local_server.Authenticate from app.state.atma_env so
# isolated tests can inject BHASA_DATABASE_URL without mutating os.environ.
bhasa_env_var: ContextVar[Mapping[str, str] | None] = ContextVar("bhasa_env", default=None)


def _import_bhasa():
    root_str = str(ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    from bhasa import db as bhasa_db
    from bhasa.engine import diagnostics, fsrs, morphology, packs, strokes

    return bhasa_db, diagnostics, fsrs, morphology, packs, strokes


def _env() -> Mapping[str, str]:
    override = bhasa_env_var.get()
    return override if override is not None else os.environ


def _with_bhasa_db(act):
    bhasa_db, *_ = _import_bhasa()
    try:
        conn = bhasa_db.connect(bhasa_db.dsn(_env()))
    except bhasa_db.BhasaDBError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    try:
        bhasa_db.require_current(conn)
        return act(conn)
    except bhasa_db.BhasaDBError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    finally:
        conn.close()


def _rows(conn, sql: str, args=()) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r)) for r in cur.fetchall()]
    conn.rollback()
    return rows


def _owner_read(credential, act):
    with db.cursor() as cur:
        connections.authorize(cur, credential, "read")
        return act(connections.owner_id())


def _owner_key(owner_id: int) -> str:
    return str(owner_id)


# ---------------------------------------------------------------- request / query models


class BhasaDrillQuery(QueryModel):
    pack: Annotated[str, Field(min_length=1, max_length=40)]
    modality: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    level: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    max_new: Annotated[int, Field(ge=0, le=50)] = 5


class BhasaDiagnosticsQuery(QueryModel):
    pack: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10


class BhasaPackMaterialsQuery(QueryModel):
    kind: Literal["script", "radical", "vocab", "morphology", "cloze", "passage", "audio"] | None = None
    level: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    include_annotated: bool = True


class BhasaMinedListQuery(QueryModel):
    pack: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 50


class BhasaMinedCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: Annotated[str, Field(min_length=1, max_length=40)]
    sentence: Annotated[str, Field(min_length=1, max_length=500)]
    reading: Annotated[str, Field(max_length=500)] | None = None
    translation: Annotated[str, Field(max_length=500)] | None = None
    source_ref: Annotated[str, Field(max_length=160)] = ""
    target_item_id: Annotated[str, Field(min_length=1, max_length=120)] | None = None


class BhasaPacksSyncBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: Annotated[str, Field(min_length=1, max_length=40)] | None = None


class BhasaAttemptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: Annotated[str, Field(min_length=1, max_length=120)]
    response: Annotated[str, Field(max_length=500)] | None = None
    user_strokes: list[Any] | None = None
    form_id: Annotated[str, Field(max_length=60)] | None = None
    rating: Annotated[int, Field(ge=1, le=4)] | None = None
    hint_used: bool = False
    latency_ms: Annotated[int, Field(ge=0, le=600_000)] | None = None


class BhasaSessionSubmitBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    pack_id: Annotated[str, Field(min_length=1, max_length=40)]
    modality: Annotated[str, Field(min_length=1, max_length=40)] = "practice"
    dharma_task_id: int | None = None
    attempts: list[BhasaAttemptIn] = Field(min_length=1, max_length=100)
    emit_dokim_evidence: bool = True


class BhasaPinCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: Annotated[str, Field(min_length=1, max_length=40)]
    target_kind: Literal["item", "error_tag", "grammar", "level", "modality"]
    target_id: Annotated[str, Field(min_length=1, max_length=120)]
    reason: Annotated[str, Field(max_length=400)] = ""
    request_id: Annotated[str, Field(min_length=1, max_length=180)] | None = None


# ---------------------------------------------------------------- handlers


def list_bhasa_packs(credential) -> list[dict[str, Any]]:
    """List installed Bhasa language packs with item counts. Requires read."""
    def act(_owner):
        return _with_bhasa_db(
            lambda conn: _rows(
                conn,
                """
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
                """,
            )
        )

    return _owner_read(credential, act)


def sync_bhasa_packs(credential, pack_id: str | None = None) -> dict[str, Any]:
    """Sync declarative YAML language packs from bhasa/packs into Postgres. Requires manage."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "manage")
    _bhasa_db, _diagnostics, _fsrs, _morphology, packs, _strokes = _import_bhasa()

    def run(conn):
        try:
            synced = packs.sync_packs_dir(conn, pack_id=pack_id)
        except packs.PackValidationError as exc:
            raise ValueError(str(exc)) from exc
        return {"synced": synced}

    return _with_bhasa_db(run)


def get_bhasa_drill(
    credential,
    pack: str,
    modality: str | None = None,
    level: str | None = None,
    limit: int = 10,
    max_new: int = 5,
) -> dict[str, Any]:
    """Build a bounded FSRS micro-goal drill queue for one Bhasa pack. Requires read."""
    _bhasa_db, diagnostics, *_ = _import_bhasa()

    def act(owner_id: int):
        def run(conn):
            try:
                return diagnostics.build_drill_queue_from_db(
                    conn,
                    pack_id=pack,
                    owner_id=_owner_key(owner_id),
                    modality=modality,
                    level=level,
                    limit=limit,
                    max_new=max_new,
                )
            except ValueError as exc:
                raise NotFound(str(exc)) from exc

        return _with_bhasa_db(run)

    return _owner_read(credential, act)


def _session_request_hash(
    pack_id: str,
    modality: str,
    dharma_task_id: int | None,
    emit_dokim_evidence: bool,
    parsed_attempts: list[BhasaAttemptIn],
) -> str:
    """Compute a deterministic SHA-256 digest of a session submission payload."""
    canonical = json.dumps(
        {
            "pack_id": pack_id,
            "modality": modality,
            "dharma_task_id": dharma_task_id,
            "emit_dokim_evidence": bool(emit_dokim_evidence),
            "attempts": [
                {
                    "item_id": a.item_id,
                    "response": a.response,
                    "user_strokes": a.user_strokes,
                    "form_id": a.form_id,
                    "rating": a.rating,
                    "hint_used": bool(a.hint_used),
                    "latency_ms": a.latency_ms,
                }
                for a in parsed_attempts
            ],
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def submit_bhasa_session(
    credential,
    pack_id: str,
    attempts: list[dict[str, Any]],
    modality: str = "practice",
    session_id: str | None = None,
    dharma_task_id: int | None = None,
    emit_dokim_evidence: bool = True,
) -> dict[str, Any]:
    """Grade a Bhasa practice session server-side, update FSRS, and emit participation-only Dokim evidence.

    Retries with the same ``session_id``, owner, and identical payload return the stored durable
    receipt (``replayed: true``) without duplicating attempts, FSRS updates, or Dokim evidence.
    Clients should refresh due items via ``GET /api/bhasa/drill?pack=<pack_id>`` after submission
    to sync updated FSRS scheduling across devices.
    """
    with db.cursor() as cur:
        connections.authorize(cur, credential, "confirm")
        owner_id = connections.owner_id()

    _bhasa_db, _diagnostics, fsrs, morphology, _packs, strokes = _import_bhasa()
    owner_key = _owner_key(owner_id)
    sid = session_id or f"bhasa:{uuid.uuid4().hex[:16]}"

    parsed_attempts = [
        a if isinstance(a, BhasaAttemptIn) else BhasaAttemptIn.model_validate(a)
        for a in attempts
    ]
    req_hash = _session_request_hash(
        pack_id, modality, dharma_task_id, emit_dokim_evidence, parsed_attempts
    )

    def run(conn):
        with conn:
            with conn.cursor() as cur:
                # First reviews have no FSRS row to lock. Serialize the read/compute/write
                # by learner and pack, and timestamp only after earlier reviews commit.
                cur.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"bhasa:review:{owner_key}:{pack_id}",))
                now = datetime.now(timezone.utc)
                cur.execute(
                    "select pack_id, manifest from bhasa.packs where pack_id = %s",
                    (pack_id,),
                )
                pack_row = cur.fetchone()
                if not pack_row:
                    raise NotFound(f"Unknown Bhasa pack: {pack_id}")
                manifest = pack_row[1] or {}
                morph_rules = dict(manifest.get("morphology_rules") or {})

                cur.execute(
                    """
                    insert into bhasa.sessions
                        (session_id, owner_id, pack_id, dharma_task_id, modality, started_at, finished_at, item_count, correct_count, meta)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, 0, '{}'::jsonb)
                    on conflict (session_id) do nothing
                    returning session_id
                    """,
                    (sid, owner_key, pack_id, dharma_task_id, modality, now, now, len(parsed_attempts)),
                )
                inserted = cur.fetchone()
                if inserted is None:
                    cur.execute(
                        "select owner_id, meta from bhasa.sessions where session_id = %s",
                        (sid,),
                    )
                    existing = cur.fetchone()
                    if existing is None or str(existing[0]) != owner_key:
                        raise HTTPException(status_code=409, detail="Bhasa session conflict.")
                    meta = existing[1] if isinstance(existing[1], dict) else {}
                    if meta.get("request_hash") != req_hash or not isinstance(meta.get("receipt"), dict):
                        raise HTTPException(
                            status_code=409,
                            detail="Bhasa session conflict: payload does not match existing session.",
                        )
                    return dict(meta["receipt"]), True, now

                item_ids = list({a.item_id for a in parsed_attempts})
                cur.execute(
                    """
                    select item_id, kind, level, soul_tree_node, payload
                    from bhasa.items
                    where pack_id = %s and item_id = any(%s)
                    """,
                    (pack_id, item_ids),
                )
                item_names = [d[0] for d in cur.description]
                items_by_id = {
                    r["item_id"]: r
                    for r in (dict(zip(item_names, row)) for row in cur.fetchall())
                }
                missing = [iid for iid in item_ids if iid not in items_by_id]
                if missing:
                    raise NotFound(f"Unknown item(s) in pack {pack_id!r}: {', '.join(sorted(missing))}")

                cur.execute(
                    """
                    select item_id, stability, difficulty, reps, lapses, state, last_review_at, due_at
                    from bhasa.fsrs_state
                    where owner_id = %s and pack_id = %s and modality = %s and item_id = any(%s)
                    """,
                    (owner_key, pack_id, modality, item_ids),
                )
                state_names = [d[0] for d in cur.description]
                states_by_id = {
                    r["item_id"]: fsrs.CardState(
                        stability=float(r["stability"]),
                        difficulty=float(r["difficulty"]),
                        reps=int(r["reps"]),
                        lapses=int(r["lapses"]),
                        state=str(r["state"]),
                        last_review_at=r["last_review_at"],
                        due_at=r["due_at"],
                    )
                    for r in (dict(zip(state_names, row)) for row in cur.fetchall())
                }

                graded_results: list[dict[str, Any]] = []
                correct_count = 0
                primary_node: str | None = None

                for att in parsed_attempts:
                    item = items_by_id[att.item_id]
                    if primary_node is None and item.get("soul_tree_node"):
                        primary_node = str(item["soul_tree_node"])
                    payload = item.get("payload") or {}
                    expected_str = None
                    response_str = att.response
                    error_tags: list[str] = []
                    confused_with: str | None = None
                    stroke_eval_dict: dict[str, Any] | None = None

                    if att.user_strokes is not None and payload.get("strokes"):
                        try:
                            ev = strokes.evaluate_handwriting(att.user_strokes, payload["strokes"])
                        except ValueError as exc:
                            raise ValueError(f"invalid strokes for {att.item_id}: {exc}") from exc
                        correct = bool(ev.correct)
                        error_tags = list(ev.error_tags)
                        expected_str = str(payload.get("glyph") or "")
                        response_str = response_str or f"{len(att.user_strokes)} strokes"
                        stroke_eval_dict = {
                            "correct": ev.correct,
                            "score": ev.score,
                            "expected_count": ev.expected_count,
                            "actual_count": ev.actual_count,
                            "error_tags": ev.error_tags,
                            "feedback": ev.feedback,
                        }
                    elif item["kind"] == "morphology" and att.form_id:
                        paradigm_name = str(payload["paradigm"])
                        inf = morphology.inflect(
                            str(payload["lemma"]),
                            str(payload["reading"]),
                            paradigm_name,
                            morph_rules[paradigm_name],
                            att.form_id,
                        )
                        accepted = [inf.surface]
                        if inf.inflected_reading and inf.inflected_reading not in accepted:
                            accepted.append(inf.inflected_reading)
                        res = morphology.grade_answer(
                            accepted,
                            att.response or "",
                            default_error_tag="conjugation",
                        )
                        correct = bool(res.correct)
                        expected_str = inf.surface
                        error_tags = list(res.error_tags)
                        confused_with = res.confused_with
                    elif item["kind"] == "passage":
                        questions = list(payload.get("questions") or [])
                        if questions:
                            raw_idx = (att.form_id or "0").strip()
                            if raw_idx.startswith("q") and raw_idx[1:].isdigit():
                                q_idx = int(raw_idx[1:])
                            elif raw_idx.isdigit():
                                q_idx = int(raw_idx)
                            else:
                                raise ValueError(f"invalid question form_id {att.form_id!r} for {att.item_id}")
                            if q_idx < 0 or q_idx >= len(questions):
                                raise ValueError(f"question index {q_idx} out of range for {att.item_id}")
                            accepted = list((questions[q_idx] or {}).get("accepted") or [])
                        else:
                            accepted = list(payload.get("accepted") or [])
                        if not accepted:
                            raise HTTPException(
                                status_code=422,
                                detail=f"Item {att.item_id} has no answer key configured.",
                            )
                        res = morphology.grade_answer(
                            accepted,
                            att.response or "",
                            default_error_tag="reading_comprehension",
                        )
                        correct = bool(res.correct)
                        expected_str = accepted[0]
                        error_tags = list(res.error_tags)
                        confused_with = res.confused_with
                    else:
                        accepted = list(payload.get("accepted") or [])
                        if not accepted:
                            raise HTTPException(
                                status_code=422,
                                detail=f"Item {att.item_id} has no answer key configured.",
                            )
                        distractors = list(payload.get("distractors") or [])
                        res = morphology.grade_answer(
                            accepted,
                            att.response or "",
                            distractors=distractors,
                            default_error_tag=f"{item['kind']}_recall",
                        )
                        correct = bool(res.correct)
                        expected_str = accepted[0]
                        error_tags = list(res.error_tags)
                        confused_with = res.confused_with

                    if correct:
                        correct_count += 1

                    effective_rating = att.rating if att.rating is not None else (fsrs.GOOD if correct else fsrs.AGAIN)
                    prev_state = states_by_id.get(att.item_id, fsrs.CardState())
                    next_state = fsrs.schedule(prev_state, effective_rating, now)
                    states_by_id[att.item_id] = next_state

                    cur.execute(
                        """
                        insert into bhasa.fsrs_state
                            (owner_id, pack_id, item_id, modality, stability, difficulty,
                             reps, lapses, state, last_review_at, due_at, updated_at)
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        on conflict (owner_id, pack_id, item_id, modality) do update set
                            stability = excluded.stability,
                            difficulty = excluded.difficulty,
                            reps = excluded.reps,
                            lapses = excluded.lapses,
                            state = excluded.state,
                            last_review_at = excluded.last_review_at,
                            due_at = excluded.due_at,
                            updated_at = excluded.updated_at
                        """,
                        (
                            owner_key,
                            pack_id,
                            att.item_id,
                            modality,
                            next_state.stability,
                            next_state.difficulty,
                            next_state.reps,
                            next_state.lapses,
                            next_state.state,
                            next_state.last_review_at,
                            next_state.due_at,
                            now,
                        ),
                    )
                    cur.execute(
                        """
                        insert into bhasa.attempts
                            (session_id, owner_id, pack_id, item_id, modality, prompt_variant,
                             expected, response, correct, rating, hint_used, latency_ms,
                             error_tags, confused_with, created_at)
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            sid,
                            owner_key,
                            pack_id,
                            att.item_id,
                            modality,
                            att.form_id or "default",
                            expected_str,
                            response_str,
                            correct,
                            effective_rating,
                            att.hint_used,
                            att.latency_ms,
                            error_tags,
                            confused_with,
                            now,
                        ),
                    )
                    entry: dict[str, Any] = {
                        "item_id": att.item_id,
                        "correct": correct,
                        "expected": expected_str,
                        "rating": effective_rating,
                        "error_tags": error_tags,
                        "confused_with": confused_with,
                        "next_state": next_state.state,
                        "due_at": next_state.due_at.isoformat() if next_state.due_at else None,
                    }
                    if stroke_eval_dict is not None:
                        entry["stroke_evaluation"] = stroke_eval_dict
                    graded_results.append(entry)

                receipt = {
                    "session_id": sid,
                    "pack_id": pack_id,
                    "modality": modality,
                    "dharma_task_id": dharma_task_id,
                    "item_count": len(parsed_attempts),
                    "correct_count": correct_count,
                    "soul_tree_node": primary_node,
                    "results": graded_results,
                }
                meta_payload = {
                    "request_hash": req_hash,
                    "receipt": receipt,
                    "recorded_at": now.isoformat(),
                }
                cur.execute(
                    "update bhasa.sessions set correct_count = %s, meta = %s::jsonb where session_id = %s",
                    (correct_count, json.dumps(meta_payload, ensure_ascii=False), sid),
                )

        return receipt, False, now

    session_result, replayed, now = _with_bhasa_db(run)

    dokim_evidence: dict[str, Any] | None = None
    if emit_dokim_evidence:
        with db.cursor() as cur:
            dokim_evidence = japanese_evidence.ingest(
                cur,
                owner_id,
                "bhasa",
                {
                    "session_id": sid,
                    "external_id": sid,
                    "pack_id": pack_id,
                    "modality": modality,
                    "item_count": session_result["item_count"],
                    "correct_count": session_result["correct_count"],
                    "dharma_task_id": dharma_task_id,
                    "soul_tree_node": session_result["soul_tree_node"],
                },
                observed_at=now,
            )

    return {
        **session_result,
        "replayed": replayed,
        "dokim_evidence": dokim_evidence,
        "refresh_due_items": {
            "path": f"/api/bhasa/drill?pack={pack_id}",
            "recommended": True,
        },
    }


def bhasa_error_profile(
    credential,
    pack: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Read the learner's Bhasa diagnostic error profile (modalities, top error tags,
    confused pairs, weak items, known item IDs, due count, active pins, and exam
    readiness hints). Use this to tutor weak spots or plan focused drills. Requires read."""
    _bhasa_db, diagnostics, *_ = _import_bhasa()
    return _owner_read(
        credential,
        lambda owner_id: _with_bhasa_db(
            lambda conn: diagnostics.build_error_profile(
                conn,
                owner_id=_owner_key(owner_id),
                pack_id=pack,
                limit=limit,
            )
        ),
    )


def bhasa_pin_focus(
    credential,
    pack_id: str,
    target_kind: Literal["item", "error_tag", "grammar", "level", "modality"],
    target_id: str,
    reason: str = "",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Pin a focus target (item, error_tag, grammar, level, or modality) into the
    learner's Bhasa drill queue so upcoming sessions prioritize it. Requires manage."""
    del request_id
    with db.cursor() as cur:
        ident = connections.authorize(cur, credential, "manage")
        owner_id = connections.owner_id()
    source = "owner" if "confirm" in (ident.get("permissions") or ()) else "guide"
    owner_key = _owner_key(owner_id)

    def run(conn):
        exists = _rows(conn, "select pack_id from bhasa.packs where pack_id = %s", (pack_id,))
        if not exists:
            raise NotFound(f"Unknown Bhasa pack: {pack_id}")
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into bhasa.focus_pins
                        (owner_id, pack_id, target_kind, target_id, reason, source, active)
                    values (%s, %s, %s, %s, %s, %s, true)
                    returning pin_id, owner_id, pack_id, target_kind, target_id, reason, source, active, created_at
                    """,
                    (owner_key, pack_id, target_kind, target_id, reason, source),
                )
                row = cur.fetchone()
                names = [d[0] for d in cur.description]
        return dict(zip(names, row))

    return _with_bhasa_db(run)


def resolve_bhasa_pin(credential, pin_id: int) -> dict[str, Any]:
    """Mark an active Bhasa focus pin as resolved. Requires manage."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "manage")
        owner_id = connections.owner_id()
    owner_key = _owner_key(owner_id)

    def run(conn):
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update bhasa.focus_pins
                    set active = false, resolved_at = now()
                    where pin_id = %s and owner_id = %s
                    returning pin_id, active, resolved_at
                    """,
                    (pin_id, owner_key),
                )
                row = cur.fetchone()
        if row is None:
            raise NotFound(f"Unknown Bhasa focus pin: {pin_id}")
        return {"pin_id": row[0], "active": row[1], "resolved_at": row[2]}

    return _with_bhasa_db(run)


_PACK_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")


def get_bhasa_pack_materials(
    credential,
    pack_id: str,
    kind: str | None = None,
    level: str | None = None,
    include_annotated: bool = True,
) -> dict[str, Any]:
    """Return a versioned Bhasa pack study-materials bundle (manifest, items, known IDs,
    annotated passages, audio asset URLs, and owner FSRS summary). Requires read."""
    _bhasa_db, diagnostics, *_ = _import_bhasa()

    def act(owner_id: int):
        owner_key = _owner_key(owner_id)

        def run(conn):
            pack_rows = _rows(
                conn,
                """
                select pack_id, locale, version, title, content_hash, manifest, updated_at
                from bhasa.packs
                where pack_id = %s
                """,
                (pack_id,),
            )
            if not pack_rows:
                raise NotFound(f"Unknown Bhasa pack: {pack_id}")
            pack_meta = pack_rows[0]

            clauses = ["pack_id = %s"]
            params: list[Any] = [pack_id]
            if kind:
                clauses.append("kind = %s")
                params.append(kind)
            if level:
                clauses.append("level = %s")
                params.append(level)

            items = _rows(
                conn,
                f"""
                select pack_id, item_id, kind, level, soul_tree_node, payload, updated_at
                from bhasa.items
                where {' and '.join(clauses)}
                order by level, item_id
                """,
                params,
            )

            known_rows = _rows(
                conn,
                """
                select distinct item_id
                from bhasa.fsrs_state
                where owner_id = %s and pack_id = %s and state = 'review' and stability >= %s
                order by item_id
                """,
                (owner_key, pack_id, diagnostics.STABLE_KNOWN_DAYS),
            )
            known_item_ids = [str(r["item_id"]) for r in known_rows]

            state_rows = _rows(
                conn,
                """
                select item_id, modality, stability, difficulty, reps, lapses, state, due_at
                from bhasa.fsrs_state
                where owner_id = %s and pack_id = %s
                order by item_id, modality
                """,
                (owner_key, pack_id),
            )
            fsrs_summary: dict[str, list[dict[str, Any]]] = {}
            for s in state_rows:
                fsrs_summary.setdefault(str(s["item_id"]), []).append(
                    {
                        "modality": s["modality"],
                        "state": s["state"],
                        "reps": int(s["reps"]),
                        "lapses": int(s["lapses"]),
                        "stability": float(s["stability"]),
                        "difficulty": float(s["difficulty"]),
                        "due_at": s["due_at"].isoformat() if s["due_at"] else None,
                    }
                )

            enriched_items: list[dict[str, Any]] = []
            for item in items:
                entry = dict(item)
                payload = dict(entry.get("payload") or {})
                if item["kind"] == "passage" and include_annotated:
                    entry["annotated"] = diagnostics.annotate_passage_for_learner(payload, known_item_ids)
                if item["kind"] == "audio" and payload.get("audio_file"):
                    entry["asset_url"] = f"/api/bhasa/packs/{pack_id}/assets/{payload['audio_file']}"
                enriched_items.append(entry)

            return {
                "pack_id": pack_meta["pack_id"],
                "locale": pack_meta["locale"],
                "version": pack_meta["version"],
                "title": pack_meta["title"],
                "content_hash": pack_meta["content_hash"],
                "bundle_version": f"{pack_meta['version']}:{pack_meta['content_hash']}",
                "updated_at": pack_meta["updated_at"],
                "manifest": pack_meta.get("manifest") or {},
                "known_item_ids": known_item_ids,
                "item_count": len(enriched_items),
                "items": enriched_items,
                "fsrs_summary": fsrs_summary,
            }

        return _with_bhasa_db(run)

    return _owner_read(credential, act)


async def get_bhasa_pack_asset_endpoint(request: Request):
    """Serve a static pack asset (e.g. local reference WAV) after read authorization."""
    cred = credential_of(request)
    try:
        with db.cursor() as cur:
            connections.authorize(cur, cred, "read")
    except PermissionError as exc:
        return JSONResponse({"error": str(exc) or "Not permitted"}, status_code=403)

    pack_id = str(request.path_params.get("pack_id") or "")
    asset_path = str(request.path_params.get("asset_path") or "")
    if not _PACK_SLUG_RE.match(pack_id) or not asset_path or asset_path == "pack.yaml":
        return JSONResponse({"error": "Pack asset not found"}, status_code=404)
    rel = Path(asset_path)
    if rel.is_absolute() or ".." in rel.parts:
        return JSONResponse({"error": "Pack asset not found"}, status_code=404)

    _bhasa_db, _diag, _fsrs, _morph, packs, _strokes = _import_bhasa()
    pack_root = (packs.PACKS_DIR / pack_id).resolve()
    resolved = (pack_root / rel).resolve()
    if not resolved.is_relative_to(pack_root) or not resolved.is_file():
        return JSONResponse({"error": "Pack asset not found"}, status_code=404)

    return FileResponse(
        resolved,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _mined_row_with_review_card(row: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(row)
    target_due = out.pop("target_due_at", None)
    target_state = out.pop("target_state", None)
    out["review_card"] = {
        "card_id": f"mined:{out['id']}",
        "prompt": out["sentence"],
        "reading": out.get("reading"),
        "translation": out.get("translation"),
        "source_ref": out.get("source_ref") or "",
        "target_item_id": out.get("target_item_id"),
        "reviewable": True,
        "target_state": target_state,
        "target_due_at": target_due.isoformat() if target_due else None,
    }
    return out


def list_bhasa_mined_sentences(
    credential,
    pack: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """List the owner's saved mined sentences as reviewable cards. Requires read."""
    def act(owner_id: int):
        owner_key = _owner_key(owner_id)
        clauses = ["m.owner_id = %s"]
        params: list[Any] = [owner_key]
        if pack:
            clauses.append("m.pack_id = %s")
            params.append(pack)

        def run(conn):
            rows = _rows(
                conn,
                f"""
                select m.id,
                       m.owner_id,
                       m.pack_id,
                       m.source_ref,
                       m.sentence,
                       m.reading,
                       m.translation,
                       m.target_item_id,
                       m.created_at,
                       s.state as target_state,
                       s.due_at as target_due_at
                from bhasa.mined_sentences m
                left join lateral (
                    select state, due_at
                    from bhasa.fsrs_state fs
                    where fs.owner_id = m.owner_id
                      and fs.pack_id = m.pack_id
                      and fs.item_id = m.target_item_id
                    order by fs.due_at asc
                    limit 1
                ) s on m.target_item_id is not null
                where {' and '.join(clauses)}
                order by m.created_at desc, m.id desc
                limit %s
                """,
                [*params, limit],
            )
            items = [_mined_row_with_review_card(r) for r in rows]
            return {"count": len(items), "items": items}

        return _with_bhasa_db(run)

    return _owner_read(credential, act)


def create_bhasa_mined_sentence(
    credential,
    pack_id: str,
    sentence: str,
    reading: str | None = None,
    translation: str | None = None,
    source_ref: str = "",
    target_item_id: str | None = None,
) -> dict[str, Any]:
    """Save a mined sentence for the owner without modifying shared pack data. Requires manage."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "manage")
        owner_id = connections.owner_id()
    owner_key = _owner_key(owner_id)
    cleaned_sentence = sentence.strip()
    if not cleaned_sentence:
        raise ValueError("sentence must not be empty")

    def run(conn):
        pack_rows = _rows(conn, "select pack_id from bhasa.packs where pack_id = %s", (pack_id,))
        if not pack_rows:
            raise NotFound(f"Unknown Bhasa pack: {pack_id}")
        if target_item_id is not None:
            item_rows = _rows(
                conn,
                "select item_id from bhasa.items where pack_id = %s and item_id = %s",
                (pack_id, target_item_id),
            )
            if not item_rows:
                raise NotFound(f"Unknown item {target_item_id!r} in pack {pack_id!r}")

        # _rows rolls back after each read. Keep this lookup and insert in one
        # transaction so a second device cannot insert the same sentence twice.
        with conn:
            with conn.cursor() as cur:
                cur.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"bhasa:mine:{owner_key}:{pack_id}",))
                cur.execute(
                    """
                    select id, owner_id, pack_id, source_ref, sentence, reading, translation, target_item_id, created_at
                    from bhasa.mined_sentences
                    where owner_id = %s and pack_id = %s and sentence = %s
                    order by id asc
                    limit 1
                    """,
                    (owner_key, pack_id, cleaned_sentence),
                )
                existing = cur.fetchone()
                if existing:
                    names = [d[0] for d in cur.description]
                    return {**_mined_row_with_review_card(dict(zip(names, existing))), "duplicate": True}

                cur.execute(
                    """
                    insert into bhasa.mined_sentences
                        (owner_id, pack_id, source_ref, sentence, reading, translation, target_item_id)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    returning id, owner_id, pack_id, source_ref, sentence, reading, translation, target_item_id, created_at
                    """,
                    (owner_key, pack_id, source_ref, cleaned_sentence, reading, translation, target_item_id),
                )
                row = cur.fetchone()
                names = [d[0] for d in cur.description]
        return {**_mined_row_with_review_card(dict(zip(names, row))), "duplicate": False}

    return _with_bhasa_db(run)


def delete_bhasa_mined_sentence(credential, sentence_id: int) -> dict[str, Any]:
    """Delete an owner's saved mined sentence. Requires manage."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "manage")
        owner_id = connections.owner_id()
    owner_key = _owner_key(owner_id)

    def run(conn):
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "delete from bhasa.mined_sentences where id = %s and owner_id = %s returning id",
                    (sentence_id, owner_key),
                )
                row = cur.fetchone()
        if row is None:
            raise NotFound(f"Unknown Bhasa mined sentence: {sentence_id}")
        return {"id": int(row[0]), "deleted": True}

    return _with_bhasa_db(run)


BHASA_RESPONSE_SCHEMAS: dict[str, dict[str, Any]] = {
    "BhasaPackInfo": {"type": "object", "additionalProperties": True},
    "BhasaPackMaterials": {
        "type": "object",
        "required": ["pack_id", "locale", "version", "title", "content_hash", "bundle_version", "items"],
        "properties": {
            "pack_id": {"type": "string"},
            "locale": {"type": "string"},
            "version": {"type": "string"},
            "title": {"type": "string"},
            "content_hash": {"type": "string"},
            "bundle_version": {"type": "string"},
            "known_item_ids": {"type": "array", "items": {"type": "string"}},
            "item_count": {"type": "integer"},
            "items": {"type": "array", "items": {"type": "object"}},
            "fsrs_summary": {"type": "object"},
        },
        "additionalProperties": True,
    },
    "BhasaMinedSentence": {
        "type": "object",
        "required": ["id", "pack_id", "sentence", "review_card"],
        "properties": {
            "id": {"type": "integer"},
            "pack_id": {"type": "string"},
            "sentence": {"type": "string"},
            "reading": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "translation": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "source_ref": {"type": "string"},
            "target_item_id": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "duplicate": {"type": "boolean"},
            "review_card": {"type": "object"},
        },
        "additionalProperties": True,
    },
    "BhasaMinedSentenceList": {
        "type": "object",
        "required": ["count", "items"],
        "properties": {
            "count": {"type": "integer"},
            "items": {"type": "array", "items": {"$ref": "#/components/schemas/BhasaMinedSentence"}},
        },
        "additionalProperties": True,
    },
    "BhasaMinedSentenceDeleted": {
        "type": "object",
        "required": ["id", "deleted"],
        "properties": {"id": {"type": "integer"}, "deleted": {"type": "boolean"}},
        "additionalProperties": True,
    },
    "BhasaPackSyncResult": {"type": "object", "additionalProperties": True},
    "BhasaDrillQueue": {"type": "object", "additionalProperties": True},
    "BhasaSessionResult": {
        "type": "object",
        "required": ["session_id", "replayed", "pack_id", "modality", "item_count", "correct_count", "results"],
        "properties": {
            "session_id": {"type": "string"},
            "replayed": {"type": "boolean"},
            "pack_id": {"type": "string"},
            "modality": {"type": "string"},
            "item_count": {"type": "integer"},
            "correct_count": {"type": "integer"},
            "results": {"type": "array", "items": {"type": "object"}},
            "dokim_evidence": {"anyOf": [{"type": "object"}, {"type": "null"}]},
            "refresh_due_items": {"type": "object"},
        },
        "additionalProperties": True,
    },
    "BhasaErrorProfile": {"type": "object", "additionalProperties": True},
    "BhasaFocusPin": {"type": "object", "additionalProperties": True},
    "BhasaFocusPinResolved": {"type": "object", "additionalProperties": True},
}


OPERATIONS = [
    Operation(
        "listBhasaPacks",
        "GET",
        "/api/bhasa/packs",
        list_bhasa_packs,
        "List installed Bhasa language packs with item counts",
        "read",
        ["BhasaPackInfo"],
        errors=(),
    ),
    Operation(
        "getBhasaPackMaterials",
        "GET",
        "/api/bhasa/packs/{pack_id}",
        get_bhasa_pack_materials,
        "Fetch versioned offline study materials and annotated passages for a Bhasa pack",
        "read",
        "BhasaPackMaterials",
        query=BhasaPackMaterialsQuery,
        errors=("404", "422"),
    ),
    Operation(
        "getBhasaPackAsset",
        "GET",
        "/api/bhasa/packs/{pack_id}/assets/{asset_path:path}",
        None,
        "Serve a local reference asset belonging to a Bhasa pack",
        "read",
        {
            "description": "Pack asset file",
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        },
        endpoint=get_bhasa_pack_asset_endpoint,
        errors=("404",),
    ),
    Operation(
        "listBhasaMinedSentences",
        "GET",
        "/api/bhasa/mined-sentences",
        list_bhasa_mined_sentences,
        "List the owner's saved mined sentences as reviewable cards",
        "read",
        "BhasaMinedSentenceList",
        query=BhasaMinedListQuery,
        errors=("422",),
    ),
    Operation(
        "createBhasaMinedSentence",
        "POST",
        "/api/bhasa/mined-sentences",
        create_bhasa_mined_sentence,
        "Save a mined sentence for the owner without modifying shared pack data",
        "manage",
        "BhasaMinedSentence",
        body=BhasaMinedCreateBody,
        status=201,
        errors=("400", "404", "422"),
    ),
    Operation(
        "deleteBhasaMinedSentence",
        "DELETE",
        "/api/bhasa/mined-sentences/{sentence_id:int}",
        delete_bhasa_mined_sentence,
        "Delete an owner's saved mined sentence",
        "manage",
        "BhasaMinedSentenceDeleted",
        errors=("404",),
    ),
    Operation(
        "syncBhasaPacks",
        "POST",
        "/api/bhasa/packs/sync",
        sync_bhasa_packs,
        "Sync declarative YAML language packs into the Bhasa database",
        "manage",
        "BhasaPackSyncResult",
        body=BhasaPacksSyncBody,
        body_required=False,
        errors=("400", "422"),
    ),
    Operation(
        "getBhasaDrill",
        "GET",
        "/api/bhasa/drill",
        get_bhasa_drill,
        "Build a bounded FSRS micro-goal drill queue for a Bhasa pack",
        "read",
        "BhasaDrillQueue",
        query=BhasaDrillQuery,
        errors=("404", "422"),
    ),
    Operation(
        "submitBhasaSession",
        "POST",
        "/api/bhasa/sessions",
        submit_bhasa_session,
        "Grade a Bhasa practice session server-side, update FSRS, and emit participation-only Dokim evidence",
        "confirm",
        "BhasaSessionResult",
        body=BhasaSessionSubmitBody,
        status=201,
        errors=("400", "404", "409", "422"),
    ),
    Operation(
        "getBhasaErrorProfile",
        "GET",
        "/api/bhasa/diagnostics",
        bhasa_error_profile,
        "Read Bhasa diagnostic error profile for the learner and guiding agent",
        "read",
        "BhasaErrorProfile",
        tool="bhasa_error_profile",
        query=BhasaDiagnosticsQuery,
        errors=("422",),
    ),
    Operation(
        "createBhasaFocusPin",
        "POST",
        "/api/bhasa/pins",
        bhasa_pin_focus,
        "Pin a focus target into the learner's Bhasa drill queue",
        "manage",
        "BhasaFocusPin",
        tool="bhasa_pin_focus",
        body=BhasaPinCreateBody,
        status=201,
        errors=("404", "422"),
    ),
    Operation(
        "resolveBhasaFocusPin",
        "DELETE",
        "/api/bhasa/pins/{pin_id:int}",
        resolve_bhasa_pin,
        "Resolve an active Bhasa focus pin",
        "manage",
        "BhasaFocusPinResolved",
        errors=("404",),
    ),
]

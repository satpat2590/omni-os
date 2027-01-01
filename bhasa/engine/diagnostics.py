"""Diagnostic Error Profile aggregator, graded reader annotator, and DB drill builder."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import fsrs, morphology

STABLE_KNOWN_DAYS = 7.0
EXAM_READINESS_THRESHOLD = 80.0


def _rows(conn, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r)) for r in cur.fetchall()]
    conn.rollback()
    return rows


def annotate_passage_for_learner(
    passage_payload: Mapping[str, Any],
    known_item_ids: Iterable[str],
) -> Dict[str, Any]:
    """Annotate graded reader tokens, hiding glosses for items the learner has stabilized."""
    known_set = set(known_item_ids)
    annotated_tokens: List[Dict[str, Any]] = []
    known_count = 0
    for tok in passage_payload.get("tokens") or []:
        tok_item_id = tok.get("item_id")
        is_known = bool(tok_item_id and tok_item_id in known_set)
        if is_known:
            known_count += 1
        annotated_tokens.append({**dict(tok), "known": is_known, "show_gloss": not is_known})
    total = len(annotated_tokens)
    return {
        **dict(passage_payload),
        "tokens": annotated_tokens,
        "known_token_ratio": round(known_count / total, 3) if total else 0.0,
    }


def build_error_profile(
    conn,
    *,
    owner_id: str = "default",
    pack_id: Optional[str] = None,
    limit: int = 10,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Aggregate structured Bhasa diagnostics for the learner and the Atma Guiding Agent."""
    ts = now if now is not None else datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    clauses = ["owner_id = %s"]
    params: List[Any] = [owner_id]
    if pack_id:
        clauses.append("pack_id = %s")
        params.append(pack_id)
    where = "where " + " and ".join(clauses)

    modalities = _rows(
        conn,
        f"""
        select owner_id, pack_id, modality, total_attempts, correct_attempts,
               hint_attempts, accuracy, last_attempt_at
        from bhasa.error_diagnostics
        {where}
        order by pack_id, modality
        """,
        params,
    )

    top_error_tags = _rows(
        conn,
        f"""
        select pack_id, tag, count(*)::integer as count
        from bhasa.attempts, unnest(error_tags) as tag
        {where} and not correct
        group by pack_id, tag
        order by count desc, pack_id, tag
        limit %s
        """,
        [*params, limit],
    )

    confused_pairs = _rows(
        conn,
        f"""
        select pack_id, item_id, confused_with, count(*)::integer as count
        from bhasa.attempts
        {where} and not correct and confused_with is not null
        group by pack_id, item_id, confused_with
        order by count desc, pack_id, item_id, confused_with
        limit %s
        """,
        [*params, limit],
    )

    weak_items = _rows(
        conn,
        f"""
        select pack_id,
               item_id,
               count(*)::integer as total_attempts,
               sum(case when not correct then 1 else 0 end)::integer as misses,
               round(
                   100.0 * sum(case when correct then 1 else 0 end) / nullif(count(*), 0),
                   1
               ) as accuracy
        from bhasa.attempts
        {where}
        group by pack_id, item_id
        having sum(case when not correct then 1 else 0 end) > 0
        order by accuracy asc, misses desc, pack_id, item_id
        limit %s
        """,
        [*params, limit],
    )

    known_rows = _rows(
        conn,
        f"""
        select distinct item_id
        from bhasa.fsrs_state
        {where} and state = 'review' and stability >= %s
        order by item_id
        """,
        [*params, STABLE_KNOWN_DAYS],
    )
    known_item_ids = [str(r["item_id"]) for r in known_rows]

    learned_rows = _rows(
        conn,
        f"""
        select distinct item_id
        from bhasa.fsrs_state
        {where} and state = 'review'
        order by item_id
        """,
        params,
    )
    learned_item_ids = [str(r["item_id"]) for r in learned_rows]

    due_rows = _rows(
        conn,
        f"""
        select count(*)::integer as due_count
        from bhasa.fsrs_state
        {where} and state <> 'new' and due_at <= %s
        """,
        [*params, ts],
    )
    due_count = int(due_rows[0]["due_count"]) if due_rows else 0

    active_pins = _rows(
        conn,
        f"""
        select pin_id, owner_id, pack_id, target_kind, target_id, reason, source, created_at
        from bhasa.focus_pins
        {where} and active
        order by created_at desc, pin_id desc
        limit %s
        """,
        [*params, limit],
    )

    pack_filter = "where i.pack_id = %s" if pack_id else ""
    pack_args: List[Any] = [pack_id] if pack_id else []
    readiness_rows = _rows(
        conn,
        f"""
        select i.pack_id,
               i.level,
               count(distinct i.item_id)::integer as total_items,
               count(distinct case
                   when s.state = 'review' and s.stability >= %s then i.item_id
               end)::integer as stable_items,
               count(distinct case
                   when s.state = 'review' then i.item_id
               end)::integer as learned_items
        from bhasa.items i
        left join bhasa.fsrs_state s
               on s.owner_id = %s
              and s.pack_id = i.pack_id
              and s.item_id = i.item_id
        {pack_filter}
        group by i.pack_id, i.level
        order by i.pack_id, i.level
        """,
        [STABLE_KNOWN_DAYS, owner_id, *pack_args],
    )

    exam_readiness_hint: List[Dict[str, Any]] = []
    for r in readiness_rows:
        total_items = int(r["total_items"])
        stable_items = int(r["stable_items"])
        learned_items = int(r["learned_items"])
        pct = round(100.0 * stable_items / total_items, 1) if total_items else 0.0
        ready = total_items > 0 and pct >= EXAM_READINESS_THRESHOLD
        note = (
            "Practice stability meets readiness hint; sit an Atma Level Exam to verify stage progression."
            if ready
            else "Keep practicing due items; Atma Level Exams remain the verified stage gate."
        )
        exam_readiness_hint.append(
            {
                "pack_id": r["pack_id"],
                "level": r["level"],
                "total_items": total_items,
                "stable_items": stable_items,
                "learned_items": learned_items,
                "readiness_pct": pct,
                "ready_for_atma_exam": ready,
                "note": note,
            }
        )

    return {
        "owner_id": owner_id,
        "pack_id": pack_id,
        "modalities": modalities,
        "top_error_tags": top_error_tags,
        "confused_pairs": confused_pairs,
        "weak_items": weak_items,
        "known_item_ids": known_item_ids,
        "learned_item_ids": learned_item_ids,
        "due_count": due_count,
        "active_pins": active_pins,
        "exam_readiness_hint": exam_readiness_hint,
    }


def build_drill_queue_from_db(
    conn,
    *,
    pack_id: str,
    owner_id: str = "default",
    modality: Optional[str] = None,
    level: Optional[str] = None,
    limit: int = 10,
    max_new: int = 5,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a bounded deterministic drill queue from Postgres state for one pack."""
    ts = now if now is not None else datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    pack_rows = _rows(
        conn,
        "select pack_id, locale, version, title, manifest from bhasa.packs where pack_id = %s",
        (pack_id,),
    )
    if not pack_rows:
        raise ValueError(f"pack {pack_id!r} is not synced into Postgres; run `bhasa packs sync`")
    pack_meta = pack_rows[0]
    manifest = pack_meta.get("manifest") or {}
    levels = list(manifest.get("levels") or [])
    morph_rules = dict(manifest.get("morphology_rules") or {})

    item_clauses = ["pack_id = %s"]
    item_params: List[Any] = [pack_id]
    if level:
        item_clauses.append("level = %s")
        item_params.append(level)
    items = _rows(
        conn,
        f"""
        select pack_id, item_id, kind, level, soul_tree_node, payload
        from bhasa.items
        where {' and '.join(item_clauses)}
        order by level, item_id
        """,
        item_params,
    )
    # The roadmap is the teaching order, so new cards are introduced in it.
    taught = [
        iid
        for stage in manifest.get("roadmap") or []
        for unit in stage.get("units") or []
        for iid in unit.get("item_ids") or []
    ]
    position = {iid: n for n, iid in enumerate(taught)}
    items.sort(key=lambda item: position.get(item["item_id"], len(position)))

    state_clauses = ["owner_id = %s", "pack_id = %s"]
    state_params: List[Any] = [owner_id, pack_id]
    if modality:
        state_clauses.append("modality = %s")
        state_params.append(modality)
    state_rows = _rows(
        conn,
        f"""
        select item_id, modality, stability, difficulty, reps, lapses, state, last_review_at, due_at
        from bhasa.fsrs_state
        where {' and '.join(state_clauses)}
        order by item_id, due_at asc
        """,
        state_params,
    )
    states_by_item: Dict[str, fsrs.CardState] = {}
    for s in state_rows:
        key = str(s["item_id"])
        if key not in states_by_item:
            states_by_item[key] = fsrs.CardState(
                stability=float(s["stability"]),
                difficulty=float(s["difficulty"]),
                reps=int(s["reps"]),
                lapses=int(s["lapses"]),
                state=str(s["state"]),
                last_review_at=s["last_review_at"],
                due_at=s["due_at"],
            )

    active_pins = _rows(
        conn,
        """
        select target_kind, target_id, reason, source
        from bhasa.focus_pins
        where owner_id = %s and pack_id = %s and active
        order by created_at desc, pin_id desc
        """,
        (owner_id, pack_id),
    )

    queue = fsrs.select_due_queue(
        items,
        states_by_item,
        levels=levels,
        active_pins=active_pins,
        modality=modality,
        now=ts,
        limit=limit,
        max_new=max_new,
    )

    # Expand morphology items into concrete prompt previews.
    for entry in queue:
        item = entry["item"]
        if item.get("kind") == "morphology":
            payload = item.get("payload") or {}
            paradigm_name = payload.get("paradigm")
            if paradigm_name in morph_rules:
                p_spec = morph_rules[paradigm_name]
                forms = payload.get("forms") or list((p_spec.get("forms") or {}).keys())
                if forms:
                    inf = morphology.inflect(
                        str(payload["lemma"]),
                        str(payload["reading"]),
                        str(paradigm_name),
                        p_spec,
                        str(forms[0]),
                    )
                    entry["drill_preview"] = {
                        "form_id": inf.form_id,
                        "label": inf.label,
                        "prompt": f"{inf.lemma} ({payload.get('meaning', '')}) -> {inf.label}",
                        "expected_surface": inf.surface,
                        "expected_reading": inf.inflected_reading,
                    }

    return {
        "pack_id": pack_id,
        "owner_id": owner_id,
        "modality": modality,
        "level": level,
        "count": len(queue),
        "queue": queue,
    }

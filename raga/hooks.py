"""Optional Atma / Soul Tree hook candidates from Raga rhythm jobs.

Disabled unless the caller passes ``hooks=True`` or ``RAGA_SOUL_TREE_HOOKS`` is a truthy
value. Candidates stay in ``raga.hook_candidates``. This module never imports Atma, never
opens Atma's database, and never treats casual listening as Music practice.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence

TRUTHY = {"1", "true", "yes", "on"}
# Language-tagged long-form items are the only MVP hook. Casual music plays emit nothing.
HOOK_KIND = "language_immersion"
NODE_HINT = None  # Atma decides; Raga does not bind a Music node.


def enabled(flag: bool = False, env: Optional[Mapping[str, str]] = None) -> bool:
    if flag:
        return True
    env = os.environ if env is None else env
    return env.get("RAGA_SOUL_TREE_HOOKS", "").strip().lower() in TRUTHY


def candidates_for_day(conn, provider: str, day) -> List[Dict[str, Any]]:
    """Return hook payloads for language-tagged items played on ``day`` (UTC).

    A play of an untagged track is casual listening and is omitted.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            select p.item_type, p.item_id, i.name, t.tag,
                   count(*) as plays,
                   sum(coalesce(p.duration_ms, 0)) as listened_ms
            from raga.plays p
            join raga.item_tags t
              on t.provider = p.provider and t.item_type = p.item_type and t.item_id = p.item_id
            left join raga.items i
              on i.provider = p.provider and i.item_type = p.item_type and i.item_id = p.item_id
            where p.provider = %s
              and (p.played_at at time zone 'utc')::date = %s
              and t.tag like 'lang:%%'
            group by p.item_type, p.item_id, i.name, t.tag
            order by p.item_id, t.tag
            """,
            (provider, day),
        )
        rows = cur.fetchall()
    conn.rollback()
    out: List[Dict[str, Any]] = []
    for item_type, item_id, name, tag, plays, listened_ms in rows:
        out.append({
            "kind": HOOK_KIND,
            "node_hint": NODE_HINT,
            "evidence": {
                "provider": provider,
                "day": str(day),
                "item_type": item_type,
                "item_id": item_id,
                "name": name,
                "tag": tag,
                "plays": int(plays),
                "listened_ms": int(listened_ms or 0),
            },
        })
    return out


def write_candidates(conn, run_id: int, provider: str, payloads: Sequence[Mapping[str, Any]]) -> int:
    if not payloads:
        return 0
    with conn.cursor() as cur:
        for payload in payloads:
            cur.execute(
                """
                insert into raga.hook_candidates (run_id, provider, kind, node_hint, evidence)
                values (%s, %s, %s, %s, %s::jsonb)
                """,
                (run_id, provider, payload["kind"], payload.get("node_hint"),
                 json.dumps(payload["evidence"])),
            )
    return len(payloads)

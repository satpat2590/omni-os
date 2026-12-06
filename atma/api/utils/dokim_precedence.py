"""Dokim cross-provider precedence registry and resolution (OMNI-143).

Manages ``public.dokim_provider_precedence`` and resolves the effective provider ranking
for a task along:
1. Task-level override in ``tasks.verification.provider_precedence``
2. Most-specific enabled Soul Tree subtree in ``public.dokim_provider_precedence``
3. Owner default (``subtree_slug = '*'``) in ``public.dokim_provider_precedence``

At each specificity level, an exact ``record_type`` match (e.g. ``'workout'``) takes
precedence over the wildcard ``record_type = '*'``.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import dokim_rules
from .db import Database, db as default_db

VALID_PRECEDENCE_MODES = frozenset({"fallback", "strict"})


def normalize_precedence_subtree(slug: Optional[str]) -> str:
    """Normalize a subtree slug for precedence rules, preserving ``'*'`` as global default."""
    if slug is None:
        return "*"
    raw = str(slug).strip()
    if not raw or raw == "*":
        return "*"
    return dokim_rules.normalize_subtree_slug(raw)


def normalize_record_type(record_type: Optional[str]) -> str:
    """Normalize a canonical record type, defaulting empty/``'*'`` to ``'*'``."""
    if record_type is None:
        return "*"
    raw = str(record_type).strip().lower()
    if not raw or raw == "*":
        return "*"
    return raw


def normalize_provider_list(providers: Sequence[str]) -> List[str]:
    """Validate and deduplicate a ranked provider list while preserving order."""
    if not isinstance(providers, (list, tuple)) or not providers:
        raise ValueError("providers must be a non-empty list of provider IDs")
    out: List[str] = []
    seen: set[str] = set()
    for p in providers:
        if not isinstance(p, str) or not p.strip():
            raise ValueError("each provider in precedence list must be a non-empty string")
        clean = p.strip()
        if clean not in seen:
            seen.add(clean)
            out.append(clean)
    if not out:
        raise ValueError("providers must be a non-empty list of provider IDs")
    return out


def validate_mode(mode: Optional[str]) -> str:
    if mode is None:
        return "fallback"
    clean = str(mode).strip().lower()
    if clean not in VALID_PRECEDENCE_MODES:
        raise ValueError(f"mode must be one of {sorted(VALID_PRECEDENCE_MODES)}, got {mode!r}")
    return clean


@dataclass
class ResolvedPrecedence:
    """Effective provider precedence ranking for a task/record_type."""

    providers: List[str]
    mode: str = "fallback"
    source: str = "default"  # "task" | "subtree" | "default"
    subtree_slug: str = "*"
    record_type: str = "*"
    rule_id: Optional[int] = None

    def rank_of(self, provider_id: str) -> int:
        """Return 0-based rank of ``provider_id``, or a large sentinel if unranked."""
        try:
            return self.providers.index(provider_id)
        except ValueError:
            return len(self.providers) + 1000

    def is_allowed(self, provider_id: str) -> bool:
        """Whether ``provider_id`` is permitted under this precedence rule."""
        if not self.providers:
            return True
        if self.mode == "strict":
            return provider_id == self.providers[0]
        return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "providers": list(self.providers),
            "mode": self.mode,
            "source": self.source,
            "subtree_slug": self.subtree_slug,
            "record_type": self.record_type,
            "rule_id": self.rule_id,
        }


def _query_rows(
    sql_text: str,
    params: Tuple[Any, ...],
    *,
    database: Optional[Database],
    cursor=None,
) -> List[Dict[str, Any]]:
    if cursor is not None:
        cursor.execute(sql_text, params)
        return [dict(r) for r in cursor.fetchall()]
    conn = default_db if database is None else database
    return conn.query(sql_text, params)


def list_provider_precedence(
    owner_id: int = 1,
    *,
    subtree_slug: Optional[str] = None,
    record_type: Optional[str] = None,
    enabled_only: bool = False,
    database: Optional[Database] = None,
    cursor=None,
) -> List[Dict[str, Any]]:
    """List configured provider precedence rules from ``public.dokim_provider_precedence``."""
    clauses = ["owner_id = %s"]
    params: List[Any] = [int(owner_id)]
    if subtree_slug is not None and str(subtree_slug).strip():
        clauses.append("subtree_slug = %s")
        params.append(normalize_precedence_subtree(subtree_slug))
    if record_type is not None and str(record_type).strip():
        clauses.append("record_type = %s")
        params.append(normalize_record_type(record_type))
    if enabled_only:
        clauses.append("enabled = TRUE")

    return _query_rows(
        "SELECT id, owner_id, subtree_slug, record_type, providers, mode, enabled, created_at, updated_at "
        "FROM public.dokim_provider_precedence "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY (subtree_slug = '*') ASC, subtree_slug ASC, (record_type = '*') ASC, record_type ASC, id ASC",
        tuple(params),
        database=database,
        cursor=cursor,
    )


def upsert_provider_precedence(
    owner_id: int,
    *,
    providers: Sequence[str],
    subtree_slug: Optional[str] = "*",
    record_type: Optional[str] = "*",
    mode: str = "fallback",
    enabled: bool = True,
    database: Optional[Database] = None,
    cursor=None,
) -> Dict[str, Any]:
    """Create or update a provider precedence rule for ``(owner_id, subtree_slug, record_type)``."""
    clean_subtree = normalize_precedence_subtree(subtree_slug)
    clean_type = normalize_record_type(record_type)
    clean_providers = normalize_provider_list(providers)
    clean_mode = validate_mode(mode)

    sql_text = (
        "INSERT INTO public.dokim_provider_precedence "
        "(owner_id, subtree_slug, record_type, providers, mode, enabled) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (owner_id, subtree_slug, record_type) DO UPDATE SET "
        "providers = EXCLUDED.providers, "
        "mode = EXCLUDED.mode, "
        "enabled = EXCLUDED.enabled, "
        "updated_at = NOW() "
        "RETURNING id, owner_id, subtree_slug, record_type, providers, mode, enabled, created_at, updated_at"
    )
    params = (int(owner_id), clean_subtree, clean_type, clean_providers, clean_mode, bool(enabled))
    if cursor is not None:
        cursor.execute(sql_text, params)
        return dict(cursor.fetchone())
    conn = default_db if database is None else database
    return dict(conn.query(sql_text, params)[0])


def delete_provider_precedence(
    owner_id: int,
    precedence_id: int,
    *,
    database: Optional[Database] = None,
    cursor=None,
) -> bool:
    """Delete a provider precedence rule by id."""
    sql_text = "DELETE FROM public.dokim_provider_precedence WHERE owner_id = %s AND id = %s"
    params = (int(owner_id), int(precedence_id))
    if cursor is not None:
        cursor.execute(sql_text, params)
        return cursor.rowcount > 0
    conn = default_db if database is None else database
    with conn.cursor() as cur:
        cur.execute(sql_text, params)
        return cur.rowcount > 0


def _coerce_precedence_entry(
    entry: Any,
    *,
    default_mode: str,
    record_type: str,
) -> Optional[ResolvedPrecedence]:
    if isinstance(entry, (list, tuple)):
        return ResolvedPrecedence(
            providers=normalize_provider_list(entry),
            mode=default_mode,
            source="task",
            subtree_slug="task",
            record_type=record_type,
        )
    if isinstance(entry, Mapping) and "providers" in entry:
        mode = validate_mode(entry.get("mode", default_mode))
        return ResolvedPrecedence(
            providers=normalize_provider_list(entry["providers"]),
            mode=mode,
            source="task",
            subtree_slug="task",
            record_type=record_type,
        )
    return None


def extract_task_precedence_override(
    task: Mapping[str, Any],
    record_type: Optional[str] = None,
) -> Optional[ResolvedPrecedence]:
    """Extract an optional provider precedence override from ``tasks.verification``."""
    raw_verif = task.get("verification")
    if raw_verif is None:
        return None
    if isinstance(raw_verif, str):
        try:
            raw_verif = json.loads(raw_verif)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw_verif, Mapping):
        return None

    spec = raw_verif.get("provider_precedence")
    if spec is None:
        spec = raw_verif.get("precedence")
    if spec is None:
        return None

    req_type = normalize_record_type(record_type)

    if isinstance(spec, (list, tuple)):
        return _coerce_precedence_entry(spec, default_mode="fallback", record_type="*")

    if isinstance(spec, Mapping):
        default_mode = validate_mode(spec.get("mode", "fallback"))
        if "providers" in spec:
            return _coerce_precedence_entry(spec, default_mode=default_mode, record_type="*")
        if req_type != "*" and req_type in spec:
            hit = _coerce_precedence_entry(spec[req_type], default_mode=default_mode, record_type=req_type)
            if hit is not None:
                return hit
        if "*" in spec:
            hit = _coerce_precedence_entry(spec["*"], default_mode=default_mode, record_type="*")
            if hit is not None:
                return hit

    return None


def resolve_precedence_for_task(
    cur,
    task: Mapping[str, Any],
    owner_id: int,
    *,
    record_type: Optional[str] = None,
    ancestry: Optional[Sequence[str]] = None,
) -> Optional[ResolvedPrecedence]:
    """Resolve the effective provider precedence for ``task`` and optional ``record_type``.

    Order:
    1. Task-level override in ``tasks.verification.provider_precedence``
    2. Most-specific enabled subtree in ``public.dokim_provider_precedence``
    3. Global default (``subtree_slug = '*'``) in ``public.dokim_provider_precedence``
    """
    task_override = extract_task_precedence_override(task, record_type=record_type)
    if task_override is not None:
        return task_override

    resolved_map = resolve_precedence_map_for_task(
        cur,
        task,
        owner_id,
        record_types=[normalize_record_type(record_type)],
        ancestry=ancestry,
    )
    req_type = normalize_record_type(record_type)
    return resolved_map.get(req_type) or resolved_map.get("*")


def resolve_precedence_map_for_task(
    cur,
    task: Mapping[str, Any],
    owner_id: int,
    record_types: Sequence[str],
    *,
    ancestry: Optional[Sequence[str]] = None,
) -> Dict[str, ResolvedPrecedence]:
    """Resolve effective precedence per ``record_type`` for ``task`` in a single query."""
    clean_types = []
    for rt in record_types:
        n = normalize_record_type(rt)
        if n not in clean_types:
            clean_types.append(n)
    if "*" not in clean_types:
        clean_types.append("*")

    result: Dict[str, ResolvedPrecedence] = {}
    remaining_types: List[str] = []
    for rt in clean_types:
        override = extract_task_precedence_override(task, record_type=rt)
        if override is not None:
            result[rt] = override
        else:
            remaining_types.append(rt)

    if not remaining_types:
        return result

    if ancestry is None:
        ancestry_list = dokim_rules.task_subtree_ancestry(cur, task)
    else:
        ancestry_list = list(ancestry)

    slug_candidates = list(ancestry_list)
    if "*" not in slug_candidates:
        slug_candidates.append("*")

    type_candidates = list(remaining_types)
    if "*" not in type_candidates:
        type_candidates.append("*")

    cur.execute(
        "SELECT id, subtree_slug, record_type, providers, mode "
        "FROM public.dokim_provider_precedence "
        "WHERE owner_id = %s AND enabled = TRUE "
        "  AND subtree_slug = ANY(%s) AND record_type = ANY(%s) "
        "ORDER BY id ASC",
        (int(owner_id), slug_candidates, type_candidates),
    )
    rows = [dict(r) for r in cur.fetchall()]
    if not rows:
        return result

    subtree_rank = {slug: idx for idx, slug in enumerate(ancestry_list)}
    default_subtree_rank = len(ancestry_list)

    for rt in remaining_types:
        matching = [r for r in rows if r["record_type"] in (rt, "*")]
        if not matching:
            continue
        best = min(
            matching,
            key=lambda r: (
                subtree_rank.get(r["subtree_slug"], default_subtree_rank),
                0 if r["record_type"] == rt else 1,
                int(r["id"]),
            ),
        )
        slug = str(best["subtree_slug"])
        source = "default" if slug == "*" else "subtree"
        result[rt] = ResolvedPrecedence(
            providers=list(best["providers"]),
            mode=str(best["mode"]),
            source=source,
            subtree_slug=slug,
            record_type=str(best["record_type"]),
            rule_id=int(best["id"]),
        )

    return result


def get_provider_precedence_summary(
    owner_id: int = 1,
    *,
    database: Optional[Database] = None,
    cursor=None,
) -> Dict[str, Dict[str, Any]]:
    """Build per-provider precedence observability metadata for ``list_dokim_providers``."""
    rows = list_provider_precedence(
        owner_id=owner_id,
        enabled_only=True,
        database=database,
        cursor=cursor,
    )
    by_provider: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        providers = list(row.get("providers") or [])
        for idx, prov_id in enumerate(providers):
            by_provider.setdefault(prov_id, []).append({
                "id": int(row["id"]),
                "subtree_slug": row["subtree_slug"],
                "record_type": row["record_type"],
                "rank": idx + 1,
                "of": providers,
                "mode": row["mode"],
            })

    summary: Dict[str, Dict[str, Any]] = {}
    for prov_id, rules in by_provider.items():
        summary[prov_id] = {
            "best_rank": min(r["rank"] for r in rules),
            "rules": rules,
        }
    return summary

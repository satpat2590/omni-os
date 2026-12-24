"""Immutable versions of Dokim verification rules (migration 022).

A task's ``verification`` spec and a subtree rule's clauses used to be overwritten in place.
Each distinct spec is now a row in ``public.dokim_rule_versions``. ``version`` orders them,
``supersedes`` points at the previous row, and ``reporter`` names who wrote it. An identical
replay returns the current row, so a retry does not fork history.

The live pointer is ``tasks.verification_version`` (null when the task has no current spec) or
``dokim_subtree_rules.version``. Assessments and checks cite the row they were evaluated against
via ``version_ref``; that citation is stored with the assessment and is not rewritten later.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Mapping, Optional

from psycopg2.extras import Json

from . import dokim_rules


def _norm(value: Any) -> Any:
    """A JSON value with stable numbers, so 20 and 20.0 are the same spec."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 2**53:
            return int(value)
        return value
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, Mapping):
        return {str(key): _norm(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_norm(item) for item in value]
    return value


def _canon(value: Any) -> str:
    return json.dumps(_norm(value), sort_keys=True, separators=(",", ":"), default=str)


def _normalize_task_spec(spec: Any) -> Any:
    if spec is None:
        return None
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            return spec
    if not isinstance(spec, Mapping):
        return spec
    try:
        return dokim_rules.validate_task_verification(dict(spec))
    except ValueError:
        return _norm(spec)


def _normalize_rule(rule: Any) -> Any:
    if rule is None:
        return None
    if isinstance(rule, str):
        try:
            rule = json.loads(rule)
        except ValueError:
            return rule
    if not isinstance(rule, Mapping):
        return rule
    try:
        return dokim_rules.validate_verification_rule(dict(rule))
    except ValueError:
        return _norm(rule)


def _same_task_spec(left: Any, right: Any) -> bool:
    return _canon(_normalize_task_spec(left)) == _canon(_normalize_task_spec(right))


def _same_rule(left: Any, right: Any) -> bool:
    return _canon(_normalize_rule(left)) == _canon(_normalize_rule(right))


def content_hash(spec: Any) -> str:
    """sha256 of the normalized spec. Backfilled rows keep the md5 their migration stored."""
    return "sha256:" + hashlib.sha256(_canon(spec).encode()).hexdigest()


def version_ref(row: Mapping[str, Any]) -> dict:
    """A JSON citation of one rule version, stored on the assessment or check that used it."""
    ref = {
        "id": str(row["id"]),
        "scope": row.get("scope"),
        "version": int(row["version"]),
        "content_hash": row.get("content_hash"),
        "reporter": row.get("reporter"),
    }
    if row.get("task_id") is not None:
        ref["task_id"] = int(row["task_id"])
    if row.get("subtree_rule_id") is not None:
        ref["subtree_rule_id"] = int(row["subtree_rule_id"])
    return ref


def _public(row: Mapping[str, Any]) -> dict:
    created = row.get("created_at")
    if hasattr(created, "isoformat"):
        created = created.isoformat()
    item = version_ref(row)
    item["supersedes"] = str(row["supersedes"]) if row.get("supersedes") else None
    item["spec"] = row.get("spec")
    item["created_at"] = created
    return item


def _latest_task(cur, task_id: int):
    cur.execute(
        """SELECT * FROM public.dokim_rule_versions
            WHERE scope = 'task' AND task_id = %s
            ORDER BY version DESC LIMIT 1""",
        (int(task_id),),
    )
    return cur.fetchone()


def _latest_subtree(cur, subtree_rule_id: int):
    cur.execute(
        """SELECT * FROM public.dokim_rule_versions
            WHERE scope = 'subtree' AND subtree_rule_id = %s
            ORDER BY version DESC LIMIT 1""",
        (int(subtree_rule_id),),
    )
    return cur.fetchone()


def _task_rows(cur, task_id: int):
    cur.execute(
        """SELECT * FROM public.dokim_rule_versions
            WHERE scope = 'task' AND task_id = %s
            ORDER BY version DESC""",
        (int(task_id),),
    )
    return cur.fetchall()


def _insert(cur, *, scope, task_id, subtree_rule_id, owner_id, version, supersedes, reporter, spec):
    cur.execute(
        """INSERT INTO public.dokim_rule_versions
               (scope, task_id, subtree_rule_id, owner_id, version, supersedes, reporter, spec, content_hash)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING
           RETURNING *""",
        (
            scope,
            task_id,
            subtree_rule_id,
            int(owner_id),
            int(version),
            supersedes,
            reporter,
            Json(spec) if spec is not None else None,
            content_hash(spec),
        ),
    )
    return cur.fetchone()


def _point_task(cur, task_id: int, recorded) -> None:
    """Point the task at its live spec version. A clear (null spec) leaves the pointer null."""
    version = None
    if recorded is not None and recorded.get("spec") is not None:
        version = int(recorded["version"])
    cur.execute(
        """UPDATE public.tasks SET verification_version = %s
            WHERE id = %s AND verification_version IS DISTINCT FROM %s""",
        (version, int(task_id), version),
    )


def _point_subtree(cur, subtree_rule_id: int, recorded) -> None:
    cur.execute(
        """UPDATE public.dokim_subtree_rules SET version = %s
            WHERE id = %s AND version IS DISTINCT FROM %s""",
        (int(recorded["version"]), int(subtree_rule_id), int(recorded["version"])),
    )


def record_task(cur, task_id: int, spec, *, owner_id: int = 1, reporter: Optional[str] = None):
    """Append a task verification version, or return the current one when the spec is unchanged.

    A task that has never had a spec, and is still empty, gets no row. Clearing a spec appends
    one version whose ``spec`` is null and clears ``tasks.verification_version``.
    """
    for _ in range(3):
        latest = _latest_task(cur, task_id)
        if latest is not None and _same_task_spec(latest.get("spec"), spec):
            _point_task(cur, task_id, latest)
            return latest
        if latest is None and spec is None:
            return None
        version = int(latest["version"]) + 1 if latest is not None else 1
        supersedes = latest["id"] if latest is not None else None
        stored = spec if spec is None else _normalize_task_spec(spec)
        if not isinstance(stored, (Mapping, type(None))):
            stored = spec
        row = _insert(
            cur,
            scope="task",
            task_id=int(task_id),
            subtree_rule_id=None,
            owner_id=owner_id or 1,
            version=version,
            supersedes=supersedes,
            reporter=reporter,
            spec=stored,
        )
        if row is not None:
            _point_task(cur, task_id, row)
            return row
    latest = _latest_task(cur, task_id)
    if latest is not None:
        _point_task(cur, task_id, latest)
    return latest


def record_subtree(cur, rule_row: Mapping[str, Any], *, reporter: Optional[str] = None):
    """Append a subtree-rule version, or return the current one when the clauses are unchanged."""
    rule_id = int(rule_row["id"])
    spec = rule_row.get("rule")
    owner_id = int(rule_row.get("owner_id") or 1)
    for _ in range(3):
        latest = _latest_subtree(cur, rule_id)
        if latest is not None and _same_rule(latest.get("spec"), spec):
            _point_subtree(cur, rule_id, latest)
            return latest
        version = int(latest["version"]) + 1 if latest is not None else 1
        supersedes = latest["id"] if latest is not None else None
        stored = _normalize_rule(spec)
        row = _insert(
            cur,
            scope="subtree",
            task_id=None,
            subtree_rule_id=rule_id,
            owner_id=owner_id,
            version=version,
            supersedes=supersedes,
            reporter=reporter,
            spec=stored if isinstance(stored, Mapping) else spec,
        )
        if row is not None:
            _point_subtree(cur, rule_id, row)
            return row
    latest = _latest_subtree(cur, rule_id)
    if latest is not None:
        _point_subtree(cur, rule_id, latest)
    return latest


def history_for_task(task_id: int, *, cursor=None) -> list:
    """Every task verification version, oldest first, including a clear."""
    from .db import db

    def _read(cur):
        cur.execute(
            """SELECT * FROM public.dokim_rule_versions
                WHERE scope = 'task' AND task_id = %s
                ORDER BY version ASC""",
            (int(task_id),),
        )
        return [_public(row) for row in cur.fetchall()]

    if cursor is not None:
        return _read(cursor)
    with db.cursor() as cur:
        return _read(cur)


def _legacy_shape(spec: Any) -> Optional[dict]:
    norm = _normalize_task_spec(spec)
    if not isinstance(norm, Mapping):
        return None
    name = norm.get("verifier")
    if not isinstance(name, str) or not name.strip() or name.strip() == "manual":
        return None
    return {
        "verifier": name.strip(),
        "window_hours": norm.get("window_hours", dokim_rules.DEFAULT_WINDOW_HOURS),
        "grace_hours": norm.get("grace_hours", dokim_rules.DEFAULT_GRACE_HOURS),
        "auto_complete": norm.get("auto_complete", True),
    }


def _matches_resolved(spec: Any, policy: Mapping[str, Any]) -> bool:
    source = policy.get("source")
    if source == "task_legacy":
        return _canon(_legacy_shape(spec)) == _canon(policy.get("rule"))
    if source == "task":
        norm = _normalize_task_spec(spec)
        if not isinstance(norm, Mapping):
            return False
        auto = dokim_rules.extract_automated_rule(norm)
        return auto is not None and _same_rule(auto, policy.get("rule"))
    if source == "subtree":
        return _same_rule(spec, policy.get("rule"))
    return _same_task_spec(spec, policy)


def _find_task(cur, task_id: int, policy: Mapping[str, Any]):
    for row in _task_rows(cur, task_id):
        if _matches_resolved(row.get("spec"), policy):
            return row
    return None


def _ensure_task_column(cur, task_id: int):
    """Record v1 from the live column when a task has a spec and no version row yet."""
    if _latest_task(cur, task_id) is not None:
        return
    cur.execute(
        "SELECT assigned_to, verification FROM public.tasks WHERE id = %s",
        (int(task_id),),
    )
    task = cur.fetchone()
    if not task or task.get("verification") is None:
        return
    record_task(
        cur,
        task_id,
        task["verification"],
        owner_id=int(task["assigned_to"] or 1),
        reporter="backfill",
    )


def _cite_subtree(cur, policy: Mapping[str, Any]):
    rule_id = policy.get("subtree_rule_id")
    if rule_id is None:
        return None
    rule_id = int(rule_id)
    latest_rows_sql = """SELECT * FROM public.dokim_rule_versions
                          WHERE scope = 'subtree' AND subtree_rule_id = %s
                          ORDER BY version DESC"""
    cur.execute(latest_rows_sql, (rule_id,))
    rows = cur.fetchall()
    if not rows:
        cur.execute(
            "SELECT id, owner_id, rule FROM public.dokim_subtree_rules WHERE id = %s",
            (rule_id,),
        )
        live = cur.fetchone()
        if live is not None and _same_rule(live.get("rule"), policy.get("rule")):
            record_subtree(cur, live, reporter="backfill")
            cur.execute(latest_rows_sql, (rule_id,))
            rows = cur.fetchall()
    for row in rows:
        if _same_rule(row.get("spec"), policy.get("rule")):
            return version_ref(row)
    return None


def cite(cur, task_id: int, policy) -> Optional[dict]:
    """The version a verdict was evaluated against, or None when no stored spec matches.

    A snapshot that already names ``rule_version`` keeps that id, so a later edit cannot
    retarget a check that was queued under the previous spec.
    """
    if not isinstance(policy, Mapping) or not policy:
        return None
    frozen = policy.get("rule_version")
    if isinstance(frozen, Mapping) and frozen.get("id") and frozen.get("version") is not None:
        return dict(frozen)
    source = policy.get("source")
    if source == "subtree":
        return _cite_subtree(cur, policy)
    if source == "group":
        return None  # ships with the tree, not in this table; the policy keeps its id, revision and rule
    if source in ("task", "task_legacy"):
        found = _find_task(cur, task_id, policy)
        if found is None:
            _ensure_task_column(cur, task_id)
            found = _find_task(cur, task_id, policy)
        return version_ref(found) if found is not None else None
    found = _find_task(cur, task_id, policy)
    if found is None:
        _ensure_task_column(cur, task_id)
        found = _find_task(cur, task_id, policy)
    return version_ref(found) if found is not None else None

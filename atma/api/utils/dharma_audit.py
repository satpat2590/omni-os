"""Read-only Dharma audit for Soul Tree / Odin curation.

This module answers a narrow question: which active growth tasks look untagged, stale, or
misrouted enough to justify Soul Tree work?  It never writes task, tag, or classification rows.
The detailed report contains task text and therefore belongs outside the worktree; callers publish
only the aggregate view.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from . import governance, router
from .classifiers import SoulTreeView
from .classifiers.identity import classification_fingerprint
from .db import db

BUCKETS = (
    "untagged",
    "unresolved",
    "stale",
    "retired_node",
    "corrupt_link",
    "suspected_misroute",
    "manual_conflict",
    "kind_mismatch",
    "resolved",
)
FINGERPRINT_FIELDS = ("tree_hash", "tree_content_hash", "model_id", "model_hash")


def owner_id() -> int:
    return int(os.environ.get("ATMA_OWNER_ID", "1"))


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _path_key(category: str | None, path: list[str] | tuple[str, ...] | None) -> tuple[str, tuple[str, ...]]:
    return (str(category or ""), tuple(str(part) for part in (path or ())))


def _tag_paths() -> dict[int, dict[str, Any]]:
    rows = db.query("""WITH RECURSIVE tree AS (
        SELECT id,category,ARRAY[name::text] AS path,auto_created FROM tags WHERE parent_tag_id IS NULL
        UNION ALL SELECT t.id,t.category,tree.path || t.name::text,t.auto_created FROM tags t JOIN tree
        ON t.parent_tag_id=tree.id AND t.category=tree.category)
        SELECT id,category,path,auto_created FROM tree""")
    return {int(row["id"]): row for row in rows}


def parse_since(value: str | None) -> datetime | None:
    """Parse ``90d`` (or ``12h``, ``4w``) into an aware UTC cutoff, or None."""
    raw = (value or "").strip().lower()
    if not raw:
        return None
    match = re.fullmatch(r"(\d+)([hdw])", raw)
    if not match:
        raise ValueError("--since must look like 90d, 12h or 4w")
    count, unit = int(match.group(1)), match.group(2)
    delta = {
        "h": timedelta(hours=count),
        "d": timedelta(days=count),
        "w": timedelta(weeks=count),
    }[unit]
    return datetime.now(timezone.utc) - delta


def _task_rows(limit: int, since: datetime | None = None) -> list[dict[str, Any]]:
    params: list[Any] = [owner_id()]
    cutoff = ""
    if since is not None:
        cutoff = " AND created_at >= %s"
        params.append(since)
    params.append(max(1, min(int(limit), 5000)))
    return db.query(
        f"""SELECT id,title,description,category,kind,classification,
                  ARRAY(SELECT tag_id FROM task_tags WHERE task_id=tasks.id ORDER BY tag_id) AS links
           FROM tasks
           WHERE is_active AND kind <> 'errand'
             AND (assigned_to=%s OR assigned_to IS NULL){cutoff}
           ORDER BY id DESC
           LIMIT %s""",
        params,
    )


def _manual(decision: dict[str, Any] | None) -> bool:
    return bool(decision) and decision.get("method") == "manual"


def _decision_tags(decision: dict[str, Any] | None) -> list[int]:
    return [int(tag) for tag in governance.decision_tags(decision) if tag is not None]


def _stale(decision: dict[str, Any] | None, current: dict[str, Any]) -> bool:
    if not decision:
        return True
    return any(decision.get(field) != current.get(field) for field in FINGERPRINT_FIELDS)


def _fresh(task: dict[str, Any], hint: str | None) -> dict[str, Any]:
    text, _ = governance.activity(task["title"], task.get("description"))
    try:
        result = router.route(text, task.get("description") or "", hint, errands=False)
    except Exception as exc:  # routing must not abort the whole audit
        return {"status": "unavailable", "reason": type(exc).__name__}
    if result is None:
        return {"status": "unavailable", "reason": "router_disabled"}
    paths = [
        {
            "category": item.get("category"),
            "path": list(item.get("path") or []),
            "node_id": item.get("node_id"),
            "confidence": item.get("confidence"),
        }
        for item in result.paths
    ]
    if result.is_errand:
        return {"status": "errand", "method": result.method, "confidence": result.confidence, "paths": []}
    if not result.confident:
        return {
            "status": "unresolved",
            "method": result.method,
            "confidence": result.confidence,
            "abstain_reason": result.abstain_reason,
            "paths": paths,
        }
    return {
        "status": "confident",
        "method": result.method,
        "confidence": result.confidence,
        "paths": paths,
    }


def audit(limit: int = 500, since: str | None = None) -> dict[str, Any]:
    """Return an audit result. The caller decides whether to persist the detailed ``tasks``."""
    cut = parse_since(since)
    tree = SoulTreeView.load_default()
    current = classification_fingerprint(tree)
    tag_paths = _tag_paths()
    tree_paths = {_path_key(node.category, node.path) for node in tree.nodes}
    tasks: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    signals: Counter[str] = Counter()
    clusters: Counter[tuple[str, str, str]] = Counter()

    for task in _task_rows(limit, cut):
        decision = task.get("classification") or {}
        links = [int(tag) for tag in (task.get("links") or [])]
        current_paths = [
            _path_key(tag_paths[tag]["category"], tag_paths[tag]["path"])
            for tag in links
            if tag in tag_paths
        ]
        current_set = set(current_paths)
        manual = _manual(decision)
        hint = decision.get("hint")
        if hint not in tree.roots:
            hint = task.get("category") if task.get("category") in tree.roots else None
        fresh = _fresh(task, hint)
        fresh_set = {_path_key(item.get("category"), item.get("path")) for item in fresh.get("paths") or []}

        found: list[str] = []
        if decision.get("kind") == "errand" or task.get("category") == governance.ERRAND:
            found.append("kind_mismatch")
        if any(tag not in tag_paths for tag in links) or any(path not in tree_paths for path in current_paths):
            found.append("retired_node")
        if decision and not manual and set(links) != set(_decision_tags(decision)):
            found.append("corrupt_link")
        if manual and fresh["status"] == "confident" and fresh_set and fresh_set != current_set:
            found.append("manual_conflict")
        if not manual and (decision or links) and _stale(decision, current):
            found.append("stale")
        if not manual and fresh["status"] == "confident" and fresh_set and fresh_set != current_set:
            found.append("suspected_misroute")
        if not links and not manual:
            found.append("untagged")
        if not manual and fresh["status"] != "confident":
            found.append("unresolved")

        if "kind_mismatch" in found:
            bucket = "kind_mismatch"
        elif "retired_node" in found:
            bucket = "retired_node"
        elif "corrupt_link" in found:
            bucket = "corrupt_link"
        elif "manual_conflict" in found:
            bucket = "manual_conflict"
        elif "untagged" in found:
            bucket = "untagged"
        elif "suspected_misroute" in found:
            bucket = "suspected_misroute"
        elif "stale" in found:
            bucket = "stale"
        elif "unresolved" in found:
            bucket = "unresolved"
        else:
            bucket = "resolved"

        counts[bucket] += 1
        for signal in found:
            signals[signal] += 1
        current_label = " > ".join(current_paths[0][1]) if current_paths else "(untagged)"
        fresh_paths = fresh.get("paths") or []
        fresh_label = " > ".join(fresh_paths[0].get("path") or []) if fresh_paths else (
            fresh.get("abstain_reason") or fresh["status"]
        )
        clusters[(bucket, current_label, fresh_label)] += 1
        tasks.append(
            {
                "task_id": int(task["id"]),
                "kind": task.get("kind"),
                "title": task.get("title"),
                "description": task.get("description"),
                "bucket": bucket,
                "signals": found,
                "manual": manual,
                "current": {
                    "category": decision.get("assigned_category") or task.get("category"),
                    "paths": [list(path) for _, path in current_paths],
                    "tag_ids": links,
                    "method": decision.get("method"),
                    "confidence": decision.get("confidence"),
                    "fingerprint_stale": _stale(decision, current) if decision and not manual else None,
                },
                "fresh": fresh,
            }
        )

    return {
        "generated_at": _now(),
        "read_only": True,
        "limit": max(1, min(int(limit), 5000)),
        "since": cut.isoformat() if cut else None,
        "total_scanned": len(tasks),
        "counts": {bucket: counts[bucket] for bucket in BUCKETS},
        "signals": dict(sorted(signals.items())),
        "fingerprint": current,
        "clusters": [
            {"bucket": bucket, "current_path": current, "fresh": fresh, "count": count}
            for (bucket, current, fresh), count in clusters.most_common(20)
        ],
        "tasks": tasks,
    }


def aggregate(result: dict[str, Any], report_path: str | Path | None = None) -> dict[str, Any]:
    """The part of an audit that is safe to print, paste on a card, or put in a PR."""
    out = {key: value for key, value in result.items() if key != "tasks"}
    if report_path is not None:
        out["report_path"] = str(report_path)
    return out


def write_report(result: dict[str, Any], path: str | Path | None = None) -> Path:
    """Persist the detailed report outside the worktree with owner-only permissions."""
    if path is None:
        root = Path(os.environ.get("ATMA_DHARMA_REPORT_DIR", "~/.local/state/omni/dharma-audit")).expanduser()
        path = root / "latest.json"
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target

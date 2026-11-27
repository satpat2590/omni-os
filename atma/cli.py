"""CLI-first backend for Atma: Soul Tree management and task operations.

Every command supports `--json` for agents, scripts, and dashboards.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import decimal
import json
import os
from pathlib import Path
import sys
from typing import Any, Optional, Sequence

from atma.soul_tree import (
    DEFAULT_TREE_PATH,
    add_node,
    diff_trees,
    load_tree,
    move_node,
    remove_node,
    rename_node,
    render_text,
    save_tree,
    sync_to_db,
    validate_tree,
)


def _json_default(value: Any) -> Any:
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=_json_default))


def _ensure_api_on_path() -> None:
    api_dir = str(Path(__file__).resolve().parent / "api")
    if api_dir not in sys.path:
        sys.path.insert(0, api_dir)


def _resolve_db_url(explicit: Optional[str] = None) -> str:
    url = explicit or os.environ.get("ATMA_DATABASE_URL")
    if not url:
        raise RuntimeError("ATMA_DATABASE_URL is not set (run via atma/bin/atma or export ATMA_DATABASE_URL).")
    return url


def _owner_id() -> int:
    raw = os.environ.get("ATMA_OWNER_ID", "1")
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"ATMA_OWNER_ID must be an integer, got {raw!r}.") from exc


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
            out[k] = v.isoformat()
        elif isinstance(v, decimal.Decimal):
            out[k] = int(v) if v == v.to_integral_value() else float(v)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# Soul Tree subcommands
# ---------------------------------------------------------------------------

def _cmd_tree_show(args: argparse.Namespace) -> int:
    tree = load_tree(args.file)
    if args.category and args.category not in tree.roots:
        raise ValueError(f"Unknown category {args.category!r}; valid roots: {', '.join(tree.roots)}.")
    if args.json:
        payload = tree.to_dict()
        if args.category:
            payload["roots"] = [args.category]
            payload["nodes"] = [n for n in payload["nodes"] if n["category"] == args.category]
        _emit_json(payload)
    else:
        print(render_text(tree, category=args.category))
    return 0


def _cmd_tree_validate(args: argparse.Namespace) -> int:
    tree = load_tree(args.file)
    errors = validate_tree(tree)
    result = {
        "file": str(Path(args.file) if args.file else DEFAULT_TREE_PATH),
        "tree": tree.name,
        "version": tree.version,
        "node_count": len(tree.nodes),
        "valid": len(errors) == 0,
        "errors": errors,
    }
    if args.json:
        _emit_json(result)
    elif errors:
        print(f"INVALID Soul Tree ({len(errors)} error(s)):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
    else:
        print(f"OK: {tree.name} v{tree.version} ({len(tree.nodes)} nodes)")
    return 0 if not errors else 1


def _cmd_tree_add(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else DEFAULT_TREE_PATH
    tree = load_tree(path)
    node = add_node(
        tree,
        name=args.name,
        category=args.category,
        parent=args.parent,
        description=args.description,
        outcome=args.outcome,
        examples=args.example or (),
    )
    save_tree(tree, path)
    if args.json:
        _emit_json({"action": "added", "file": str(path), "node": node.to_dict()})
    else:
        print(f"Added {node.id} ({node.name}) to {path}")
    return 0


def _cmd_tree_move(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else DEFAULT_TREE_PATH
    tree = load_tree(path)
    new_parent = None if args.parent in ("root", "none", "") else args.parent
    updated = move_node(tree, args.node_id, new_parent)
    diff = diff_trees(tree, updated)
    save_tree(updated, path)
    if args.json:
        _emit_json({"action": "moved", "file": str(path), "moved": diff["moved"]})
    else:
        for entry in diff["moved"]:
            print(f"Moved {entry['old_id']} -> {entry['new_id']}")
        if not diff["moved"]:
            print(f"No change for {args.node_id}")
    return 0


def _cmd_tree_rename(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else DEFAULT_TREE_PATH
    tree = load_tree(path)
    updated = rename_node(tree, args.node_id, args.name)
    save_tree(updated, path)
    old_node = tree.get(args.node_id)
    assert old_node is not None
    # Locate renamed node by parent + new name
    renamed = next(
        n
        for n in updated.nodes
        if n.category == old_node.category
        and n.parent == old_node.parent
        and n.name == args.name.strip()
    )
    if args.json:
        _emit_json(
            {
                "action": "renamed",
                "file": str(path),
                "old_id": args.node_id,
                "new_id": renamed.id,
                "node": renamed.to_dict(),
            }
        )
    else:
        print(f"Renamed {args.node_id} -> {renamed.id} ({renamed.name})")
    return 0


def _cmd_tree_remove(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else DEFAULT_TREE_PATH
    tree = load_tree(path)
    updated = remove_node(tree, args.node_id, recursive=args.recursive)
    removed_ids = sorted(set(tree.node_map()) - set(updated.node_map()))
    save_tree(updated, path)
    if args.json:
        _emit_json({"action": "removed", "file": str(path), "removed": removed_ids})
    else:
        print(f"Removed {len(removed_ids)} node(s): {', '.join(removed_ids)}")
    return 0


def _cmd_tree_diff(args: argparse.Namespace) -> int:
    base_path = Path(args.file) if args.file else DEFAULT_TREE_PATH
    other_path = Path(args.other_file)
    old_tree = load_tree(base_path)
    new_tree = load_tree(other_path)
    diff = diff_trees(old_tree, new_tree)
    if args.json:
        _emit_json(diff)
    else:
        s = diff["summary"]
        print(
            f"Diff {base_path} -> {other_path}: "
            f"+{s['added']} added, -{s['removed']} removed, ~{s['moved']} moved, *{s['modified']} modified"
        )
        for item in diff["added"]:
            print(f"  + {item['id']} ({item['name']})")
        for item in diff["removed"]:
            print(f"  - {item['id']} ({item['name']})")
        for item in diff["moved"]:
            print(f"  ~ {item['old_id']} -> {item['new_id']}")
        for item in diff["modified"]:
            fields = ", ".join(sorted(item["changes"]))
            print(f"  * {item['id']} ({fields})")
    return 0


def _cmd_tree_sync(args: argparse.Namespace) -> int:
    path = Path(args.file) if args.file else DEFAULT_TREE_PATH
    tree = load_tree(path)
    db_url = _resolve_db_url()
    result = sync_to_db(tree, db_url, dry_run=args.dry_run)
    if args.json:
        _emit_json(result)
    else:
        mode = "DRY RUN" if args.dry_run else "SYNCED"
        print(
            f"[{mode}] {result['tree']} v{result['version']}: "
            f"{result['created_count']} created, {result['updated_count']} updated, "
            f"{result['unchanged_count']} unchanged ({result['total_nodes']} total)"
        )
    return 0


# ---------------------------------------------------------------------------
# Task subcommands
# ---------------------------------------------------------------------------

def _fetch_task_tags(db: Any, task_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    if not task_ids:
        return {}
    rows = db.query(
        "SELECT tt.task_id, t.id AS tag_id, t.name, t.category, t.parent_tag_id "
        "FROM public.task_tags tt JOIN public.tags t ON t.id = tt.tag_id "
        "WHERE tt.task_id = ANY(%s) ORDER BY t.id",
        (task_ids,),
    )
    grouped: dict[int, list[dict[str, Any]]] = {tid: [] for tid in task_ids}
    for row in rows:
        grouped.setdefault(row["task_id"], []).append(
            {
                "id": row["tag_id"],
                "name": row["name"],
                "category": row["category"],
                "parent_tag_id": row["parent_tag_id"],
            }
        )
    return grouped


def _cmd_task_add(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    if args.priority is not None and not (1 <= args.priority <= 5):
        raise ValueError("Priority must be between 1 and 5.")
    from utils import governance
    from utils.data import TaskCreate

    owner = _owner_id()
    task_in = TaskCreate(
        title=args.title,
        description=args.description,
        category=args.category,
        priority=args.priority,
    )
    row = _normalize_row(governance.create(task_in, assigned=owner, creator=owner))
    if args.json:
        _emit_json(row)
    else:
        print(f"Created task #{row['id']} [{row['category']}] (p{row['priority']}): {row['title']}")
    return 0


def _cmd_task_list(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db

    query = db.table("tasks").select("*")
    if not args.all:
        query = query.eq("is_active", True)
    if args.category:
        query = query.eq("category", args.category)
    tasks = query.order("id").execute().data or []
    tags_by_task = _fetch_task_tags(db, [t["id"] for t in tasks])
    for task in tasks:
        task["tags"] = tags_by_task.get(task["id"], [])

    if args.json:
        _emit_json(tasks)
    elif not tasks:
        print("No tasks found.")
    else:
        for task in tasks:
            status = "active" if task.get("is_active") else "archived"
            tag_str = ", ".join(t["name"] for t in task["tags"])
            suffix = f"  [{tag_str}]" if tag_str else ""
            print(
                f"#{task['id']:<4} {status:<8} p{task.get('priority', 3)} "
                f"{(task.get('category') or 'unclassified'):<12} {task['title']}{suffix}"
            )
    return 0


def _cmd_task_show(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db

    rows = db.table("tasks").select("*").eq("id", args.id).execute().data
    if not rows:
        raise LookupError(f"Task #{args.id} not found.")
    task = rows[0]
    task["tags"] = _fetch_task_tags(db, [task["id"]]).get(task["id"], [])
    completions = (
        db.table("task_completions")
        .select("*")
        .eq("task_id", task["id"])
        .order("completed_at", desc=True)
        .limit(10)
        .execute()
        .data
        or []
    )
    task["completions"] = completions

    if args.json:
        _emit_json(task)
    else:
        status = "active" if task.get("is_active") else "archived"
        print(f"Task #{task['id']}: {task['title']}")
        print(f"  Status:      {status}")
        print(f"  Category:    {task.get('category')}")
        print(f"  Priority:    {task.get('priority')}")
        if task.get("description"):
            print(f"  Description: {task['description']}")
        if task["tags"]:
            print(f"  Tags:        {', '.join(t['name'] for t in task['tags'])}")
        print(f"  Completions: {len(completions)}")
    return 0


def _cmd_task_edit(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db

    update_data: dict[str, Any] = {}
    if args.title is not None:
        if not args.title.strip():
            raise ValueError("Task title cannot be empty.")
        update_data["title"] = args.title.strip()
    if args.description is not None:
        update_data["description"] = args.description
    if args.category is not None:
        update_data["category"] = args.category
        update_data["classification"] = None
    if args.priority is not None:
        if not (1 <= args.priority <= 5):
            raise ValueError("Priority must be between 1 and 5.")
        update_data["priority"] = args.priority

    if not update_data:
        raise ValueError("Provide at least one field to edit (--title, --description, --category, --priority).")

    result = db.table("tasks").update(update_data).eq("id", args.id).execute().data
    if not result:
        raise LookupError(f"Task #{args.id} not found.")
    task = result[0]
    if args.json:
        _emit_json(task)
    else:
        print(f"Updated task #{task['id']} [{task['category']}] (p{task['priority']}): {task['title']}")
    return 0


def _cmd_task_complete(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    if args.quality is not None and not (1 <= args.quality <= 5):
        raise ValueError("Quality must be between 1 and 5.")
    from fastapi import HTTPException
    from main import complete_task_record
    from utils.data import CompletionData

    try:
        result = complete_task_record(
            args.id,
            CompletionData(notes=args.notes or "", quality=args.quality),
        )
    except HTTPException as exc:
        if exc.status_code == 404:
            raise LookupError(str(exc.detail)) from exc
        raise RuntimeError(str(exc.detail)) from exc

    normalized = _normalize_row(result)
    if args.json:
        _emit_json(normalized)
    else:
        print(normalized["message"])
    return 0


def _cmd_task_archive(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db

    result = db.table("tasks").update({"is_active": False}).eq("id", args.id).execute().data
    if not result:
        raise LookupError(f"Task #{args.id} not found.")
    task = result[0]
    if args.json:
        _emit_json(task)
    else:
        print(f"Archived task #{task['id']}: {task['title']}")
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atma",
        description="CLI-first Atma backend for Soul Tree management and task operations.",
    )
    sub = parser.add_subparsers(dest="domain", required=True)

    # --- tree ---
    tree_p = sub.add_parser("tree", help="Inspect, validate, mutate, diff, and sync the Soul Tree.")
    tree_sub = tree_p.add_subparsers(dest="tree_cmd", required=True)

    p = tree_sub.add_parser("show", help="Display the Soul Tree hierarchy.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML (default: omni_soul_tree.yaml).")
    p.add_argument("--category", default=None, help="Filter to a single root category.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_show)

    p = tree_sub.add_parser("validate", help="Validate a Soul Tree YAML file.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_validate)

    p = tree_sub.add_parser("add", help="Add a node to a Soul Tree YAML file.")
    p.add_argument("name", help="Display name for the new node.")
    p.add_argument("--category", required=True, help="Root category (physical|mental|financial|social).")
    p.add_argument("--parent", default=None, help="Parent node ID (omit for top-level under category).")
    p.add_argument("--description", required=True, help="Clear description of the domain/skill.")
    p.add_argument("--outcome", required=True, help="First-person outcome hypothesis for classification.")
    p.add_argument("--example", action="append", default=[], help="Example task title (repeatable).")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_add)

    p = tree_sub.add_parser("move", help="Move a node (and its subtree) under a new parent.")
    p.add_argument("node_id", help="ID of the node to move.")
    p.add_argument("--parent", required=True, help="Destination parent node ID, or 'root' for top-level.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_move)

    p = tree_sub.add_parser("rename", help="Rename a node and update its slug and descendant IDs.")
    p.add_argument("node_id", help="ID of the node to rename.")
    p.add_argument("--name", required=True, help="New display name.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_rename)

    p = tree_sub.add_parser("remove", help="Remove a node from a Soul Tree YAML file.")
    p.add_argument("node_id", help="ID of the node to remove.")
    p.add_argument("--recursive", action="store_true", help="Also remove all descendant nodes.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_remove)

    p = tree_sub.add_parser("diff", help="Diff a base Soul Tree against another Soul Tree YAML file.")
    p.add_argument("other_file", help="Path to the target/modified Soul Tree YAML.")
    p.add_argument("--file", default=None, help="Path to the base Soul Tree YAML (default: omni_soul_tree.yaml).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_diff)

    p = tree_sub.add_parser("sync", help="Idempotently sync Soul Tree nodes into public.tags.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--dry-run", action="store_true", help="Preview sync without modifying the database.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_sync)

    # --- task ---
    task_p = sub.add_parser("task", help="Create, inspect, update, complete, and archive Atma tasks.")
    task_sub = task_p.add_subparsers(dest="task_cmd", required=True)

    p = task_sub.add_parser("add", help="Create a new Atma task via governed classification.")
    p.add_argument("title", help="Task title.")
    p.add_argument("--description", default=None, help="Optional task description.")
    p.add_argument("--category", default=None, help="Optional root category hint.")
    p.add_argument("--priority", type=int, default=3, help="Task priority from 1 to 5 (default: 3).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_add)

    p = task_sub.add_parser("list", help="List Atma tasks.")
    p.add_argument("--all", action="store_true", help="Include archived/inactive tasks.")
    p.add_argument("--category", default=None, help="Filter by category.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_list)

    p = task_sub.add_parser("show", help="Show details, tags, and completions for a task.")
    p.add_argument("id", type=int, help="Task ID.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_show)

    p = task_sub.add_parser("edit", help="Edit fields of an existing task.")
    p.add_argument("id", type=int, help="Task ID.")
    p.add_argument("--title", default=None, help="New task title.")
    p.add_argument("--description", default=None, help="New task description.")
    p.add_argument("--category", default=None, help="Manual category override.")
    p.add_argument("--priority", type=int, default=None, help="New priority (1-5).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_edit)

    p = task_sub.add_parser("complete", help="Record a task completion and award points.")
    p.add_argument("id", type=int, help="Task ID.")
    p.add_argument("--notes", default="", help="Optional completion notes.")
    p.add_argument("--quality", type=int, default=3, help="Completion quality from 1 to 5 (default: 3).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_complete)

    p = task_sub.add_parser("archive", help="Archive (deactivate) a task without deleting history.")
    p.add_argument("id", type=int, help="Task ID.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_archive)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, LookupError, FileNotFoundError, RuntimeError) as exc:
        if getattr(args, "json", False):
            _emit_json({"error": str(exc)})
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

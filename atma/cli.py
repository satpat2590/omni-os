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
    BOARD_STATUSES,
    DEFAULT_PROBE_BACKENDS,
    DEFAULT_SEMANTIC_CROSS_BRANCH_THRESHOLD,
    DEFAULT_SEMANTIC_SIBLING_THRESHOLD,
    SOUL_TREE_BOARD_DOMAIN,
    VALID_BOARD_KINDS,
    add_node,
    audit_tree,
    board_add,
    board_claim,
    board_comment,
    board_list,
    board_move,
    board_next,
    board_release,
    board_show,
    build_snapshot,
    diff_snapshots,
    diff_trees,
    evaluate_drift,
    expand_check,
    load_drift_policy,
    load_snapshot,
    load_tree,
    move_node,
    probe_task,
    probe_suite,
    remove_node,
    rename_node,
    render_audit_report,
    render_board_result,
    render_drift_report,
    render_expand_check_report,
    render_probe_report,
    render_text,
    resolve_catalog_path,
    resolve_tree_path,
    save_snapshot,
    save_tree,
    sync_to_db,
    validate_catalog,
    validate_dokim_groups,
    validate_tree,
)
from atma.soul_tree.probe import render_probe_suite_report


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


def _owned_task(task_id: int) -> dict[str, Any]:
    """One task the current owner may act on, including unassigned legacy rows."""
    from utils.dharma import fetch_tasks

    rows = fetch_tasks(owner_id=_owner_id(), task_id=task_id)
    if not rows:
        raise LookupError(f"Task #{task_id} not found.")
    return rows[0]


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
        print(render_text(tree, category=args.category, show_governance=bool(getattr(args, "governance", False))))
    return 0


def _cmd_tree_validate(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
    tree = load_tree(path)
    errors = validate_tree(tree)
    # The activity catalog shipped with this tree must point only at nodes the tree has.
    catalog_file = None
    if not getattr(args, "no_catalog", False):
        catalog_file = Path(args.catalog) if getattr(args, "catalog", None) else resolve_catalog_path(args.file)
    catalog = validate_catalog(tree, catalog_file) if catalog_file is not None else None
    if catalog:
        errors = [*errors, *(f"catalog: {err}" for err in catalog["errors"])]
    dokim = validate_dokim_groups(tree, tree_path=args.file)
    if dokim:
        errors = [*errors, *(f"dokim: {err}" for err in dokim["errors"])]
    result = {
        "file": str(path),
        "tree": tree.name,
        "version": tree.version,
        "node_count": len(tree.nodes),
        "catalog": catalog,
        "dokim": dokim,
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
        extra = f", catalog r{catalog['revision']} ({catalog['entries']} activities)" if catalog else ""
        extra += f", {dokim['groups']} Dokim groups" if dokim else ""
        print(f"OK: {tree.name} v{tree.version} ({len(tree.nodes)} nodes{extra})")
    return 0 if not errors else 1


def _package_line(entry: dict[str, Any]) -> str:
    flags = [flag for flag, on in (("active", entry["active"]), ("reference", entry["builtin"])) if on]
    drift = entry.get("drift") or {}
    tier = f", tier {drift['tier']} from {drift['from']}" if drift.get("tier") is not None else ""
    return (f"{entry['ref']:<32} {entry['node_count']:>4} nodes  {entry['owner']}"
            f"{'  [' + ', '.join(flags) + ']' if flags else ''}{tier}")


def _cmd_tree_package(args: argparse.Namespace) -> int:
    """`atma soul-tree package check|install|list|show|use|remove`: the instance's Soul Tree registry."""
    from atma.soul_tree import registry

    action = args.package_cmd
    try:
        if action == "check":
            result: Any = registry.check_pack(args.path, strict=not args.lenient)
            if args.json:
                _emit_json(result)
            else:
                print(f"{'OK' if result['ok'] else 'FAILED'}: {result.get('ref') or args.path}")
                for line in result["errors"]:
                    print(f"  error: {line}", file=sys.stderr)
                for line in result["warnings"]:
                    print(f"  warning: {line}")
            return 0 if result["ok"] else 1
        if action == "install":
            result = registry.install(args.path, registry=args.registry, strict=not args.lenient)
            if args.json:
                _emit_json(result)
            else:
                verb = "Installed" if result["installed"] else "Already installed"
                print(f"{verb}: {_package_line(result['package'])}")
            return 0
        if action == "list":
            entries = [e.to_dict() for e in registry.list_packages(args.registry)]
            if args.json:
                _emit_json(entries)
            else:
                for entry in entries:
                    print(_package_line(entry))
            return 0
        if action == "show":
            entry = registry.find_package(args.tree_id, args.version, registry=args.registry).to_dict()
            if args.json:
                _emit_json(entry)
            else:
                for key in ("ref", "name", "owner", "license", "schema_version", "node_count", "roots",
                            "content_hash", "package_digest", "installed_at", "path", "active", "builtin"):
                    print(f"{key + ':':<16}{entry[key]}")
            return 0
        if action == "use":
            entry = registry.use(args.tree_id, args.version, registry=args.registry).to_dict()
            if args.json:
                _emit_json(entry)
            else:
                print(f"Active: {entry['ref']}")
            return 0
        entry = registry.remove(args.tree_id, args.version, registry=args.registry).to_dict()
        if args.json:
            _emit_json(entry)
        else:
            print(f"Removed: {entry['ref']}")
        return 0
    except registry.RegistryError as exc:
        if args.json:
            _emit_json({"error": str(exc), "details": exc.details,
                        "blocked": isinstance(exc, registry.SwitchBlocked)})
        else:
            print(f"error: {exc}", file=sys.stderr)
            for line in exc.details:
                print(f"  - {line}", file=sys.stderr)
        return 1


def _parse_root_max_depths(raw_items: Optional[list[str]]) -> Optional[dict[str, int]]:
    if not raw_items:
        return None
    parsed: dict[str, int] = {}
    for raw in raw_items:
        if "=" not in raw:
            raise ValueError(f"Invalid --root-max-depth {raw!r}; expected root=N (e.g. mental=4).")
        root, val_str = raw.split("=", 1)
        root = root.strip().lower()
        try:
            val = int(val_str.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid depth integer in --root-max-depth {raw!r}.") from exc
        parsed[root] = val
    return parsed


def _cmd_tree_audit(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
    tree = load_tree(path)
    try:
        root_max_depths = _parse_root_max_depths(getattr(args, "root_max_depth", None))
        report = audit_tree(
            tree,
            max_depth=args.max_depth,
            root_max_depths=root_max_depths,
            min_examples=args.min_examples,
            semantic=bool(getattr(args, "semantic", False)),
            semantic_mode=str(getattr(args, "semantic_mode", "auto")),
            embed_threshold=float(getattr(args, "embed_threshold", DEFAULT_SEMANTIC_SIBLING_THRESHOLD)),
            cross_branch_embed_threshold=float(
                getattr(args, "cross_embed_threshold", DEFAULT_SEMANTIC_CROSS_BRANCH_THRESHOLD)
            ),
            nlp_dir=getattr(args, "nlp_dir", None),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    report["file"] = str(path)
    report["strict"] = bool(args.strict)
    ok = report["strict_passed"] if args.strict else report["passed"]
    if args.json:
        _emit_json(report)
    else:
        print(render_audit_report(report, strict=bool(args.strict)))
    return 0 if ok else 1


def _cmd_tree_affinity(args: argparse.Namespace) -> int:
    from .soul_tree.affinity import (
        DEFAULT_AFFINITY_BENCHMARK_PATH,
        PersonSoulProfile,
        compute_affinity,
        evaluate_affinity_benchmark,
        load_affinity_benchmark,
    )

    tree = load_tree(resolve_tree_path(args.file))
    embeddings = None
    if getattr(args, "nlp_dir", None):
        from .soul_tree.audit import _load_onnx_text_encoder, _resolve_nlp_dir, node_positive_doc

        ndir = _resolve_nlp_dir(args.nlp_dir)
        if ndir is not None:
            enc = _load_onnx_text_encoder(ndir)
            ordered = tree.sorted_nodes()
            vecs = enc.encode([node_positive_doc(n) for n in ordered])
            embeddings = {n.id: [float(x) for x in v] for n, v in zip(ordered, vecs)}

    if getattr(args, "benchmark", None) is not None:
        bench_path = args.benchmark if args.benchmark != "__default__" else DEFAULT_AFFINITY_BENCHMARK_PATH
        report = evaluate_affinity_benchmark(tree, load_affinity_benchmark(bench_path), embeddings=embeddings)
        if args.json:
            _emit_json(report)
        else:
            print(
                f"Affinity Benchmark: {report['passed_count']}/{report['assertion_count']} passed "
                f"(accuracy={report['accuracy']:.1%}, profiles={report['profile_count']}, embeddings={report['used_embeddings']})"
            )
        return 0 if report["failed_count"] == 0 else 1

    if not args.profile_a or not args.profile_b:
        print("error: pass either --benchmark [PATH] or both --profile-a and --profile-b.", file=sys.stderr)
        return 1
    prof_a = PersonSoulProfile.from_dict(json.loads(Path(args.profile_a).read_text(encoding="utf-8")))
    prof_b = PersonSoulProfile.from_dict(json.loads(Path(args.profile_b).read_text(encoding="utf-8")))
    errors = prof_a.validate(tree) + prof_b.validate(tree)
    if errors:
        print("error: invalid profile(s):\n- " + "\n- ".join(errors), file=sys.stderr)
        return 1
    result = compute_affinity(tree, prof_a, prof_b, embeddings=embeddings)
    if args.json:
        _emit_json(result)
    else:
        print(
            f"Affinity {result['person_a']} <-> {result['person_b']}: score={result['score']:.3f} "
            f"(graph={result['graph_similarity']:.3f}, facet={result['facet_similarity']:.3f})"
        )
    return 0


def _print_compass_items(title: str, items: Sequence[dict[str, Any]]) -> None:
    print(f"{title} ({len(items)}):")
    if not items:
        print("  (none)")
        return
    for item in items:
        print(f"  {item['score']:.3f}  {item['node_id']}  — {item['reason']}")


def _cmd_tree_compass(args: argparse.Namespace) -> int:
    from .soul_tree.compass import (
        DEFAULT_COMPASS_BENCHMARK_PATH,
        CompassEngine,
        evaluate_compass_benchmark,
        load_compass_benchmark,
    )

    tree = load_tree(resolve_tree_path(getattr(args, "file", None)))
    engine = CompassEngine(
        tree,
        nlp_dir=getattr(args, "nlp_dir", None),
        cache_dir=getattr(args, "cache_dir", None),
    )
    sub = args.compass_cmd
    if sub == "search":
        res = engine.search(args.query, limit=args.limit, category=args.category)
        if args.json:
            _emit_json(res)
        else:
            print(f"Compass search ({res['backend']}, {res['tree_id']}):")
            _print_compass_items("Results", res["results"])
        return 0
    if sub == "similar":
        try:
            res = engine.similar(args.node_id, limit=args.limit, cross_branch_only=bool(args.cross_branch))
        except KeyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.json:
            _emit_json(res)
        else:
            print(f"Compass similar to {res['node_id']} ({res['backend']}):")
            _print_compass_items("Results", res["results"])
        return 0
    if sub == "explore":
        res = engine.explore(
            args.node or [],
            goal_node_ids=args.goal or [],
            limit=args.limit,
            exclude_completed=not bool(args.include_completed),
        )
        if args.json:
            _emit_json(res)
        else:
            print(f"Compass explore ({res['backend']}, {len(res['source_nodes'])} source(s)):")
            _print_compass_items("Progression", res["progression"])
            _print_compass_items("Subspace & Siblings", res["subspace_siblings"])
            _print_compass_items("Cross-Domain Sparks", res["cross_domain_sparks"])
            if res["goal_bridges"]:
                _print_compass_items("Toward Your Goals", res["goal_bridges"])
        return 0
    if sub == "bridge":
        res = engine.bridge(args.source or [], args.to or [], limit=args.limit)
        if args.json:
            _emit_json(res)
        else:
            print(f"Compass bridge ({res['backend']}):")
            _print_compass_items("Bridges", res["bridges"])
        return 0
    if sub == "eval":
        bench_path = Path(args.benchmark) if args.benchmark else DEFAULT_COMPASS_BENCHMARK_PATH
        if not bench_path.exists():
            print(f"error: compass benchmark not found: {bench_path}", file=sys.stderr)
            return 1
        report = evaluate_compass_benchmark(
            engine,
            load_compass_benchmark(bench_path),
            default_top_k=args.top_k,
        )
        if args.json:
            _emit_json(report)
        else:
            print(
                f"Compass Eval ({report['backend']}): {report['passed_cases']}/{report['total_cases']} passed "
                f"(hit_rate={report['hit_rate']:.1%}, mrr={report['mrr']:.3f})"
            )
        return 0 if report["failed_cases"] == 0 else 1
    print(f"error: unknown compass subcommand {sub!r}", file=sys.stderr)
    return 1


def _cmd_tree_snapshot(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
    tree = load_tree(path)
    snap, snap_path, latest_path = save_snapshot(
        tree,
        tag=args.tag,
        snapshots_dir=args.snapshots_dir,
        mark_trained=bool(args.mark_trained),
        manifest_path=args.manifest,
        update_latest=not bool(args.no_latest),
    )
    payload = {
        "action": "snapshot",
        "file": str(path),
        "snapshot_file": str(snap_path),
        "latest_file": str(latest_path) if latest_path is not None else None,
        "tag": snap["tag"],
        "node_count": snap["node_count"],
        "structure_hash": snap["structure_hash"],
        "content_hash": snap["content_hash"],
        "trained_manifest": snap["trained_manifest"],
    }
    if args.json:
        _emit_json(payload)
    else:
        print(
            f"Saved snapshot {snap['tag']} ({snap['node_count']} nodes) -> {snap_path}\n"
            f"  structure_hash: {snap['structure_hash']}\n"
            f"  content_hash:   {snap['content_hash']}"
        )
        if snap["trained_manifest"]:
            print("  trained:        yes")
    return 0


def _cmd_tree_drift(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
    tree = load_tree(path)
    if args.against == "trained":
        _ensure_api_on_path()
        from utils.classifiers.eval import load_latest_trained_snapshot
        from atma.soul_tree.drift import resolve_snapshots_dir

        baseline = load_latest_trained_snapshot(
            resolve_snapshots_dir(args.snapshots_dir, tree_ref=args.file)
        )
    else:
        baseline = load_snapshot(args.against, snapshots_dir=args.snapshots_dir, tree_ref=args.file)
    current = build_snapshot(tree, tag="working-tree")
    diff = diff_snapshots(baseline, current)
    policy = load_drift_policy(args.policy, tree_ref=args.file)
    report = evaluate_drift(diff, policy=policy, baseline_ref=baseline["tag"] if args.against == "trained" else args.against)
    report["file"] = str(path)
    report["against"] = args.against
    if args.against == "trained":
        report["odin_status"] = "stale" if diff["content_changed"] or diff["structure_changed"] else "current"
    if args.json:
        _emit_json(report)
    else:
        if "odin_status" in report:
            print(f"Odin relative to trained snapshot {baseline['tag']}: {report['odin_status']}")
        print(render_drift_report(report))
    return 0


def _cmd_tree_expand_check(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
    tree = load_tree(path)
    baseline = load_snapshot(
        args.against,
        snapshots_dir=args.snapshots_dir,
        tree_ref=args.file,
    )
    report = expand_check(
        tree,
        baseline_snapshot=baseline,
        benchmark_path=args.benchmark,
        min_cases_per_node=args.min_cases,
    )
    report["file"] = str(path)
    report["against"] = args.against
    if args.json:
        _emit_json(report)
    else:
        print(render_expand_check_report(report))
    return 0 if report["passed"] else 1


def _cmd_tree_import(args: argparse.Namespace) -> int:
    from atma.soul_tree.drift import DEFAULT_BENCHMARK_REAL_PATH
    from atma.soul_tree.importer import import_batch, load_batch, write_batch

    path = resolve_tree_path(args.file)
    bench_path = Path(args.benchmark).expanduser() if args.benchmark else DEFAULT_BENCHMARK_REAL_PATH
    benchmark = json.loads(bench_path.read_text(encoding="utf-8"))
    tree, benchmark, report = import_batch(
        load_tree(path), load_batch(args.batch), benchmark, semantic=args.semantic, nlp_dir=args.nlp_dir
    )
    report.update(file=str(path), benchmark=str(bench_path), dry_run=args.dry_run)
    report["written"] = bool(report["ok"] and not args.dry_run)
    if report["written"]:
        write_batch(tree, path, benchmark, bench_path)
    if args.json:
        _emit_json(report)
    else:
        for item in report["problems"]:
            print(f"  [{item['code']}] {item['message']}")
        verdict = "Imported" if report["written"] else "Would import" if report["ok"] else "Refused, nothing written:"
        print(f"{verdict} {len(report['added'])} nodes and {report['cases_added']} benchmark cases "
              f"({report['total_nodes']} nodes in total, {len(report['problems'])} problems)")
    return 0 if report["ok"] else 1


def _cmd_tree_add(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
    tree = load_tree(path)
    node = add_node(
        tree,
        name=args.name,
        category=args.category,
        parent=args.parent,
        description=args.description,
        outcome=args.outcome,
        examples=args.example or (),
        includes=args.include or (),
        excludes=args.exclude or (),
    )
    save_tree(tree, path)
    if args.json:
        _emit_json({"action": "added", "file": str(path), "node": node.to_dict()})
    else:
        print(f"Added {node.id} ({node.name}) to {path}")
    return 0


def _cmd_tree_move(args: argparse.Namespace) -> int:
    path = resolve_tree_path(args.file)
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
    path = resolve_tree_path(args.file)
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
    path = resolve_tree_path(args.file)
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
    base_path = resolve_tree_path(args.file)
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
    path = resolve_tree_path(args.file)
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


def _cmd_tree_points(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.skill_tree import build_skill_tree_payload

    payload = build_skill_tree_payload(credit=args.credit, owner_id=_owner_id())
    if args.json:
        _emit_json(payload)
        return 0
    print(
        f"Soul Tree points (credit={payload['credit']}): total={payload['points']} "
        f"(verified={payload['verified_points']}, self={payload['self_verified_points']}, "
        f"unverified={payload['unverified_points']})"
    )
    for cat in payload.get("children", []):
        print(
            f"  {cat['name']:<14} total={cat['points']:<6} "
            f"verified={cat['verified_points']:<6} self={cat['self_verified_points']:<6} "
            f"unverified={cat['unverified_points']:<6} "
            f"({cat['verified_completions']}/{cat['completed_tasks']} verified)"
        )
    return 0


def _cmd_tree_dharma_audit(args: argparse.Namespace) -> int:
    """Read-only audit of active Dharma growth tasks against the current tree and Odin."""
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.dharma_audit import aggregate, audit, write_report

    result = audit(limit=args.limit, since=args.since)
    report = write_report(result, args.report)
    payload = aggregate(result, report)
    if args.json:
        _emit_json(payload)
        return 0
    counts = payload["counts"]
    print(
        f"Dharma audit: {payload['total_scanned']} active growth tasks; "
        f"{counts['untagged']} untagged, {counts['stale']} stale, "
        f"{counts['unresolved']} unresolved, {counts['manual_conflict']} manual conflicts"
    )
    for cluster in payload["clusters"][:10]:
        print(
            f"  {cluster['count']:>4}  {cluster['bucket']:<18} "
            f"{cluster['current_path']} -> {cluster['fresh']}"
        )
    print(f"Detailed local report: {report}")
    return 0


def _cmd_tree_probe_suite(args: argparse.Namespace) -> int:
    if args.min_closeness is not None and not (0.0 <= float(args.min_closeness) <= 1.0):
        print(
            f"error: --min-closeness must be between 0.0 and 1.0 (got {args.min_closeness})",
            file=sys.stderr,
        )
        return 2
    rollup = probe_suite(
        args.benchmark,
        backends=args.backends,
        tree_ref=args.file,
        nlp_dir=args.nlp_dir,
        create_card=bool(args.create_card),
        ready=bool(args.ready),
        board_domain=args.board_domain,
        split=args.split,
        limit=args.limit,
        bucket=args.bucket,
    )
    fmt = "json" if args.json else (args.format or "text")
    if fmt == "json":
        _emit_json(rollup)
    else:
        print(render_probe_suite_report(rollup, fmt=fmt))
    if args.min_closeness is not None:
        mean_c = rollup.get("mean_closeness")
        if mean_c is None or float(mean_c) < float(args.min_closeness):
            return 1
    return 0

def _cmd_tree_probe(args: argparse.Namespace) -> int:
    report = probe_task(
        args.title,
        description=args.description or "",
        hint=args.hint,
        expected=args.expected,
        backends=args.backends,
        tree_ref=args.file,
        nlp_dir=args.nlp_dir,
        create_card=bool(args.create_card),
        ready=bool(args.ready),
        board_domain=args.board_domain,
    )
    if args.json:
        _emit_json(report)
    else:
        print(render_probe_report(report))
    return 0


def _cmd_tree_board(args: argparse.Namespace) -> int:
    action = args.board_cmd
    if action == "list":
        payload: Any = board_list(
            statuses=args.status,
            labels=args.label or (),
            mine=bool(args.mine),
            include_all=bool(args.all),
            scope=args.scope,
            domain=args.domain,
        )
    elif action == "next":
        payload = board_next(
            labels=args.label or (),
            scope=args.scope,
            domain=args.domain,
        )
    elif action == "show":
        payload = board_show(args.card)
    elif action == "add":
        body = args.body_file.read_text(encoding="utf-8") if args.body_file else (args.body or "")
        metadata = None
        if args.meta_json:
            try:
                parsed_meta = json.loads(args.meta_json)
            except json.JSONDecodeError as exc:
                raise ValueError(f"--meta-json must be valid JSON ({exc}).") from exc
            if not isinstance(parsed_meta, dict):
                raise ValueError("--meta-json must be a JSON object.")
            metadata = parsed_meta
        payload = board_add(
            args.title,
            body=body,
            scope=args.scope,
            priority=args.priority,
            ready=bool(args.ready),
            kind=args.kind,
            labels=args.label or (),
            metadata=metadata,
            domain=args.domain,
            deduplicate=bool(args.deduplicate),
        )
    elif action == "claim":
        payload = board_claim(args.card, branch=args.branch, force=bool(args.force))
    elif action == "comment":
        payload = board_comment(args.card, args.text)
    elif action == "move":
        payload = board_move(args.card, args.status, note=args.note or "", force=bool(args.force))
    elif action == "release":
        payload = board_release(args.card, note=args.note or "", force=bool(args.force))
    else:
        raise ValueError(f"Unknown Soul Tree board subcommand: {action!r}.")

    if args.json:
        _emit_json(payload)
    else:
        print(render_board_result(action, payload))
    return 0


# ---------------------------------------------------------------------------
# Interactive terminal helpers (for humans; bypassed by flags / --json)
# ---------------------------------------------------------------------------

_ROOT_CHOICES = ("physical", "mental", "financial", "social")
_PRIORITY_LABELS = {
    1: "Critical",
    2: "High",
    3: "Normal",
    4: "Low",
    5: "Someday",
}


def _prompt(prompt_text: str, *, default: Optional[str] = None) -> str:
    try:
        raw = input(prompt_text)
    except (EOFError, KeyboardInterrupt) as exc:
        raise _CancelledError() from exc
    value = raw.strip()
    if not value and default is not None:
        return default
    return value


class _CancelledError(Exception):
    """Raised when the user cancels an interactive CLI menu."""


def _prompt_yes_no(prompt_text: str, *, default: bool = True) -> bool:
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        ans = _prompt(prompt_text + suffix, default="y" if default else "n").lower()
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        print("  Please enter y or n.")


def _prompt_add_task(args: argparse.Namespace) -> Optional[dict[str, Any]]:
    print("\n=== Add Atma Task ===")
    title = (args.title or "").strip()
    while not title:
        title = _prompt("Title: ")
        if not title:
            print("  Title is required.")

    description = args.description
    if description is None:
        raw_desc = _prompt("Description / intended outcome (optional): ", default="")
        description = raw_desc or None

    category = args.category
    if category is None:
        print("\nCategory (Soul Tree root):")
        print("  [0] Auto-classify (recommended)")
        for idx, root in enumerate(_ROOT_CHOICES, start=1):
            print(f"  [{idx}] {root}")
        while True:
            pick = _prompt("Choose [0]: ", default="0").lower()
            if pick in ("0", "auto", ""):
                category = None
                break
            if pick in _ROOT_CHOICES:
                category = pick
                break
            if pick.isdigit() and 1 <= int(pick) <= len(_ROOT_CHOICES):
                category = _ROOT_CHOICES[int(pick) - 1]
                break
            print(f"  Enter 0-{len(_ROOT_CHOICES)} or a category name.")

    # Kind stays out of the menu: Odin decides it, and --kind/--schedule or edit-task override it.
    kind = args.kind
    schedule = args.schedule
    if kind == "routine" and not schedule:
        schedule = _prompt('How often? (e.g. "3x a week", "every day"): ', default="") or None

    priority = args.priority
    if priority is None:
        print("\nPriority:")
        print("  [1] Critical  [2] High  [3] Normal (default)  [4] Low  [5] Someday")
        while True:
            pick = _prompt("Choose [3]: ", default="3")
            if pick.isdigit() and 1 <= int(pick) <= 5:
                priority = int(pick)
                break
            print("  Enter a number from 1 to 5.")

    print("\n--- Review ---")
    print(f"  Title:       {title}")
    print(f"  Description: {description or '(none)'}")
    print(f"  Category:    {category or 'Auto-classify'}")
    print(f"  Kind:        {kind or 'Auto'}{f' ({schedule})' if schedule else ''}")
    print(f"  Priority:    {priority} ({_PRIORITY_LABELS.get(priority, priority)})")
    if not _prompt_yes_no("Submit task?", default=True):
        print("Cancelled.")
        return None
    return {
        "title": title,
        "description": description,
        "category": category,
        "priority": priority,
        "kind": kind,
        "schedule": schedule,
    }


def _pick_active_task(action_label: str) -> Optional[dict[str, Any]]:
    from utils.dharma import fetch_tasks

    tasks = fetch_tasks(active_only=True, owner_id=_owner_id())
    if not tasks:
        print("No active tasks found.")
        return None
    print(f"\n=== Select Task to {action_label} ===")
    for idx, task in enumerate(tasks, start=1):
        cat = task.get("category") or "unclassified"
        print(f"  [{idx}] #{task['id']} [{cat}] (p{task.get('priority', 3)}) {task['title']}")
    print("  [0] Cancel")
    while True:
        pick = _prompt(f"Choose [0-{len(tasks)}]: ", default="0")
        if pick == "0":
            print("Cancelled.")
            return None
        if pick.isdigit() and 1 <= int(pick) <= len(tasks):
            return tasks[int(pick) - 1]
        print(f"  Enter a number from 0 to {len(tasks)}.")


def _cmd_migrate(args: argparse.Namespace) -> int:
    db_url = _resolve_db_url()
    scripts_dir = str(Path(__file__).resolve().parent / "api" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import io
    import migrate as migrate_mod

    buf = io.StringIO()
    versions = migrate_mod.migrate(
        db_url,
        baseline=bool(args.baseline),
        status=bool(args.status),
        out=buf,
    )
    if args.json:
        _emit_json(
            {
                "action": "status" if args.status else "migrated",
                "pending" if args.status else "applied": versions,
                "output": buf.getvalue().strip().splitlines(),
            }
        )
    else:
        output = buf.getvalue().rstrip()
        if output:
            print(output)
    return 0


# ---------------------------------------------------------------------------
# Machine CLI installation (`atma install-cli`)
# ---------------------------------------------------------------------------

def _cmd_install_cli(args: argparse.Namespace) -> int:
    source = Path(__file__).resolve().parent / "bin" / "atma"
    if not source.is_file():
        raise FileNotFoundError(f"Atma launcher not found at {source}")
    bin_dir = Path(args.bin_dir).expanduser()
    target = bin_dir / "atma"

    if args.uninstall:
        removed = False
        if target.is_symlink() or target.exists():
            if not target.is_symlink():
                raise RuntimeError(f"Refusing to remove non-symlink at {target}")
            target.unlink()
            removed = True
        payload = {"action": "uninstalled", "target": str(target), "removed": removed}
        if args.json:
            _emit_json(payload)
        else:
            print(f"Removed symlink {target}" if removed else f"No symlink found at {target}")
        return 0

    bin_dir.mkdir(parents=True, exist_ok=True)
    if target.exists() and not target.is_symlink():
        raise RuntimeError(f"Non-symlink file already exists at {target}; move it before installing.")
    if target.is_symlink():
        target.unlink()
    target.symlink_to(source)

    path_entries = [os.path.realpath(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    on_path = os.path.realpath(str(bin_dir)) in path_entries
    payload = {
        "action": "installed",
        "source": str(source),
        "target": str(target),
        "on_path": on_path,
    }
    if args.json:
        _emit_json(payload)
    else:
        print(f"Installed atma CLI: {target} -> {source}")
        if on_path:
            print("`atma` is on your PATH. Try: atma add-task")
        else:
            print(f"Add to your shell profile (~/.zprofile): export PATH=\"{bin_dir}:$PATH\"")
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

    interactive = bool(getattr(args, "interactive", False)) or args.title is None
    if interactive:
        if args.json:
            raise ValueError("Task title is required with --json (interactive menu is for terminal use).")
        collected = _prompt_add_task(args)
        if collected is None:
            return 0
        title = collected["title"]
        description = collected["description"]
        category = collected["category"]
        priority = collected["priority"]
        kind = collected["kind"]
        schedule = collected["schedule"]
    else:
        title = args.title
        description = args.description
        category = args.category
        priority = 3 if args.priority is None else args.priority
        kind = args.kind
        schedule = args.schedule

    if not (1 <= priority <= 5):
        raise ValueError("Priority must be between 1 and 5.")
    from utils import cadence, governance
    from utils.data import TaskCreate

    routine = None
    if schedule:
        inferred = cadence.infer(schedule)
        if inferred is None:
            raise ValueError(f'Could not read the schedule {schedule!r}. Try "3x a week", "every day" or "every 2 days".')
        routine = inferred.routine
        if kind in (None, "auto"):
            kind = "routine"

    owner = _owner_id()
    verification = None
    raw_ver = getattr(args, "verification", None)
    if raw_ver is not None:
        verification = _parse_verification_json(raw_ver, allow_null=False)
    task_in = TaskCreate(
        title=title,
        description=description,
        category=category,
        priority=priority,
        kind=kind,
        routine=routine,
        verification=verification,
    )
    row = _normalize_row(governance.create(task_in, assigned=owner, creator=owner, reporter="cli"))
    if args.json:
        _emit_json(row)
    else:
        print(_describe_created(row))
    return 0


def _describe_routine(rule: Optional[dict[str, Any]]) -> str:
    if not rule:
        return ""
    if rule.get("kind") == "weekly":
        return f"{rule.get('count')}x a week"
    count = int(rule.get("count") or 1)
    return "every day" if count == 1 else f"every {count} days"


def _tag_label(decision: Optional[dict[str, Any]]) -> str:
    """The Soul Tree path a capture decision linked, or what it suggested."""
    decision = decision or {}
    for key, linked in (("paths", True), ("suggestion", False)):
        items = decision.get(key) or []
        if items and isinstance(items[0], dict) and items[0].get("path"):
            first = items[0]
            label = " → ".join([str(first.get("category", "")).title(), *first["path"]])
            return label if linked else f"suggested: {label}"
    if decision.get("path"):
        return " → ".join([str(decision.get("assigned_category", "")).title(), *decision["path"]])
    return ""


def _describe_created(row: dict[str, Any]) -> str:
    kind = row.get("kind") or "task"
    decision = row.get("classification") or {}
    # "Created <kind> #ID [category] (pN): title" stays the first part; scripts read it.
    line = f"Created {kind} #{row['id']} [{row['category']}] (p{row['priority']}): {row['title']}"
    if kind == "errand":
        how = "you said so" if decision.get("kind_source") == "owner" else "Odin: no Soul Tree growth"
        line += f"  ({how}; tracked, no points)"
    else:
        line += f"  → {_tag_label(decision) or 'needs context'}"
    if row.get("routine"):
        line += f"  · {_describe_routine(row['routine'])}"
        if decision.get("schedule_inferred"):
            line += f" (from \"{decision['schedule_inferred'].get('phrase')}\")"
    return line


def _cmd_task_list(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db
    from utils import homes
    from utils.dharma import fetch_tasks, filter_tasks_by_category

    tasks = filter_tasks_by_category(fetch_tasks(active_only=not args.all, owner_id=_owner_id()), args.category)
    homes.add_task_paths(tasks)
    if getattr(args, "kind", None):
        tasks = [task for task in tasks if task.get("kind") == args.kind]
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
            kind = task.get("kind") or "task"
            print(
                f"#{task['id']:<4} {status:<8} p{task.get('priority', 3)} {kind:<8} "
                f"{(task.get('category') or 'unclassified'):<12} {task['title']}{suffix}"
            )
    return 0


def _cmd_task_show(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db

    task_id = args.id
    if task_id is None:
        if args.json:
            raise ValueError("Task ID is required with --json.")
        picked = _pick_active_task("Inspect")
        if picked is None:
            return 0
        task_id = picked["id"]

    task = _owned_task(task_id)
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
    from utils import governance, rule_versions
    task["verification_history"] = rule_versions.history_for_task(task["id"])
    with db.cursor() as cur:
        task["classification_history"] = [_normalize_row(dict(r)) for r in governance.history(cur, task["id"])]

    if args.json:
        _emit_json(task)
    else:
        status = "active" if task.get("is_active") else "archived"
        print(f"Task #{task['id']}: {task['title']}")
        print(f"  Status:      {status}")
        print(f"  Kind:        {task.get('kind') or 'task'}"
              + (f" ({_describe_routine(task['routine'])})" if task.get("routine") else ""))
        print(f"  Category:    {task.get('category')}")
        print(f"  Priority:    {task.get('priority')}")
        if task.get("description"):
            print(f"  Description: {task['description']}")
        if task["tags"]:
            print(f"  Tags:        {', '.join(t['name'] for t in task['tags'])}")
        if task.get("verification"):
            print(f"  Verification:{json.dumps(task['verification'], sort_keys=True)}")
        if task.get("verification_version"):
            print(f"  Verification version: {task['verification_version']}")
        print(f"  Completions: {len(completions)}")
        if task["classification_history"]:
            print("  Classification history:")
            for change in task["classification_history"]:
                print(f"    {_describe_change(change)}")
    return 0


def _path_text(paths: list[dict[str, Any]], category: Optional[str] = None) -> str:
    return ", ".join("/".join([p.get("category") or "", *p.get("path", [])]) for p in paths) or (category or "-")


def _describe_change(change: dict[str, Any]) -> str:
    """One classification history row: when, how, who, and the node before and after."""
    when = str(change.get("created_at") or "")[:16].replace("T", " ")
    return (f"{when}  {change['method']:<8} {change['kind']:<12} by {change.get('actor') or change.get('source') or '?'}: "
            f"{_path_text(change.get('previous_paths') or [])} -> "
            f"{_path_text(change.get('corrected_paths') or [], change.get('corrected_category'))}")


def _cmd_task_edit(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()

    task_id = args.id
    if task_id is not None:
        _owned_task(task_id)
    if task_id is not None and (
        getattr(args, "kind", None)
        or getattr(args, "schedule", None)
        or getattr(args, "verification", None) is not None
    ):
        return _edit_task_kind(args)
    interactive = bool(getattr(args, "interactive", False)) or task_id is None
    if interactive:
        if args.json:
            raise ValueError("Task ID and fields are required with --json.")
        if task_id is None:
            picked = _pick_active_task("Edit")
            if picked is None:
                return 0
            current = picked
            task_id = current["id"]
        else:
            current = _owned_task(task_id)

        print(f"\n=== Edit Task #{task_id} (press Enter to keep current) ===")
        new_title = _prompt(f"Title [{current['title']}]: ", default=current["title"])
        cur_desc = current.get("description") or ""
        new_desc = _prompt(f"Description [{cur_desc or 'none'}]: ", default=cur_desc)
        cur_cat = current.get("category") or "unclassified"
        print(f"Category [{cur_cat}] (Enter to keep, or choose physical/mental/financial/social):")
        new_cat = _prompt("Category: ", default=cur_cat).lower()
        cur_prio = int(current.get("priority") or 3)
        while True:
            raw_prio = _prompt(f"Priority (1-5) [{cur_prio}]: ", default=str(cur_prio))
            if raw_prio.isdigit() and 1 <= int(raw_prio) <= 5:
                new_prio = int(raw_prio)
                break
            print("  Enter a number from 1 to 5.")

        update_data: dict[str, Any] = {}
        if new_title != current["title"]:
            update_data["title"] = new_title
        if new_desc != cur_desc:
            update_data["description"] = new_desc or None
        if new_cat != cur_cat:
            if new_cat not in (*_ROOT_CHOICES, "unclassified"):
                raise ValueError(f"Unknown category {new_cat!r}.")
            update_data["category"] = new_cat
        if new_prio != cur_prio:
            update_data["priority"] = new_prio
        if not update_data:
            print("No changes.")
            return 0
        if not _prompt_yes_no("Save changes?", default=True):
            print("Cancelled.")
            return 0
    else:
        update_data = {}
        if args.title is not None:
            if not args.title.strip():
                raise ValueError("Task title cannot be empty.")
            update_data["title"] = args.title.strip()
        if args.description is not None:
            update_data["description"] = args.description
        if args.category is not None:
            update_data["category"] = args.category
        if args.priority is not None:
            if not (1 <= args.priority <= 5):
                raise ValueError("Priority must be between 1 and 5.")
            update_data["priority"] = args.priority

        if not update_data:
            raise ValueError("Provide at least one field to edit (--title, --description, --category, --priority).")

    # Through governance, like the API: a category change keeps the classification history, and a
    # new title or description re-suggests a node Atma chose. Archived tasks stay editable here.
    from utils import governance
    task = governance.edit(task_id, update_data, reporter="cli")
    if not task:
        raise LookupError(f"Task #{task_id} not found.")
    task = _normalize_row(dict(task))
    if args.json:
        _emit_json(task)
    else:
        print(f"Updated task #{task['id']} [{task['category']}] (p{task['priority']}): {task['title']}")
    return 0


def _edit_task_kind(args: argparse.Namespace) -> int:
    """`edit-task ID --kind ...`/`--schedule ...`: re-file through governance, which records feedback."""
    from utils import cadence, governance

    changes: dict[str, Any] = {}
    for field in ("title", "description", "category", "priority"):
        value = getattr(args, field, None)
        if value is not None:
            changes[field] = value
    if args.schedule:
        inferred = cadence.infer(args.schedule)
        if inferred is None:
            raise ValueError(f'Could not read the schedule {args.schedule!r}. Try "3x a week" or "every day".')
        changes["routine"] = inferred.routine
    if args.kind:
        changes["kind"] = args.kind
    if args.kind == "task" and not args.schedule:
        changes["routine"] = None  # a one-off: drop any schedule
    if getattr(args, "verification", None) is not None:
        changes["verification"] = _parse_verification_json(args.verification, allow_null=True)
    task = governance.edit(args.id, changes, reporter="cli")
    if not task:
        raise LookupError(f"Task #{args.id} not found.")
    task = _normalize_row(dict(task))
    if args.json:
        _emit_json(task)
    else:
        print(f"Updated task #{task['id']}: now {task.get('kind') or 'task'}"
              + (f" [{_tag_label(task.get('classification'))}]" if task.get("kind") != "errand" and _tag_label(task.get("classification")) else "")
              + f": {task['title']}")
    return 0


def _cmd_task_reclassify(args: argparse.Namespace) -> int:
    """`task reclassify ID`: set, clear or re-suggest the Soul Tree node, archived tasks included."""
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import governance, router
    from utils.db import db

    tag_id = args.tag
    if args.path:
        category, *names = [part.strip() for part in args.path.strip("/").split("/") if part.strip()]
        if not names:
            raise ValueError('Give a path below a root, e.g. "mental/Reading and Research".')
        with db.cursor() as cur:
            tag_id = router.find_tree_tag(cur, category.lower(), names)
        if tag_id is None:
            raise LookupError(f"No tag for {args.path!r}. Run `atma tree sync` to add it, or pass --tag.")
    if tag_id is not None:
        action = "set"
    elif args.clear:
        action = "clear"
    elif args.accept is not None:
        action = "accept"
    else:
        action = "resuggest"
    if args.one_home and action != "set":
        raise ValueError("--one-home goes with --tag or --path.")
    task = governance.reclassify(args.id, action, tag_id=tag_id, index=args.accept or 0, actor="cli",
                                 second_home=False if args.one_home else None)
    if not task:
        raise LookupError(f"Task #{args.id} not found.")
    task = _normalize_row(dict(task))
    if args.json:
        _emit_json(task)
    else:
        label = _tag_label(task.get("classification")) or task.get("category") or "unclassified"
        print(f"Reclassified task #{task['id']} ({action}): {label}: {task['title']}")
    return 0


def _cmd_task_complete(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.data import CompletionData
    from utils.dharma import DharmaError, complete_task_record

    task_id = args.id
    notes = args.notes
    quality = args.quality
    if task_id is None:
        if args.json:
            raise ValueError("Task ID is required with --json.")
        picked = _pick_active_task("Complete")
        if picked is None:
            return 0
        task_id = picked["id"]
        if not notes:
            notes = _prompt("Completion notes (optional): ", default="")
        if quality is None:
            while True:
                raw_q = _prompt("Quality 1-5 [3]: ", default="3")
                if raw_q.isdigit() and 1 <= int(raw_q) <= 5:
                    quality = int(raw_q)
                    break
                print("  Enter a number from 1 to 5.")
        if not _prompt_yes_no(f"Mark task #{task_id} ({picked['title']}) complete?", default=True):
            print("Cancelled.")
            return 0
    if quality is None:
        quality = 3
    if not (1 <= quality <= 5):
        raise ValueError("Quality must be between 1 and 5.")

    try:
        result = complete_task_record(
            task_id,
            CompletionData(notes=notes or "", quality=quality),
            owner=_owner_id(),
        )
    except DharmaError as exc:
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

    task_id = args.id
    if task_id is None:
        if args.json:
            raise ValueError("Task ID is required with --json.")
        picked = _pick_active_task("Archive")
        if picked is None:
            return 0
        task_id = picked["id"]
        if not _prompt_yes_no(f"Archive task #{task_id} ({picked['title']})?", default=False):
            print("Cancelled.")
            return 0

    from utils import governance
    from utils.dharma import fetch_tasks

    task = governance.edit(task_id, {"is_active": False}, owner=_owner_id(), reporter="cli")
    if not task:  # already archived is still a success, so a script can run this twice
        rows = fetch_tasks(owner_id=_owner_id(), task_id=task_id)
        if not rows:
            raise LookupError(f"Task #{task_id} not found.")
        task = rows[0]
    task = _normalize_row(dict(task))
    if args.json:
        _emit_json(task)
    else:
        print(f"Archived task #{task['id']}: {task['title']}")
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

_KIND_CHOICES = ("auto", "task", "routine", "errand")


def _add_task_add_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("title", nargs="?", default=None, help="Task title (omit for interactive menu).")
    p.add_argument("--description", default=None, help="Optional task description.")
    p.add_argument("--category", default=None, help="Optional root category hint.")
    p.add_argument("--kind", choices=_KIND_CHOICES, default=None,
                   help="auto (default): Odin decides growth or errand, and schedule words make a routine. "
                        "task/routine: growth. errand: tracked, never on the Soul Tree, no points.")
    p.add_argument("--schedule", default=None,
                   help='How often, for a routine: "3x a week", "every day", "every other day", "on mondays and thursdays".')
    p.add_argument("--priority", type=int, default=None, help="Task priority from 1 to 5 (default: 3).")
    p.add_argument("--verification", default=None, help="Optional Dokim verification JSON policy/rule.")
    p.add_argument("-i", "--interactive", action="store_true", help="Launch interactive task menu.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_add)


def _cmd_task_feedback(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils.db import db

    rows = db.query(
        "SELECT f.id, f.task_id, f.kind, f.predicted, f.corrected_category, f.corrected_paths, f.source, "
        "f.created_at, t.title, t.description FROM public.classification_feedback f "
        "JOIN public.tasks t ON t.id = f.task_id ORDER BY f.id"
    )
    rows = [_normalize_row(dict(r)) for r in rows]
    if args.json:
        _emit_json(rows)
    elif not rows:
        print("No classification feedback yet.")
    else:
        for r in rows:
            got = ", ".join("/".join([p.get("category") or "", *p.get("path", [])]) for p in r["corrected_paths"]) \
                or (r["corrected_category"] or "-")
            print(f"#{r['task_id']:<5} {r['kind']:<12} {r['title']} -> {got}")
    return 0


# ---------------------------------------------------------------------------
# External-action log subcommands (`atma external-actions ...`)
# ---------------------------------------------------------------------------

_EXTERNAL_ACTION_STATUSES = ("open", "reviewed", "planned", "embedded", "dismissed")
_EXTERNAL_ACTION_REVIEW_TARGETS = ("reviewed", "planned", "embedded", "dismissed")


def _cmd_external_actions_list(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import external_actions

    rows = external_actions.list_external_actions(
        owner_id=_owner_id(),
        service=args.service,
        review_status=args.status,
        gap_category=args.gap_category,
        since=args.since,
        limit=args.limit,
    )
    if args.json:
        _emit_json(rows)
    elif not rows:
        print("No external actions found.")
    else:
        for row in rows:
            gap = f"  [gap:{row['gap_category']}]" if row.get("gap_category") else ""
            print(
                f"#{row['id']:<4} [{row['review_status']:<9}] "
                f"{row['service']}/{row['action']} ({row['connection_name']}) "
                f"{row['occurred_at']}  {row['summary']}{gap}"
            )
    return 0


def _cmd_external_actions_summary(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import external_actions

    summary = external_actions.summarize_external_actions(
        owner_id=_owner_id(),
        review_status=args.status,
        since=args.since,
    )
    if args.json:
        _emit_json(summary)
    elif summary["total"] == 0:
        print("No external actions found.")
    else:
        print(f"External actions: {summary['total']}")
        for heading, key in (
            ("By service", "by_service"),
            ("By action", "by_action"),
            ("By gap category", "by_gap_category"),
            ("By review status", "by_review_status"),
        ):
            counts = summary[key]
            if counts:
                print(f"{heading}:")
                for label, count in counts.items():
                    print(f"  {label}: {count}")
    return 0


def _cmd_external_actions_review(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import external_actions
    from utils.db import db

    row = external_actions.review_external_action(
        db,
        _owner_id(),
        args.id,
        args.status,
        note=args.note,
    )
    if args.json:
        _emit_json(row)
    else:
        suffix = f" ({row['review_note']})" if row.get("review_note") else ""
        print(f"Updated external action #{row['id']}: {row['review_status']}{suffix}")
    return 0


# ---------------------------------------------------------------------------
# Plugin subcommands (`atma plugin ...`)
# ---------------------------------------------------------------------------

def _parse_plugin_kv_options(pairs: Optional[Sequence[str]]) -> Optional[dict[str, Any]]:
    if not pairs:
        return None
    out: dict[str, Any] = {}
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"invalid --option {item!r}: expected KEY=VALUE")
        key, raw_val = item.split("=", 1)
        key = key.strip()
        val_str = raw_val.strip()
        try:
            val: Any = json.loads(val_str)
        except json.JSONDecodeError:
            val = val_str
        out[key] = val
    return out


def _cmd_plugin_auth(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    scopes = [s for s in args.scopes.replace(",", " ").split() if s] if args.scopes else None
    summary = plugins.auth_plugin(
        args.plugin_id,
        client_id=args.client_id,
        client_secret=args.client_secret,
        redirect_uri=args.redirect_uri,
        scopes=scopes,
        token_file=args.token_file,
        no_browser=bool(args.no_browser),
        manual=bool(args.manual),
        timeout_s=int(args.timeout),
    )
    if args.json:
        _emit_json(summary)
    else:
        print(f"{summary['plugin_id']}: authorized; tokens saved to {summary['token_file']} (mode 0600)")
    return 0


def _cmd_plugin_list(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    items = plugins.list_plugin_configs(owner_id=_owner_id(), atma_only=bool(args.atma_only))
    if args.json:
        _emit_json(items)
        return 0
    for item in items:
        state = "enabled" if item.get("enabled") else "disabled"
        auth_ok = "auth:ok" if item.get("auth", {}).get("configured") else "auth:missing"
        health = item.get("last_health_status") or "-"
        managed = item.get("managed_by") or "atma"
        dokim_flag = "dokim:yes" if item.get("dokim_registered") else "dokim:no"
        print(
            f"{item['plugin_id']:<16} {state:<9} managed:{managed:<5} {dokim_flag:<10} "
            f"{auth_ok:<13} health:{health}"
        )
    return 0


def _cmd_plugin_enable_or_config(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    streams = [s.strip() for s in args.streams.split(",") if s.strip()] if args.streams else None
    options = _parse_plugin_kv_options(args.option)
    fn = plugins.enable_plugin if args.plugin_cmd == "enable" else plugins.configure_plugin
    row = fn(
        args.plugin_id,
        owner_id=_owner_id(),
        streams=streams,
        poll_schedule=args.schedule,
        options=options,
    )
    if args.json:
        _emit_json(row)
    else:
        print(
            f"{row['plugin_id']}: enabled={row['enabled']} managed_by={row['managed_by']} "
            f"dokim_registered={row['dokim_registered']} streams={','.join(row['streams'])} "
            f"schedule={row['poll_schedule']!r}"
        )
    return 0


def _cmd_plugin_disable(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    row = plugins.disable_plugin(args.plugin_id, owner_id=_owner_id())
    if args.json:
        _emit_json(row)
    else:
        print(f"{row['plugin_id']}: disabled")
    return 0


def _cmd_plugin_health(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    owner = _owner_id()
    if args.all_plugins or not args.plugin_id:
        targets = [item["plugin_id"] for item in plugins.list_plugin_configs(owner_id=owner) if item.get("registered")]
    else:
        targets = [args.plugin_id]
    results = {pid: plugins.check_plugin_health(pid, owner_id=owner) for pid in targets}
    if args.json:
        _emit_json(results)
    else:
        for pid, r in results.items():
            hint = f" ({r['account_hint']})" if r.get("account_hint") else ""
            print(f"{pid:<16} {r['status']:<14} {r['latency_ms']:>4}ms  {r['detail']}{hint}")
    return 0 if all(r.get("ok") for r in results.values()) else 1


def _cmd_plugin_health_report(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import plugins

    result = plugins.report_plugin_health(
        args.provider,
        status=args.status,
        detail=args.detail,
        checked_at=args.checked_at,
        owner_id=_owner_id(),
        managed_by=args.managed_by,
        sync_status=args.sync_status,
        streams=[s for s in (args.streams or "").split(",") if s] or None,
        poll_schedule=args.poll_schedule,
    )
    if args.json:
        _emit_json(result)
    else:
        print(f"{result['plugin_id']}: status={result['status']}")
    return 0


def _cmd_plugin_sync(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    if not args.json:
        plugins.enable_unconfigured_skip_logging()

    owner = _owner_id()
    run_dokim = not bool(getattr(args, "no_dokim", False))
    if args.all_plugins or not args.plugin_id:
        results = plugins.sync_all_plugins(
            owner_id=owner,
            since=args.since,
            force=bool(args.force),
            dry_run=bool(args.dry_run),
            run_dokim=run_dokim,
        )
    else:
        results = [
            plugins.sync_plugin(
                args.plugin_id,
                owner_id=owner,
                since=args.since,
                force=bool(args.force),
                dry_run=bool(args.dry_run),
                run_dokim=run_dokim,
            )
        ]
    if args.json:
        _emit_json(results)
    else:
        for r in results:
            if r.get("skipped"):
                # not_configured is logged once at info inside the sync. Other skips
                # (an Omni-managed plugin) still print on every run.
                if r.get("status") != "not_configured":
                    print(f"{r['plugin_id']:<16} skipped  ({r.get('reason', '')})")
            else:
                status = "ok" if r.get("ok") else "failed"
                dokim_note = ""
                if isinstance(r.get("dokim"), dict):
                    dk = r["dokim"]
                    dokim_note = f" dokim(verified={dk.get('verified', 0)}, proactive={dk.get('proactive_completed', 0)})"
                print(
                    f"{r['plugin_id']:<16} {status:<8} pulled={r.get('records_pulled', 0)} "
                    f"upserted={r.get('records_upserted', 0)}{dokim_note}"
                )
    return 0 if all(r.get("ok") for r in results) else 1


def _cmd_plugin_ingest(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    jsonl_text = sys.stdin.read()
    result = plugins.ingest_plugin_records(
        args.provider,
        jsonl_text,
        owner_id=_owner_id(),
        managed_by=args.managed_by,
        run_dokim=bool(getattr(args, "run_dokim", False)),
    )
    if args.json:
        _emit_json(result)
    else:
        print(
            f"{result['plugin_id']}: ingested={result['records_pulled']} "
            f"upserted={result['records_upserted']} managed_by={result['managed_by']}"
        )
    return 0 if result.get("ok") else 1


def _cmd_plugin_export(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    payload = plugins.export_plugins_json(owner_id=_owner_id(), plugin_id=args.provider)
    if args.json:
        _emit_json(payload)
    else:
        print(
            f"exported {len(payload['configs'])} config(s) and {len(payload['records'])} record(s) "
            "(pass --json for machine output)"
        )
    return 0


def _cmd_plugin_handoff(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    row = plugins.handoff_plugin(
        args.provider,
        owner_id=_owner_id(),
        managed_by=args.managed_by,
    )
    if args.json:
        _emit_json(row)
    else:
        print(f"{row['plugin_id']}: managed_by={row['managed_by']}")
    return 0


def _cmd_plugin_contract(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import plugins

    if args.plugin_id:
        data: Any = plugins.get_plugin_data_contract(args.plugin_id)
        items = [data]
    else:
        items = plugins.list_plugin_data_contracts()
        data = items
    if args.json:
        _emit_json(data)
    else:
        for c in items:
            streams = ",".join(s["stream"] for s in c["streams"])
            sched = c["default_pull"]["poll_schedule"]
            print(f"{c['plugin_id']:<16} v{c['version']:<8} streams={streams} schedule={sched!r}")
    return 0


def _parse_verification_json(raw: str, *, allow_null: bool = True) -> Optional[dict[str, Any]]:
    text = (raw or "").strip()
    if allow_null and text.lower() in ("null", "none", ""):
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--verification must be valid JSON ({exc}).") from exc
    if parsed is None:
        if allow_null:
            return None
        raise ValueError("--verification must be a JSON object.")
    if not isinstance(parsed, dict):
        raise ValueError("--verification must be a JSON object.")
    return parsed


# ---------------------------------------------------------------------------
# Dokim subcommands (`atma dokim ...`)
# ---------------------------------------------------------------------------

def _cmd_dokim_providers(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim

    rows = dokim.list_providers(owner_id=_owner_id(), include_builtins=not bool(args.no_builtins))
    if args.json:
        _emit_json(rows)
        return 0
    if not rows:
        print("No Dokim providers registered.")
        return 0
    for p in rows:
        sigs = ",".join(p.get("signal_types") or []) or "-"
        subs = ",".join(p.get("suggested_subtrees") or []) or "-"
        prec = p.get("precedence") or {}
        rank = prec.get("best_rank")
        rank_str = f"  rank:{rank}" if rank is not None else ""
        h_state = p.get("health_state") or "healthy"
        h_str = f"  [{h_state}:{p.get('last_health_status')}]" if h_state != "healthy" else ""
        print(f"{p['provider_id']:<18} {p['kind']:<17} signals:{sigs:<24} subtrees:{subs}{rank_str}{h_str}")
    return 0


def _cmd_dokim_groups(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import dokim_groups, dokim_rules

    groups = dokim_groups.load()
    rows = groups.groups
    if args.node:
        found = groups.for_node(dokim_rules.normalize_subtree_slug(args.node))
        rows = (found,) if found else ()
    if args.json:
        _emit_json([{"id": g.id, "name": g.name, "proof": g.proof, "nodes": list(g.nodes),
                     "rule": g.rule, "note": g.note} for g in rows])
        return 0
    if not rows:
        print(f"{args.node} is in no Dokim group; its check-ins stay unverified." if args.node
              else "No Dokim groups.")
    for g in rows:
        print(f"{g.id:<14} {g.proof:<12} {'plugin' if g.rule else 'unverified':<11} {', '.join(g.nodes)}")
    return 0


def _cmd_dokim_rules_list(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim

    rows = dokim.list_subtree_rules(
        owner_id=_owner_id(),
        subtree_slug=args.subtree,
        enabled_only=bool(args.enabled_only),
    )
    if args.json:
        _emit_json(rows)
        return 0
    if not rows:
        print("No Dokim subtree rules configured.")
        return 0
    for r in rows:
        state = "enabled" if r["enabled"] else "disabled"
        clauses = len((r.get("rule") or {}).get("clauses") or [])
        print(f"#{r['id']:<4} {r['subtree_slug']:<26} {r['name']:<20} {state:<9} prio:{r['priority']:<4} clauses:{clauses} v{r.get('version') or 1}")
    return 0


def _cmd_dokim_rules_set(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim, dokim_rules

    if args.preset:
        if args.preset == "gym":
            rule_obj = dokim_rules.gym_verification_rule()
        else:
            raise ValueError(f"Unknown preset {args.preset!r}")
    elif args.rule:
        try:
            rule_obj = json.loads(args.rule)
        except json.JSONDecodeError as exc:
            raise ValueError(f"--rule must be valid JSON ({exc}).") from exc
    else:
        raise ValueError("Provide --rule '<json>' or --preset gym.")

    row = dokim.upsert_subtree_rule(
        owner_id=_owner_id(),
        subtree_slug=args.subtree_slug,
        name=args.name,
        rule=rule_obj,
        enabled=not bool(args.disabled),
        priority=args.priority,
        reporter="cli",
    )
    if args.json:
        _emit_json(row)
    else:
        print(f"Saved Dokim rule #{row['id']} [{row['subtree_slug']}] {row['name']} (priority={row['priority']})")
    return 0


def _cmd_dokim_rules_delete(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim

    deleted = dokim.delete_subtree_rule(owner_id=_owner_id(), rule_id=args.id)
    if not deleted:
        raise LookupError(f"Dokim subtree rule #{args.id} not found.")
    payload = {"deleted": True, "id": args.id}
    if args.json:
        _emit_json(payload)
    else:
        print(f"Deleted Dokim subtree rule #{args.id}")
    return 0


def _cmd_dokim_checks(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim

    rows = dokim.list_checks(
        owner_id=_owner_id(),
        status=args.status,
        task_id=args.task_id,
        provider_id=args.provider,
        limit=args.limit,
    )
    if args.json:
        _emit_json(rows)
        return 0
    if not rows:
        print("No Dokim checks found.")
        return 0
    for c in rows:
        prov = c.get("provider_id") or "*"
        title = c.get("task_title") or f"task #{c['task_id']}"
        prec = c.get("precedence") or {}
        prec_str = ""
        if prec:
            first = next(iter(prec.values()), None)
            if isinstance(first, dict) and first.get("providers"):
                prec_str = f"  prec:{'>'.join(first['providers'])}"
        h_state = c.get("health_state") or "healthy"
        h_str = f"  [{h_state.upper()}]" if h_state != "healthy" else ""
        fb_str = "  [fallback]" if c.get("used_fallback") else ""
        print(
            f"#{c['id']:<4} [{c['status']:<8}] comp:{str(c.get('completion_id') or '-'):<5} "
            f"prov:{prov:<12} attempts:{c['attempts']}/{c['max_attempts']}{prec_str}{h_str}{fb_str}  {title}"
        )
    return 0


def _cmd_dokim_run(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim_runner

    summary = dokim_runner.run_dokim_checks(
        None,
        owner_id=_owner_id(),
        provider_id=args.provider,
        task_id=args.task_id,
        proactive=not bool(args.no_proactive),
        dry_run=bool(args.dry_run),
        force_due=bool(args.force_due) or bool(args.provider),
    )
    if args.json:
        _emit_json(summary)
        return 0
    mode = "[dry-run] " if args.dry_run else ""
    print(
        f"{mode}dokim run: checked={summary['checked']} verified={summary['verified']} "
        f"pending={summary['pending']} expired={summary['expired']} "
        f"proactive_completed={summary['proactive_completed']}"
    )
    return 0


def _cmd_dokim_status(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import dokim

    summary = dokim.status_summary(owner_id=_owner_id())
    if args.json:
        _emit_json(summary)
        return 0
    print(
        f"Dokim status (owner #{summary['owner_id']}): "
        f"providers={summary['providers_count']} "
        f"(plugins: {', '.join(summary['plugin_providers']) or 'none'}), "
        f"rules={summary['enabled_subtree_rules']}/{summary['subtree_rules_count']}, "
        f"pending_checks={summary['pending_checks']}"
    )
    return 0


def _cmd_mastery_show(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import mastery
    from utils.db import db

    with db.cursor() as cur:
        data = mastery.overview(cur, _owner_id(), args.subtree)
    if args.json:
        _emit_json(data)
        return 0
    print(f"{data['subtree']}: rank {data['rollup']['rank']} coverage {data['rollup']['coverage']}")
    for node in data["nodes"]:
        proj = node.get("projection") or {}
        print(f"  {node['node_id']:<42} {node['progress_mode']:<12} "
              f"{proj.get('rank') or 'unassessed'} {proj.get('demonstrated_score') or 0}")
    return 0


def _cmd_mastery_placement(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    from utils import placement
    from utils.db import db

    with db.cursor() as cur:
        data = placement.opt_out(cur, _owner_id(), args.subtree) if args.opt_out else placement.status(
            cur, _owner_id(), args.subtree)
    if args.json:
        _emit_json(data)
        return 0
    print(f"{data['subtree']}: opted_out={data['opted_out']} exam={data['exam']}")
    return 0


def _cmd_mastery_ingest(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    _resolve_db_url()
    import json
    from utils import japanese_evidence
    from utils.db import db

    payload = json.loads(args.payload)
    with db.cursor() as cur:
        data = japanese_evidence.ingest(cur, _owner_id(), args.provider, payload)
    if args.json:
        _emit_json(data)
        return 0
    print(f"{args.provider}: accepted={data.get('accepted')} mastery={data.get('mastery')} "
          f"duplicate={data.get('duplicate')}")
    return 0


def _add_task_list_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--all", action="store_true", help="Include archived/inactive tasks.")
    p.add_argument("--category", default=None, help="Filter by category.")
    p.add_argument("--kind", choices=("task", "routine", "errand"), default=None, help="Filter by Dharma kind.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_list)


def _add_task_show_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("id", nargs="?", type=int, default=None, help="Task ID (omit for interactive picker).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_show)


def _add_task_edit_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("id", nargs="?", type=int, default=None, help="Task ID (omit for interactive picker).")
    p.add_argument("--title", default=None, help="New task title.")
    p.add_argument("--description", default=None, help="New task description.")
    p.add_argument("--category", default=None, help="Manual category override.")
    p.add_argument("--priority", type=int, default=None, help="New priority (1-5).")
    p.add_argument("--kind", choices=("task", "routine", "errand"), default=None,
                   help="Re-file as growth (task/routine) or as an errand. Odin learns from errand corrections.")
    p.add_argument("--schedule", default=None, help='New routine schedule, e.g. "3x a week" (makes it a routine).')
    p.add_argument("--verification", default=None, help='Dokim verification JSON policy/rule (or "null" to clear).')
    p.add_argument("-i", "--interactive", action="store_true", help="Edit interactively.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_edit)


def _add_task_reclassify_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("id", type=int, help="Task ID, active or archived.")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--tag", type=int, default=None, help="Link this tag id.")
    which.add_argument("--path", default=None, help='Link this Soul Tree path, e.g. "mental/Reading and Research".')
    which.add_argument("--clear", action="store_true", help="Remove the Soul Tree node (unclassified).")
    which.add_argument("--resuggest", action="store_true", help="Classify the current title and description again.")
    which.add_argument("--accept", type=int, nargs="?", const=0, default=None, metavar="N",
                       help="Accept pending suggestion N (default 0).")
    p.add_argument("--one-home", action="store_true",
                   help="With --tag or --path: leave out the node's second home for this task.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_reclassify)


def _add_task_complete_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("id", nargs="?", type=int, default=None, help="Task ID (omit for interactive picker).")
    p.add_argument("--notes", default="", help="Optional completion notes.")
    p.add_argument("--quality", type=int, default=None, help="Completion quality from 1 to 5 (default: 3).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_complete)


def _add_task_archive_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("id", nargs="?", type=int, default=None, help="Task ID (omit for interactive picker).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_task_archive)


def _cmd_goals(args: argparse.Namespace) -> int:
    _ensure_api_on_path()
    from utils import goals

    actions = {
        "list": goals.list_goals, "show": goals.get_goal, "add": goals.create_goal,
        "update": goals.update_goal, "archive": goals.archive_goal,
        "anchor": goals.anchor_goal, "unanchor": goals.unanchor_goal,
    }
    fields = ("goal_id", "title", "description", "priority", "status", "tree_id", "node_id", "role", "source")
    options = {key: vars(args)[key] for key in fields if getattr(args, key, None) is not None}
    result = actions[args.action](owner_id=_owner_id(), **options)
    if args.json:
        _emit_json(result)
    else:
        for row in result if isinstance(result, list) else [result]:
            if "title" in row:
                print(f"#{row['id']} {row['title']} [{row['status']}, {row['priority']}]")
                if row["description"]:
                    print(f"  {row['description']}")
            for node in row.get("anchors", [row] if "node_id" in row else []):
                print(f"  #{node['goal_id']} {node['tree_id']} / {node['node_id']} "
                      f"({node['role']}, {node['source']})")
    return 0


def _add_goal_commands(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("list", "show", "add", "update", "archive", "anchor", "unanchor"):
        cmd = commands.add_parser(action)
        cmd.set_defaults(func=_cmd_goals)
        cmd.add_argument("--json", action="store_true")
        if action not in ("list", "add"):
            cmd.add_argument("goal_id", type=int)
        if action in ("add", "update"):
            cmd.add_argument("title" if action == "add" else "--title")
            cmd.add_argument("--description")
            cmd.add_argument("--priority", choices=("primary", "exploring"))
        if action in ("list", "add", "update"):
            cmd.add_argument("--status", choices=("active", "paused", "achieved", "archived"))
        if action in ("anchor", "unanchor"):
            cmd.add_argument("--tree-id", required=True)
            cmd.add_argument("--node-id", required=True)
        if action == "anchor":
            cmd.add_argument("--role", choices=("target", "supporting"))
            cmd.add_argument("--source", choices=("manual", "agent", "search"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atma",
        description="CLI-first Atma backend for Soul Tree management and task operations.",
    )
    sub = parser.add_subparsers(dest="domain", required=True)

    _add_goal_commands(sub.add_parser("goals", help="Manage Dharma goals and their tree anchors."))

    # --- top-level ergonomic task shortcuts ---
    _add_task_add_args(
        sub.add_parser("add-task", help="Create a task (opens interactive menu if title is omitted).")
    )
    _add_task_list_args(sub.add_parser("list-tasks", help="List Atma tasks."))
    _add_task_show_args(sub.add_parser("show-task", help="Show details for a task."))
    _add_task_edit_args(sub.add_parser("edit-task", help="Edit an existing task."))
    _add_task_complete_args(sub.add_parser("complete-task", help="Complete a task and award points."))
    _add_task_archive_args(sub.add_parser("archive-task", help="Archive a task without deleting history."))

    # --- database migrations ---
    mig = sub.add_parser("migrate", help="Apply pending Atma database migrations (or inspect with --status).")
    mig.add_argument("--status", action="store_true", help="List applied and pending migrations without changing the DB.")
    mig.add_argument("--baseline", action="store_true", help="Record 000_base.sql as applied on an existing Atma database.")
    mig.add_argument("--json", action="store_true", help="Emit JSON output.")
    mig.set_defaults(func=_cmd_migrate)

    # --- machine CLI installation ---
    inst = sub.add_parser("install-cli", help="Install or remove the `atma` command symlink on your PATH.")
    inst.add_argument(
        "--bin-dir",
        default=str(Path.home() / ".local" / "bin"),
        help="Target directory for the `atma` symlink (default: ~/.local/bin).",
    )
    inst.add_argument("--uninstall", action="store_true", help="Remove the installed `atma` symlink.")
    inst.add_argument("--json", action="store_true", help="Emit JSON output.")
    inst.set_defaults(func=_cmd_install_cli)

    # --- tree / soul-tree ---
    tree_p = sub.add_parser(
        "tree",
        aliases=["soul-tree"],
        help="Inspect, validate, audit, mutate, diff, and sync the Soul Tree.",
    )
    tree_sub = tree_p.add_subparsers(dest="tree_cmd", required=True)

    p = tree_sub.add_parser("show", help="Display the Soul Tree hierarchy.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML (default: omni_soul_tree.yaml).")
    p.add_argument("--category", default=None, help="Filter to a single root category.")
    p.add_argument(
        "--governance",
        action="store_true",
        help="Include Dokim/Dharma governance metadata (progress_mode, modalities, prerequisites).",
    )
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_show)

    p = tree_sub.add_parser("validate", help="Validate a Soul Tree YAML file and its activity catalog.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--catalog", default=None,
                   help="Activity catalog to check (default: the one shipped beside the tree or in the pack).")
    p.add_argument("--no-catalog", action="store_true", help="Validate the tree alone.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_validate)

    p = tree_sub.add_parser("audit", help="Lint a Soul Tree for structural hygiene, rubrics, duplicates, and collisions.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--strict", action="store_true", help="Fail on warnings as well as errors.")
    p.add_argument("--max-depth", type=int, default=3, help="Default maximum allowed depth below root (default: 3).")
    p.add_argument(
        "--root-max-depth",
        action="append",
        default=None,
        metavar="ROOT=N",
        help="Repeatable per-root depth budget override in 1..5 (e.g. --root-max-depth mental=4).",
    )
    p.add_argument("--min-examples", type=int, default=5, help="Minimum examples required per node (default: 5).")
    p.add_argument(
        "--semantic",
        action="store_true",
        help="Run optional dense ONNX embedding collision and cross-branch duplicate detection.",
    )
    p.add_argument(
        "--semantic-mode",
        choices=("auto", "ann", "exact"),
        default="auto",
        help="Semantic pair search mode: auto (ANN for >=256 nodes), ann (LSH), or exact (default: auto).",
    )
    p.add_argument(
        "--embed-threshold",
        type=float,
        default=DEFAULT_SEMANTIC_SIBLING_THRESHOLD,
        help=f"Dense cosine threshold for sibling collisions (default: {DEFAULT_SEMANTIC_SIBLING_THRESHOLD}).",
    )
    p.add_argument(
        "--cross-embed-threshold",
        type=float,
        default=DEFAULT_SEMANTIC_CROSS_BRANCH_THRESHOLD,
        help=f"Dense cosine threshold for cross-branch duplicate candidates (default: {DEFAULT_SEMANTIC_CROSS_BRANCH_THRESHOLD}).",
    )
    p.add_argument("--nlp-dir", default=None, help="Directory containing encoder.onnx and tokenizer.json.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_audit)

    p = tree_sub.add_parser("affinity", help="Score person-affinity compatibility or run the curated benchmark (OMNI-91).")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument(
        "--benchmark",
        nargs="?",
        const="__default__",
        default=None,
        help="Run curated compatibility benchmark (optional JSON path).",
    )
    p.add_argument("--profile-a", default=None, help="Path to first PersonSoulProfile JSON.")
    p.add_argument("--profile-b", default=None, help="Path to second PersonSoulProfile JSON.")
    p.add_argument("--nlp-dir", default=None, help="Optional ONNX encoder dir for dense embedding blending.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_affinity)

    comp = tree_sub.add_parser(
        "compass",
        help="Read-only Atma Compass orientation: search, similar, explore, bridge, and eval.",
    )
    comp_sub = comp.add_subparsers(dest="compass_cmd", required=True)

    def _add_compass_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
        sp.add_argument("--nlp-dir", default=None, help="Optional ONNX encoder dir (encoder.onnx + tokenizer.json).")
        sp.add_argument("--cache-dir", default=None, help="Optional directory for cached .npz embeddings.")
        sp.add_argument("--json", action="store_true", help="Emit JSON output.")

    sp = comp_sub.add_parser("search", help="Search Soul Tree nodes by free-text query.")
    sp.add_argument("query", help="Search query text.")
    sp.add_argument("--limit", type=int, default=10, help="Maximum results to return.")
    sp.add_argument("--category", default=None, help="Optional root category filter.")
    _add_compass_common(sp)
    sp.set_defaults(func=_cmd_tree_compass)

    sp = comp_sub.add_parser("similar", help="Find nodes similar to a given node.")
    sp.add_argument("node_id", help="Canonical Soul Tree node id.")
    sp.add_argument("--limit", type=int, default=10, help="Maximum results to return.")
    sp.add_argument("--cross-branch", action="store_true", help="Exclude nodes in the same L1 branch.")
    _add_compass_common(sp)
    sp.set_defaults(func=_cmd_tree_compass)

    sp = comp_sub.add_parser("explore", help="Explore progression, subspace/siblings, cross-domain sparks, and goal bridges.")
    sp.add_argument("--node", action="append", default=[], help="Completed or active Soul Tree node id (repeatable).")
    sp.add_argument("--goal", action="append", default=[], help="Optional target goal node id (repeatable).")
    sp.add_argument("--limit", type=int, default=8, help="Maximum items per lane.")
    sp.add_argument("--include-completed", action="store_true", help="Include source nodes in results.")
    _add_compass_common(sp)
    sp.set_defaults(func=_cmd_tree_compass)

    sp = comp_sub.add_parser("bridge", help="Find stepping-stone nodes between source and target goal nodes.")
    sp.add_argument("--from", dest="source", action="append", default=[], help="Completed/source node id (repeatable).")
    sp.add_argument("--to", action="append", required=True, help="Target goal node id (repeatable).")
    sp.add_argument("--limit", type=int, default=8, help="Maximum bridge items to return.")
    _add_compass_common(sp)
    sp.set_defaults(func=_cmd_tree_compass)

    sp = comp_sub.add_parser("eval", help="Evaluate Atma Compass against a curated benchmark JSON.")
    sp.add_argument("--benchmark", default=None, help="Path to Compass benchmark JSON (default: compass_benchmark.json).")
    sp.add_argument("--top-k", type=int, default=10, help="Default top-k cutoff for cases without top_k.")
    _add_compass_common(sp)
    sp.set_defaults(func=_cmd_tree_compass)

    pk = tree_sub.add_parser(
        "package",
        aliases=["packages"],
        help="Check, install, list, show, use and remove Soul Tree packages (see atma/soul_tree/PACKAGES.md).",
    )
    pk_sub = pk.add_subparsers(dest="package_cmd", required=True)
    registry_help = "Registry folder (default: $ATMA_SOUL_TREE_REGISTRY or <checkout>/.omni-local/soul-trees)."
    for name, helptext in (("check", "Run the install checks on a package folder without installing it."),
                           ("install", "Check a package folder and copy it into the registry.")):
        p = pk_sub.add_parser(name, help=helptext)
        p.add_argument("path", help="Package folder holding soul-tree-pack.json (pack_version 2).")
        p.add_argument("--lenient", action="store_true", help="Let audit warnings through (errors still fail).")
        if name == "install":
            p.add_argument("--registry", default=None, help=registry_help)
        p.add_argument("--json", action="store_true", help="Emit JSON output.")
        p.set_defaults(func=_cmd_tree_package)
    p = pk_sub.add_parser("list", help="List the reference tree and installed packages.")
    p.add_argument("--registry", default=None, help=registry_help)
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_package)
    for name, helptext in (("show", "Show one package (default: its most recently installed version)."),
                           ("use", "Make a package this instance's tree. Only the reference tree, until "
                                   "task mapping (OMNI-214) and per-tree Odin (OMNI-216) land."),
                           ("remove", "Delete an installed release (not the reference or the active tree).")):
        p = pk_sub.add_parser(name, help=helptext)
        p.add_argument("tree_id", help="The package's tree_id.")
        p.add_argument("version", nargs=None if name == "remove" else "?", default=None,
                       help="The release version." + ("" if name == "remove" else " Optional."))
        p.add_argument("--registry", default=None, help=registry_help)
        p.add_argument("--json", action="store_true", help="Emit JSON output.")
        p.set_defaults(func=_cmd_tree_package)

    p = tree_sub.add_parser("snapshot", help="Record a dual-hash snapshot of the Soul Tree.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--tag", default=None, help="Snapshot tag name (default: v<version>-<hash8>).")
    p.add_argument("--snapshots-dir", default=None, help="Directory to store snapshot JSON files.")
    p.add_argument("--mark-trained", action="store_true", help="Record that classifier artifacts were trained on this snapshot.")
    p.add_argument("--manifest", default=None, help="Path to ModelArtifactManifest JSON (used with --mark-trained).")
    p.add_argument("--no-latest", action="store_true", help="Do not update latest.json pointer.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_snapshot)

    p = tree_sub.add_parser("drift", help="Compare Soul Tree against a baseline snapshot and classify retrain tier.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--against", default="latest", help="Snapshot tag, JSON path, or trained for Odin (default: latest).")
    p.add_argument("--policy", default=None, help="Path to drift_policy.yaml.")
    p.add_argument("--snapshots-dir", default=None, help="Directory containing snapshot JSON files.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_drift)

    p = tree_sub.add_parser(
        "expand-check",
        help="Verify benchmark split coverage, zero example leakage, and zero broken paths for new/renamed nodes.",
    )
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--against", default="latest", help="Baseline snapshot tag or JSON path (default: latest).")
    p.add_argument("--benchmark", default=None, help="Path to benchmark JSON (default: benchmark_real.json).")
    p.add_argument("--min-cases", type=int, default=2, help="Minimum benchmark cases per new/renamed node (default: 2).")
    p.add_argument("--snapshots-dir", default=None, help="Directory containing snapshot JSON files.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_expand_check)

    p = tree_sub.add_parser("add", help="Add a node to a Soul Tree YAML file.")
    p.add_argument("name", help="Display name for the new node.")
    p.add_argument("--category", required=True, help="Root category (physical|mental|financial|social).")
    p.add_argument("--parent", default=None, help="Parent node ID (omit for top-level under category).")
    p.add_argument("--description", required=True, help="Clear description of the domain/skill.")
    p.add_argument("--outcome", required=True, help="First-person outcome hypothesis for classification.")
    p.add_argument("--example", action="append", default=[], help="Example task title (repeatable).")
    p.add_argument("--include", action="append", default=[], help="Contrastive inclusion rubric item (repeatable).")
    p.add_argument("--exclude", action="append", default=[], help="Contrastive exclusion rubric item (repeatable).")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_add)

    p = tree_sub.add_parser("import", help="Add a batch of nodes and their benchmark cases, all or nothing.")
    p.add_argument("batch", help="YAML or JSON file with `nodes` and `cases`.")
    p.add_argument("--dry-run", action="store_true", help="Run every check and write nothing.")
    p.add_argument("--no-semantic", dest="semantic", action="store_false", help="Skip the embedding collision check.")
    p.add_argument("--nlp-dir", default=None, help="Directory with encoder.onnx and tokenizer.json.")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML.")
    p.add_argument("--benchmark", default=None, help="Path to benchmark JSON (default: benchmark_real.json).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_import)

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

    p = tree_sub.add_parser("points", help="Show live credit-segmented Soul Tree points (verified vs unverified).")
    p.add_argument("--credit", choices=["all", "trusted", "verified"], default="all",
                   help="Credit filter for effective points (default: all).")
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_points)

    p = tree_sub.add_parser(
        "dharma-audit",
        help="Read-only audit of active Dharma tasks against the current Soul Tree and Odin.",
    )
    p.add_argument("--limit", type=int, default=500, help="Maximum tasks to scan (default: 500, max: 5000).")
    p.add_argument("--since", default=None, help="Only scan tasks created within this window, e.g. 90d, 4w or 12h.")
    p.add_argument("--report", default=None, help="Detailed local report path (default: ~/.local/state/omni/dharma-audit/latest.json).")
    p.add_argument("--json", action="store_true", help="Emit aggregate JSON without task text.")
    p.set_defaults(func=_cmd_tree_dharma_audit)

    p = tree_sub.add_parser(
        "probe",
        aliases=["triage"],
        help="Run a sample task through Odin’s live backends, inspect Soul Tree rubrics, and diagnose root causes.",
    )
    p.add_argument("title", help="Sample task title to classify and diagnose.")
    p.add_argument("--description", default="", help="Optional task description or context.")
    p.add_argument("--hint", default=None, help="Optional root category hint (physical|mental|financial|social).")
    p.add_argument(
        "--expected",
        default=None,
        help="Optional expected Soul Tree node ID, display path, or 'abstain' for root-cause diagnosis.",
    )
    p.add_argument(
        "--backends",
        default=None,
        help=(
            "Comma-separated backends to probe "
            f"(default: {','.join(DEFAULT_PROBE_BACKENDS)})."
        ),
    )
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--nlp-dir", default=None, help="Optional directory containing encoder.onnx and tokenizer.json.")
    p.add_argument(
        "--create-card",
        action="store_true",
        help="Automatically file a deduplicated Soul Tree Kanban card when --expected diagnoses a defect.",
    )
    p.add_argument("--ready", action="store_true", help="Start created card in 'ready' status instead of 'backlog'.")
    p.add_argument(
        "--board-domain",
        default=SOUL_TREE_BOARD_DOMAIN,
        help=f"Target board domain for --create-card (default: {SOUL_TREE_BOARD_DOMAIN}).",
    )
    p.add_argument("--json", action="store_true", help="Emit JSON output.")
    p.set_defaults(func=_cmd_tree_probe)


    p = tree_sub.add_parser(
        "probe-suite",
        help="Run a curated benchmark through Odin backends and triage every failing case onto the Soul Tree board.",
    )
    p.add_argument("benchmark", help="Path to a benchmark JSON (list or {'cases': [...]}).")
    p.add_argument("--backends", default=None, help="Comma-separated backends (default: instant,flat_fusion,local,semantic).")
    p.add_argument("--file", default=None, help="Path to Soul Tree YAML or Soul Tree Pack directory.")
    p.add_argument("--nlp-dir", default=None, help="Optional directory containing encoder.onnx and tokenizer.json.")
    p.add_argument("--create-card", action="store_true", help="File a deduplicated Soul Tree board card for every failing case.")
    p.add_argument("--ready", action="store_true", help="Start created cards in 'ready' status.")
    p.add_argument("--board-domain", default=SOUL_TREE_BOARD_DOMAIN, help="Target board domain for --create-card.")
    p.add_argument("--split", default=None, help="Only run cases with this split (dev_cal|holdout).")
    p.add_argument(
        "--bucket",
        default=None,
        help="Filter by granularity bucket (broad_l1|mid_l2|granular_l3|ood_abstain|unlabeled) or case bucket tag.",
    )
    p.add_argument("--limit", type=int, default=None, help="Only run the first N cases.")
    p.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="Output format for probe-suite rollup (default: text; --json overrides to json).",
    )
    p.add_argument(
        "--min-closeness",
        type=float,
        default=None,
        help="Exit with code 1 if aggregate mean_closeness is below this threshold (0.0..1.0).",
    )
    p.add_argument("--json", action="store_true", help="Emit JSON output (overrides --format).")
    p.set_defaults(func=_cmd_tree_probe_suite)

    board_p = tree_sub.add_parser(
        "board",
        help="Manage Soul Tree Kanban board cards via core/bin/omni-board (--domain soul-tree).",
    )
    board_common = argparse.ArgumentParser(add_help=False)
    board_common.add_argument("--json", action="store_true", help="Emit JSON output.")
    board_sub = board_p.add_subparsers(dest="board_cmd", required=True)

    bl = board_sub.add_parser("list", parents=[board_common], help="List open Soul Tree board cards.")
    bl.add_argument("--status", nargs="+", choices=BOARD_STATUSES, default=None)
    bl.add_argument("--label", action="append", default=[], help="Filter by label (repeatable).")
    bl.add_argument("--mine", action="store_true", help="Show only cards claimed by OMNI_AGENT.")
    bl.add_argument("--all", action="store_true", help="Include done and dropped cards.")
    bl.add_argument("--scope", choices=("base", "instance"), default=None)
    bl.add_argument("--domain", default=SOUL_TREE_BOARD_DOMAIN)
    bl.set_defaults(func=_cmd_tree_board)

    bn = board_sub.add_parser("next", parents=[board_common], help="Show runnable ready Soul Tree cards.")
    bn.add_argument("--label", action="append", default=[], help="Filter by label (repeatable).")
    bn.add_argument("--scope", choices=("base", "instance"), default=None)
    bn.add_argument("--domain", default=SOUL_TREE_BOARD_DOMAIN)
    bn.set_defaults(func=_cmd_tree_board)

    bs = board_sub.add_parser("show", parents=[board_common], help="Show one Soul Tree board card.")
    bs.add_argument("card", help="Card ID (e.g. 52 or OMNI-52).")
    bs.set_defaults(func=_cmd_tree_board)

    ba = board_sub.add_parser("add", parents=[board_common], help="Create a Soul Tree Kanban board card.")
    ba.add_argument("title", help="Short imperative card title.")
    ba.add_argument("--body", default="", help="Markdown card body.")
    ba.add_argument("--body-file", type=Path, default=None, help="Read card body from a file.")
    ba.add_argument("--scope", choices=("base", "instance"), default="base")
    ba.add_argument("--priority", type=int, default=2, choices=range(1, 6))
    ba.add_argument("--ready", action="store_true", help="Start card in 'ready' instead of 'backlog'.")
    ba.add_argument("--kind", choices=VALID_BOARD_KINDS, default=None, help="Triage/work kind mapped to labels.")
    ba.add_argument("--label", action="append", default=[], help="Additional label (repeatable).")
    ba.add_argument("--meta-json", default=None, help="Optional JSON object stored in card metadata.")
    ba.add_argument("--domain", default=SOUL_TREE_BOARD_DOMAIN)
    ba.add_argument("--deduplicate", action="store_true", help="Return matching open card instead of duplicating.")
    ba.set_defaults(func=_cmd_tree_board)

    bc = board_sub.add_parser("claim", parents=[board_common], help="Claim a Soul Tree board card.")
    bc.add_argument("card")
    bc.add_argument("--branch", default=None)
    bc.add_argument("--force", action="store_true")
    bc.set_defaults(func=_cmd_tree_board)

    bcm = board_sub.add_parser("comment", parents=[board_common], help="Comment on a Soul Tree board card.")
    bcm.add_argument("card")
    bcm.add_argument("text")
    bcm.set_defaults(func=_cmd_tree_board)

    bm = board_sub.add_parser("move", parents=[board_common], help="Move a Soul Tree board card status.")
    bm.add_argument("card")
    bm.add_argument("status", choices=BOARD_STATUSES)
    bm.add_argument("--note", default="")
    bm.add_argument("--force", action="store_true")
    bm.set_defaults(func=_cmd_tree_board)

    br = board_sub.add_parser("release", parents=[board_common], help="Release a claimed Soul Tree board card.")
    br.add_argument("card")
    br.add_argument("--note", default="")
    br.add_argument("--force", action="store_true")
    br.set_defaults(func=_cmd_tree_board)

    # --- task / dharma ---
    task_p = sub.add_parser(
        "task",
        aliases=["dharma"],
        help="Create, inspect, update, complete, and archive Dharma tasks.",
    )
    task_sub = task_p.add_subparsers(dest="task_cmd", required=True)

    _add_task_add_args(task_sub.add_parser("add", help="Create a new Atma task via governed classification."))
    _add_task_list_args(task_sub.add_parser("list", help="List Atma tasks."))
    _add_task_show_args(task_sub.add_parser("show", help="Show details, tags, and completions for a task."))
    _add_task_edit_args(task_sub.add_parser("edit", help="Edit fields of an existing task."))
    _add_task_reclassify_args(task_sub.add_parser(
        "reclassify", help="Set, clear or re-suggest a task's Soul Tree node, archived tasks included."))
    _add_task_complete_args(task_sub.add_parser("complete", help="Record a task completion and award points."))
    _add_task_archive_args(task_sub.add_parser("archive", help="Archive (deactivate) a task without deleting history."))
    fb = task_sub.add_parser("feedback", help="List classification history: owner labels (the distillation's gold labels) and "
                                 "Atma's re-suggestions and cleared nodes, which are not labels.")
    fb.add_argument("--json", action="store_true", help="Emit JSON output.")
    fb.set_defaults(func=_cmd_task_feedback)

    # --- external-actions ---
    ext_p = sub.add_parser(
        "external-actions",
        help="Inspect, summarize, and review off-Atma actions logged by external agents.",
    )
    ext_sub = ext_p.add_subparsers(dest="external_actions_cmd", required=True)

    ext_list = ext_sub.add_parser("list", help="List logged external actions, newest first.")
    ext_list.add_argument("--service", default=None, help="Filter by external service (e.g. calendar, email).")
    ext_list.add_argument("--status", choices=_EXTERNAL_ACTION_STATUSES, default=None, help="Filter by review status.")
    ext_list.add_argument("--gap-category", default=None, help="Filter by capability gap category.")
    ext_list.add_argument("--since", default=None, help="Only include actions on or after this ISO-8601 timestamp.")
    ext_list.add_argument("--limit", type=int, default=50, help="Maximum rows to return (1-500, default: 50).")
    ext_list.add_argument("--json", action="store_true", help="Emit JSON output.")
    ext_list.set_defaults(func=_cmd_external_actions_list)

    ext_sum = ext_sub.add_parser("summary", help="Summarize logged external actions by service, action, gap, and status.")
    ext_sum.add_argument("--status", choices=_EXTERNAL_ACTION_STATUSES, default=None, help="Filter by review status.")
    ext_sum.add_argument("--since", default=None, help="Only include actions on or after this ISO-8601 timestamp.")
    ext_sum.add_argument("--json", action="store_true", help="Emit JSON output.")
    ext_sum.set_defaults(func=_cmd_external_actions_summary)

    ext_rev = ext_sub.add_parser("review", help="Update the review status and optional note of a logged external action.")
    ext_rev.add_argument("id", type=int, help="External action ID.")
    ext_rev.add_argument(
        "--status",
        required=True,
        choices=_EXTERNAL_ACTION_REVIEW_TARGETS,
        help="Review decision (reviewed, planned, embedded, or dismissed).",
    )
    ext_rev.add_argument("--note", default=None, help="Optional review note.")
    ext_rev.add_argument("--json", action="store_true", help="Emit JSON output.")
    ext_rev.set_defaults(func=_cmd_external_actions_review)

    # --- plugin ---
    plug_p = sub.add_parser(
        "plugin",
        help="Manage standalone Atma plugins and Omni OS CLI handoff (list, enable, config, health, sync, ingest, export, handoff).",
    )
    plug_sub = plug_p.add_subparsers(dest="plugin_cmd", required=True)

    pl_auth = plug_sub.add_parser("auth", help="Authorize an OAuth2 plugin (whoop, google_drive, spotify).")
    pl_auth.add_argument("plugin_id", help="OAuth2 provider ID.")
    pl_auth.add_argument("--client-id", default=None, help="OAuth2 client ID (else from env / plugins.env).")
    pl_auth.add_argument("--client-secret", default=None, help="OAuth2 client secret (else from env / plugins.env).")
    pl_auth.add_argument("--redirect-uri", default=None, help="Loopback redirect URI override.")
    pl_auth.add_argument("--scopes", default=None, help="Space- or comma-separated scopes override.")
    pl_auth.add_argument("--token-file", default=None, help="Private .env token file override.")
    pl_auth.add_argument("--timeout", type=int, default=300, help="Callback wait timeout in seconds.")
    pl_auth.add_argument("--no-browser", action="store_true", help="Print URL without opening browser.")
    pl_auth.add_argument("--manual", action="store_true", help="Paste callback URL or authorization code manually.")
    pl_auth.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_auth.set_defaults(func=_cmd_plugin_auth)

    pl_list = plug_sub.add_parser("list", help="List available plugins and their Atma status.")
    pl_list.add_argument("--atma-only", action="store_true", help="Only show Atma-compatible plugins.")
    pl_list.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_list.set_defaults(func=_cmd_plugin_list)

    for pname, phelp in (
        ("enable", "Enable a plugin in Atma and register Dokim compatibility."),
        ("config", "Configure a plugin's streams, poll schedule, or non-secret options."),
    ):
        pp = plug_sub.add_parser(pname, help=phelp)
        pp.add_argument("plugin_id", help="Plugin ID (e.g. whoop, apple_health).")
        pp.add_argument("--streams", default=None, help="Comma-separated stream names.")
        pp.add_argument("--schedule", default=None, help="Poll schedule expression (e.g. 'every 30m').")
        pp.add_argument("--option", action="append", help="Non-secret option KEY=VALUE (repeatable).")
        pp.add_argument("--json", action="store_true", help="Emit JSON output.")
        pp.set_defaults(func=_cmd_plugin_enable_or_config)

    pl_dis = plug_sub.add_parser("disable", help="Disable a plugin in Atma.")
    pl_dis.add_argument("plugin_id", help="Plugin ID.")
    pl_dis.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_dis.set_defaults(func=_cmd_plugin_disable)

    pl_health = plug_sub.add_parser("health", help="Run health check for one plugin or all registered plugins.")
    pl_health.add_argument("plugin_id", nargs="?", default=None, help="Plugin ID.")
    pl_health.add_argument("--all", dest="all_plugins", action="store_true", help="Check all registered plugins.")
    pl_health.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_health.set_defaults(func=_cmd_plugin_health)

    pl_hrep = plug_sub.add_parser("health-report", help="Persist a propagated plugin health status (used by Omni Core).")
    pl_hrep.add_argument("--provider", required=True, help="Provider plugin ID.")
    pl_hrep.add_argument("--status", required=True, help="Health status (ok, auth_expired, unreachable, ...).")
    pl_hrep.add_argument("--detail", default=None, help="Human-readable health detail.")
    pl_hrep.add_argument("--checked-at", default=None, help="ISO-8601 UTC check timestamp.")
    pl_hrep.add_argument("--managed-by", choices=["atma", "omni"], default="omni", help="Polling owner (default: omni).")
    pl_hrep.add_argument("--sync-status", choices=["ok", "failed"], default=None,
                         help="Result of the sender's own sync; marks the plugin as enabled and managed by the sender.")
    pl_hrep.add_argument("--streams", default=None, help="Comma-separated streams the sender polls.")
    pl_hrep.add_argument("--poll-schedule", default=None, help="The sender's schedule, e.g. 'every 30m'.")
    pl_hrep.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_hrep.set_defaults(func=_cmd_plugin_health_report)

    pl_sync = plug_sub.add_parser("sync", help="Sync one plugin or all enabled standalone plugins.")
    pl_sync.add_argument("plugin_id", nargs="?", default=None, help="Plugin ID.")
    pl_sync.add_argument("--all", dest="all_plugins", action="store_true", help="Sync all enabled plugins.")
    pl_sync.add_argument("--since", default=None, help="ISO-8601 UTC start timestamp.")
    pl_sync.add_argument("--force", action="store_true", help="Sync even if managed_by='omni'.")
    pl_sync.add_argument("--dry-run", action="store_true", help="Pull records without writing to Postgres.")
    pl_sync.add_argument("--no-dokim", action="store_true", help="Skip running Dokim verification checks after sync.")
    pl_sync.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_sync.set_defaults(func=_cmd_plugin_sync)

    pl_ingest = plug_sub.add_parser("ingest", help="Ingest canonical PluginRecord JSONL from stdin (used by Omni Core).")
    pl_ingest.add_argument("--provider", required=True, help="Provider plugin ID.")
    pl_ingest.add_argument("--managed-by", choices=["atma", "omni"], default="omni", help="Polling owner (default: omni).")
    pl_ingest.add_argument("--run-dokim", action="store_true", help="Run Dokim verification checks immediately after ingest.")
    pl_ingest.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_ingest.set_defaults(func=_cmd_plugin_ingest)

    pl_export = plug_sub.add_parser("export", help="Export standalone plugin configs and records for Omni migration.")
    pl_export.add_argument("--provider", default=None, help="Optional provider plugin ID filter.")
    pl_export.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_export.set_defaults(func=_cmd_plugin_export)

    pl_handoff = plug_sub.add_parser("handoff", help="Hand off polling ownership of a plugin (e.g. to Omni OS).")
    pl_handoff.add_argument("--provider", required=True, help="Provider plugin ID.")
    pl_handoff.add_argument("--managed-by", choices=["atma", "omni"], default="omni", help="New polling owner (default: omni).")
    pl_handoff.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_handoff.set_defaults(func=_cmd_plugin_handoff)

    pl_contract = plug_sub.add_parser("contract", help="Inspect plugin data contracts and registered extension hooks.")
    pl_contract.add_argument("plugin_id", nargs="?", default=None, help="Optional plugin ID.")
    pl_contract.add_argument("--json", action="store_true", help="Emit JSON output.")
    pl_contract.set_defaults(func=_cmd_plugin_contract)

    # --- dokim ---
    dok_p = sub.add_parser(
        "dokim",
        help="Inspect Dokim verification providers, subtree rules, corroboration checks, and run verification sweeps.",
    )
    dok_sub = dok_p.add_subparsers(dest="dokim_cmd", required=True)

    dk_prov = dok_sub.add_parser("providers", help="List available Dokim verification providers.")
    dk_prov.add_argument("--no-builtins", action="store_true", help="Exclude built-in non-plugin verifiers.")
    dk_prov.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_prov.set_defaults(func=_cmd_dokim_providers)

    dk_groups = dok_sub.add_parser("groups", help="Show the proof that ships with each cluster of Soul Tree nodes.")
    dk_groups.add_argument("--node", default=None, help="Only the group a node belongs to.")
    dk_groups.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_groups.set_defaults(func=_cmd_dokim_groups)

    dk_rules = dok_sub.add_parser("rules", help="Manage declarative Dokim subtree verification rules.")
    dk_rules_sub = dk_rules.add_subparsers(dest="dokim_rules_cmd", required=True)

    dk_rl = dk_rules_sub.add_parser("list", help="List Dokim subtree verification rules.")
    dk_rl.add_argument("--subtree", default=None, help="Filter by Soul Tree subtree slug (e.g. physical/movement).")
    dk_rl.add_argument("--enabled-only", action="store_true", help="Only show enabled rules.")
    dk_rl.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_rl.set_defaults(func=_cmd_dokim_rules_list)

    dk_rs = dk_rules_sub.add_parser("set", help="Create or update a Dokim subtree verification rule.")
    dk_rs.add_argument("subtree_slug", help="Soul Tree subtree slug (e.g. physical/movement).")
    dk_rs.add_argument("name", help="Rule name unique within the subtree.")
    dk_rs.add_argument("--rule", default=None, help="Declarative rule JSON.")
    dk_rs.add_argument("--preset", choices=["gym"], default=None, help="Use a built-in rule preset (e.g. gym).")
    dk_rs.add_argument("--priority", type=int, default=100, help="Tie-break priority (lower runs first, default: 100).")
    dk_rs.add_argument("--disabled", action="store_true", help="Create/update the rule as disabled.")
    dk_rs.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_rs.set_defaults(func=_cmd_dokim_rules_set)

    dk_rd = dk_rules_sub.add_parser("delete", help="Delete a Dokim subtree verification rule by ID.")
    dk_rd.add_argument("id", type=int, help="Subtree rule ID.")
    dk_rd.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_rd.set_defaults(func=_cmd_dokim_rules_delete)

    dk_chk = dok_sub.add_parser("checks", help="List Dokim corroboration checks.")
    dk_chk.add_argument("--status", choices=["pending", "verified", "failed", "expired", "skipped"], default=None)
    dk_chk.add_argument("--task-id", type=int, default=None, help="Filter by task ID.")
    dk_chk.add_argument("--provider", default=None, help="Filter by provider ID.")
    dk_chk.add_argument("--limit", type=int, default=50, help="Maximum rows (1-500, default: 50).")
    dk_chk.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_chk.set_defaults(func=_cmd_dokim_checks)

    dk_run = dok_sub.add_parser("run", help="Run Dokim corroboration checks and optional proactive sweep.")
    dk_run.add_argument("--provider", default=None, help="Restrict sweep to checks/rules matching this provider ID.")
    dk_run.add_argument("--task-id", type=int, default=None, help="Restrict sweep to one task ID.")
    dk_run.add_argument("--no-proactive", action="store_true", help="Skip proactive auto-complete sweep.")
    dk_run.add_argument("--dry-run", action="store_true", help="Evaluate without writing assessments or completions.")
    dk_run.add_argument("--force-due", action="store_true", help="Evaluate pending checks even before next_run_at backoff.")
    dk_run.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_run.set_defaults(func=_cmd_dokim_run)

    dk_st = dok_sub.add_parser("status", help="Show Dokim providers, rules, and check queue status.")
    dk_st.add_argument("--json", action="store_true", help="Emit JSON output.")
    dk_st.set_defaults(func=_cmd_dokim_status)

    # --- mastery ---
    mas_p = sub.add_parser("mastery", help="Inspect mastery, placement, and Japanese study evidence.")
    mas_sub = mas_p.add_subparsers(dest="mastery_cmd", required=True)

    ms_show = mas_sub.add_parser("show", help="Show mastery and accumulating progress for a subtree.")
    ms_show.add_argument("--subtree", default="mental/languages/japanese")
    ms_show.add_argument("--json", action="store_true")
    ms_show.set_defaults(func=_cmd_mastery_show)

    ms_place = mas_sub.add_parser("placement", help="Show or opt out of placement for a subtree.")
    ms_place.add_argument("--subtree", default="mental/languages/japanese")
    ms_place.add_argument("--opt-out", action="store_true")
    ms_place.add_argument("--json", action="store_true")
    ms_place.set_defaults(func=_cmd_mastery_placement)

    ms_in = mas_sub.add_parser("ingest", help="Ingest Japanese study or immersion evidence.")
    ms_in.add_argument("provider", help="spotify, raga, wanikani, anki, ankiconnect, or bunpro")
    ms_in.add_argument("--payload", required=True, help="JSON object of the evidence payload.")
    ms_in.add_argument("--json", action="store_true")
    ms_in.set_defaults(func=_cmd_mastery_ingest)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except _CancelledError:
        print("\nCancelled.")
        return 0
    except Exception as exc:
        if exc.__class__.__name__ in ("UndefinedColumn", "UndefinedTable"):
            first_line = str(exc).strip().splitlines()[0]
            msg = f"Atma database schema is behind ({first_line}). Run: atma migrate"
            if getattr(args, "json", False):
                _emit_json({"error": msg})
            else:
                print(f"error: {msg}", file=sys.stderr)
            return 1
        if isinstance(exc, (ValueError, LookupError, FileNotFoundError, RuntimeError)):
            if getattr(args, "json", False):
                _emit_json({"error": str(exc)})
            else:
                print(f"error: {exc}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    sys.exit(main())

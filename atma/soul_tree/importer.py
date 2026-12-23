"""Add a batch of nodes, with their benchmark cases, in one all-or-nothing step (OMNI-191).

A batch is a YAML or JSON file::

    nodes:
      - name: Mat Pilates
        category: physical
        parent: physical/movement/pilates
        description: ...
        outcome: ...
        includes: [...]
        excludes: [...]
        examples: [...]
    cases:
      - {id: ..., title: ..., node: physical/movement/pilates/mat-pilates, split: dev_cal}

A case names its node by id; the importer writes the category and path the benchmark uses. Nothing is
written unless the resulting tree and benchmark pass the same checks a hand edit has to pass, and only
problems the batch itself introduces can fail it.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Union

import yaml

from .audit import audit_tree
from .drift import build_snapshot, expand_check
from .schema import SoulTree, add_node, save_tree, validate_tree

NODE_FIELDS = frozenset({
    "id", "name", "category", "parent", "description", "outcome",
    "includes", "excludes", "examples", "tag_dependencies", "also_in", "governance",
})


def load_batch(path: Union[str, Path]) -> dict[str, Any]:
    text = Path(path).expanduser().read_text(encoding="utf-8")
    raw = json.loads(text) if str(path).endswith(".json") else yaml.safe_load(text)
    if not isinstance(raw, Mapping) or not isinstance(raw.get("nodes"), list) or not raw["nodes"]:
        raise ValueError("A batch needs a non-empty `nodes` list.")
    if not isinstance(raw.get("cases", []), list):
        raise ValueError("Batch `cases` must be a list.")
    return {"nodes": list(raw["nodes"]), "cases": list(raw.get("cases") or [])}


def _finding_key(finding: Mapping[str, Any]) -> tuple[Any, ...]:
    return finding.get("code"), finding.get("node_id"), finding.get("peer_id"), finding.get("message")


def _case_entry(case: Mapping[str, Any], tree: SoulTree) -> dict[str, Any]:
    node_ids = case.get("nodes") or [case.get("node")]
    by_id = tree.node_map()
    missing = [n for n in node_ids if n not in by_id]
    if missing or not node_ids:
        raise ValueError(f"case {case.get('id')!r} names unknown node(s) {missing}")
    entry: dict[str, Any] = {
        "id": str(case["id"]),
        "title": str(case["title"]).strip(),
        "description": str(case.get("description") or "").strip(),
        "expected_category": by_id[node_ids[0]].category,
        "expected_path": list(tree.path_names(node_ids[0])),
    }
    if len(node_ids) > 1:
        entry["expected_paths"] = [
            {"category": by_id[n].category, "path": list(tree.path_names(n))} for n in node_ids
        ]
    entry["expect_abstain"] = False
    entry["split"] = str(case.get("split") or "")
    return entry


def import_batch(
    tree: SoulTree,
    batch: Mapping[str, Any],
    benchmark: Mapping[str, Any],
    *,
    semantic: bool = True,
    encoder: Any = None,
    nlp_dir: Optional[Union[str, Path]] = None,
) -> tuple[SoulTree, dict[str, Any], dict[str, Any]]:
    """Return ``(new_tree, new_benchmark, report)``. The inputs are never changed.

    ``report["ok"]`` is False when any check fails; callers must not write the results then.
    """
    new_tree = copy.deepcopy(tree)
    problems: list[dict[str, Any]] = []
    added: list[str] = []

    def problem(code: str, message: str, node_id: Optional[str] = None) -> None:
        problems.append({"code": code, "node_id": node_id, "message": message})

    # Parents first, whatever order the file is in.
    for raw in sorted(batch["nodes"], key=lambda n: str(n.get("parent") or "").count("/") if n.get("parent") else -1):
        label = str(raw.get("id") or raw.get("name"))
        unknown = sorted(set(raw) - NODE_FIELDS)
        if unknown:
            problem("unknown_field", f"{label}: unknown field(s) {', '.join(unknown)}", label)
            continue
        fields = {k: v for k, v in raw.items() if k not in ("id", "also_in") and v is not None}
        try:
            node = add_node(new_tree, **{"name": "", "category": "", "description": "", "outcome": "", **fields})
        except (TypeError, ValueError) as exc:
            problem("invalid_node", f"{label}: {exc}", label)
            continue
        if raw.get("id") and raw["id"] != node.id:
            problem("id_mismatch", f"{raw['id']}: the name {node.name!r} gives the id {node.id!r}", node.id)
        if raw.get("also_in"):
            node.also_in = [str(x) for x in raw["also_in"]]
        added.append(node.id)

    for error in validate_tree(new_tree):
        problem("invalid_tree", error)

    new_bench = dict(benchmark)
    cases = list(benchmark.get("cases") or [])
    seen_ids = {str(c.get("id")) for c in cases}
    seen_titles = {" ".join(str(c.get("title")).casefold().split()) for c in cases}
    for raw in batch["cases"]:
        try:
            entry = _case_entry(raw, new_tree)
        except (KeyError, ValueError) as exc:
            problem("invalid_case", str(exc))
            continue
        title = " ".join(entry["title"].casefold().split())
        if entry["id"] in seen_ids or title in seen_titles:
            problem("duplicate_case", f"case {entry['id']!r} repeats an id or a title: {entry['title']!r}")
            continue
        seen_ids.add(entry["id"])
        seen_titles.add(title)
        cases.append(entry)
    new_bench["cases"] = cases

    if not problems:
        kwargs = {"semantic": semantic, "encoder": encoder, "nlp_dir": nlp_dir}
        after = audit_tree(new_tree, **kwargs)
        known: set[tuple[Any, ...]] = set()
        if after["errors"] or after["warnings"]:
            before = audit_tree(tree, **kwargs)
            known = {_finding_key(f) for level in ("errors", "warnings") for f in before[level]}
        for level in ("errors", "warnings"):
            for finding in after[level]:
                if _finding_key(finding) not in known:
                    problems.append({"code": finding["code"], "node_id": finding.get("node_id"),
                                     "peer_id": finding.get("peer_id"), "message": finding["message"]})
        check = expand_check(new_tree, baseline_snapshot=build_snapshot(tree), benchmark_cases=cases)
        for item in check["leaked_examples"]:
            problem("leaked_example", f"case {item['case_id']!r} copies an example of {item['matched_node_id']}")
        for item in check["broken_paths"]:
            problem("broken_path", f"case {item['case_id']!r} points at a path the tree does not have: {item['path']}")
        for item in check["missing_coverage"]:
            problem("too_few_cases", f"{item['node_id']} needs cases in both dev_cal and holdout", item["node_id"])

    return new_tree, new_bench, {
        "ok": not problems,
        "added": sorted(added),
        "cases_added": len(cases) - len(benchmark.get("cases") or []),
        "total_nodes": len(new_tree.nodes),
        "problems": problems,
    }


def write_batch(tree: SoulTree, tree_path: Union[str, Path], benchmark: Mapping[str, Any],
                benchmark_path: Union[str, Path]) -> None:
    """Write both files. If the second write fails, the tree is put back as it was."""
    tree_path, benchmark_path = Path(tree_path), Path(benchmark_path)
    original = tree_path.read_bytes()
    fd, tmp = tempfile.mkstemp(dir=benchmark_path.parent, suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(benchmark, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.chmod(tmp, benchmark_path.stat().st_mode & 0o777)
        save_tree(tree, tree_path)
        try:
            os.replace(tmp, benchmark_path)
        except OSError:
            tree_path.write_bytes(original)
            raise
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

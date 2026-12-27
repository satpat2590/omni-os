"""Dual-hash Soul Tree snapshots, 3-tier drift policy evaluation, and benchmark expand-check."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

import yaml

from .schema import (
    SoulNode,
    SoulTree,
    _IndentedSafeDumper,
    resolve_active_pack,
    validate_tree,
)

DEFAULT_SNAPSHOTS_DIR = Path(__file__).resolve().parent / "snapshots"
DEFAULT_DRIFT_POLICY_PATH = Path(__file__).resolve().parent / "drift_policy.yaml"
DEFAULT_BENCHMARK_REAL_PATH = (
    Path(__file__).resolve().parents[1] / "api" / "utils" / "classifiers" / "benchmark_real.json"
)
SNAPSHOT_SCHEMA_VERSION = 1


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sha256_json(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _normalize_example_title(text: str) -> str:
    return " ".join(str(text).casefold().split()).rstrip(".")


def compute_structure_hash(tree: SoulTree) -> str:
    """Compute SHA-256 fingerprint matching ``compute_tree_hash(SoulTreeView)`` byte-for-byte."""
    payload = {
        "name": tree.name,
        "version": tree.version,
        "roots": list(tree.roots),
        "nodes": [
            {
                "id": n.id,
                "name": n.name,
                "category": n.category,
                "parent": n.parent,
                "path": tree.path_names(n.id),
            }
            for n in sorted(tree.nodes, key=lambda item: item.id)
        ],
    }
    return _sha256_json(payload)


def render_canonical_yaml(tree: SoulTree) -> str:
    """Render deterministic canonical YAML identical to ``save_tree``."""
    return _render_yaml(tree.to_dict())


def _render_yaml(payload: dict[str, Any]) -> str:
    return yaml.dump(
        payload,
        Dumper=_IndentedSafeDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )


_content_hashes: dict[str, str] = {}


def compute_content_hash(tree: SoulTree) -> str:
    """Compute canonical YAML SHA-256 covering structure, descriptions, rubrics, and examples."""
    payload = tree.to_dict()
    # Rendering a large tree takes seconds, so the hash is remembered per exact content.
    key = hashlib.sha256(repr(payload).encode("utf-8")).hexdigest()
    known = _content_hashes.get(key)
    if known is None:
        known = hashlib.sha256(_render_yaml(payload).encode("utf-8")).hexdigest()
        if len(_content_hashes) >= 64:
            _content_hashes.clear()
        _content_hashes[key] = known
    return known


def _node_rubric_hash(node: SoulNode) -> str:
    # Keep "governance": None fixed so rubric_hash remains 100% backward-compatible with
    # historical snapshots while decoupling Dokim/Dharma governance metadata from Odin churn.
    return _sha256_json(
        {
            "description": node.description,
            "outcome": node.outcome,
            "includes": list(node.includes),
            "excludes": list(node.excludes),
            "examples": list(node.examples),
            "governance": None,
        }
    )


def _node_governance_hash(governance: Any) -> str:
    return _sha256_json({"governance": governance})


_NULL_GOVERNANCE_HASH = _node_governance_hash(None)


def _node_full_hash(node: SoulNode, path_names: list[str]) -> str:
    return _sha256_json(
        {
            "id": node.id,
            "name": node.name,
            "category": node.category,
            "parent": node.parent,
            "path": path_names,
            "description": node.description,
            "outcome": node.outcome,
            "includes": list(node.includes),
            "excludes": list(node.excludes),
            "examples": list(node.examples),
            "governance": node.governance,
            # Only when set, so snapshots taken before the field existed still match.
            **({"also_in": list(node.also_in)} if node.also_in else {}),
            **({"facets": node.facets} if node.facets else {}),
            **({"tag_dependencies": node.tag_dependencies} if node.tag_dependencies else {}),
        }
    )


def build_snapshot(
    tree: SoulTree,
    *,
    tag: Optional[str] = None,
    trained_manifest: Optional[Mapping[str, Any]] = None,
    created_at: Optional[str] = None,
) -> dict[str, Any]:
    """Build a serializable dual-hash snapshot of a SoulTree."""
    errors = validate_tree(tree)
    if errors:
        raise ValueError("Cannot snapshot invalid Soul Tree:\n- " + "\n- ".join(errors))

    structure_hash = compute_structure_hash(tree)
    content_hash = compute_content_hash(tree)
    resolved_tag = (tag or "").strip() or f"v{tree.version}-{structure_hash[:8]}"

    nodes_payload: dict[str, dict[str, Any]] = {}
    for node in tree.sorted_nodes():
        path_names = tree.path_names(node.id)
        nodes_payload[node.id] = {
            "id": node.id,
            "name": node.name,
            "category": node.category,
            "parent": node.parent,
            "path": path_names,
            "depth": len(path_names),
            "rubric_hash": _node_rubric_hash(node),
            "governance_hash": _node_governance_hash(node.governance),
            "content_hash": _node_full_hash(node, path_names),
        }

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "tag": resolved_tag,
        "created_at": created_at or _utc_now_iso(),
        "tree_name": tree.name,
        "tree_version": tree.version,
        "roots": list(tree.roots),
        "node_count": len(nodes_payload),
        "structure_hash": structure_hash,
        "content_hash": content_hash,
        "root_descriptions_hash": _sha256_json(tree.root_descriptions),
        "trained_manifest": dict(trained_manifest) if trained_manifest is not None else None,
        "nodes": nodes_payload,
    }


def _require_retrievable_artifact(manifest: Mapping[str, Any]) -> None:
    """Refuse to mark trained when the artifact is only on the originating machine."""
    import sys

    scripts = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import odin_artifacts  # noqa: E402

    odin_artifacts.assert_retrievable(manifest)


def _load_trained_manifest(
    manifest_path: Optional[Union[str, Path]],
    *,
    structure_hash: str,
) -> dict[str, Any]:
    if manifest_path is None:
        raise ValueError(
            "snapshot cannot be marked trained without a retrievable artifact manifest"
        )
    target = Path(manifest_path).expanduser()
    if not target.is_file():
        raise FileNotFoundError(f"Training manifest not found: {target}")
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Training manifest must be a JSON object: {target}")
    manifest_tree_hash = str(raw.get("tree_hash") or "")
    if manifest_tree_hash and manifest_tree_hash != structure_hash:
        raise ValueError(
            f"Manifest tree_hash ({manifest_tree_hash[:12]}) does not match current tree "
            f"structure_hash ({structure_hash[:12]})."
        )
    extra = raw.get("extra") if isinstance(raw.get("extra"), Mapping) else {}
    loaded = {
        "marked_trained": True,
        "manifest_file": target.name,
        "backend_type": raw.get("backend_type"),
        "model_id": raw.get("model_id"),
        "tree_hash": manifest_tree_hash or structure_hash,
        "hardware_target": raw.get("hardware_target"),
        "created_at": raw.get("created_at"),
        "metrics": dict(raw.get("metrics") or {}),
        "artifact_locator": raw.get("artifact_locator") or extra.get("artifact_locator"),
        "artifact_hashes": dict(raw.get("artifact_hashes") or extra.get("artifact_hashes") or {}),
    }
    _require_retrievable_artifact(loaded)
    return loaded


def resolve_snapshots_dir(
    snapshots_dir: Optional[Union[str, Path]] = None,
    *,
    tree_ref: Optional[Union[str, Path]] = None,
) -> Path:
    if snapshots_dir is not None:
        return Path(snapshots_dir).expanduser()
    pack = resolve_active_pack(tree_ref)
    if pack is not None and pack.snapshots_dir is not None:
        return pack.snapshots_dir
    return DEFAULT_SNAPSHOTS_DIR


def resolve_drift_policy_path(
    policy_path: Optional[Union[str, Path]] = None,
    *,
    tree_ref: Optional[Union[str, Path]] = None,
) -> Path:
    if policy_path is not None:
        return Path(policy_path).expanduser()
    pack = resolve_active_pack(tree_ref)
    if pack is not None and pack.drift_policy_path is not None:
        return pack.drift_policy_path
    return DEFAULT_DRIFT_POLICY_PATH


def save_snapshot(
    tree: SoulTree,
    *,
    tag: Optional[str] = None,
    snapshots_dir: Optional[Union[str, Path]] = None,
    mark_trained: bool = False,
    manifest_path: Optional[Union[str, Path]] = None,
    update_latest: bool = True,
) -> tuple[dict[str, Any], Path, Optional[Path]]:
    """Create and persist a snapshot JSON file (plus optional ``latest.json`` pointer).

    ``latest.json`` names the current snapshot file. It is not a second copy of the snapshot.
    """
    structure_hash = compute_structure_hash(tree)
    trained_info = (
        _load_trained_manifest(manifest_path, structure_hash=structure_hash)
        if mark_trained
        else None
    )
    snap = build_snapshot(tree, tag=tag, trained_manifest=trained_info)
    target_dir = resolve_snapshots_dir(snapshots_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_tag = snap["tag"].replace("/", "_")
    snap_path = target_dir / f"{safe_tag}.json"
    rendered = json.dumps(snap, indent=2, ensure_ascii=False) + "\n"
    snap_path.write_text(rendered, encoding="utf-8")

    latest_path: Optional[Path] = None
    if update_latest and snap_path.name != "latest.json":
        latest_path = target_dir / "latest.json"
        pointer = {"snapshot": snap_path.name}
        latest_path.write_text(json.dumps(pointer, indent=2) + "\n", encoding="utf-8")
    return snap, snap_path, latest_path


def load_snapshot(
    ref: Union[str, Path],
    *,
    snapshots_dir: Optional[Union[str, Path]] = None,
    tree_ref: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Load a snapshot by direct path or by tag name (e.g. ``v2-baseline`` or ``latest``)."""
    raw_ref = str(ref).strip()
    if not raw_ref:
        raise ValueError("Snapshot reference must be non-empty.")

    candidates: list[Path] = []
    direct = Path(raw_ref).expanduser()
    if direct.is_file():
        candidates.append(direct)
    else:
        snap_dir = resolve_snapshots_dir(snapshots_dir, tree_ref=tree_ref)
        name = raw_ref if raw_ref.endswith(".json") else f"{raw_ref}.json"
        candidates.append(snap_dir / name)
        if snap_dir != DEFAULT_SNAPSHOTS_DIR:
            candidates.append(DEFAULT_SNAPSHOTS_DIR / name)

    chosen: Optional[Path] = None
    for cand in candidates:
        if cand.is_file():
            chosen = cand
            break
    if chosen is None:
        searched = ", ".join(str(c) for c in candidates)
        raise FileNotFoundError(f"Snapshot {raw_ref!r} not found (checked: {searched}).")

    data = json.loads(chosen.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "nodes" not in data and "snapshot" in data:
        target = data.get("snapshot")
        if not isinstance(target, str) or not target or Path(target).name != target:
            raise ValueError(f"Invalid Soul Tree snapshot pointer: {chosen}")
        pointed = chosen.parent / target
        if not pointed.is_file():
            raise FileNotFoundError(
                f"Snapshot pointer {chosen} names missing file {target!r}."
            )
        data = json.loads(pointed.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "nodes" not in data and "snapshot" in data:
            raise ValueError(f"Snapshot pointer {chosen} does not name a snapshot.")
    if not isinstance(data, dict) or "nodes" not in data or "structure_hash" not in data:
        raise ValueError(f"Invalid Soul Tree snapshot JSON: {chosen}")
    return data


def diff_snapshots(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    """Diff two dual-hash Soul Tree snapshots and compute structural/content churn metrics."""
    old_nodes: Mapping[str, Mapping[str, Any]] = baseline.get("nodes") or {}
    new_nodes: Mapping[str, Mapping[str, Any]] = current.get("nodes") or {}

    old_ids = set(old_nodes)
    new_ids = set(new_nodes)
    shared_ids = sorted(old_ids & new_ids)
    only_old_ids = sorted(old_ids - new_ids)
    only_new_ids = sorted(new_ids - old_ids)

    moved_or_renamed: list[dict[str, Any]] = []
    rubric_edited: list[str] = []
    governance_edited: list[str] = []

    for nid in shared_ids:
        old_n = old_nodes[nid]
        new_n = new_nodes[nid]
        if old_n.get("parent") != new_n.get("parent"):
            moved_or_renamed.append(
                {
                    "old_id": nid,
                    "new_id": nid,
                    "kind": "moved",
                    "old_parent": old_n.get("parent"),
                    "new_parent": new_n.get("parent"),
                }
            )
        if old_n.get("rubric_hash") != new_n.get("rubric_hash"):
            rubric_edited.append(nid)
        old_gov_hash = old_n.get("governance_hash", _NULL_GOVERNANCE_HASH)
        new_gov_hash = new_n.get("governance_hash", _NULL_GOVERNANCE_HASH)
        if old_gov_hash != new_gov_hash:
            governance_edited.append(nid)

    matched_old: set[str] = set()
    matched_new: set[str] = set()

    # Pass 1: match moved nodes (same category + case-insensitive name, unique on both sides)
    old_by_name: dict[tuple[str, str], list[str]] = {}
    new_by_name: dict[tuple[str, str], list[str]] = {}
    for nid in only_old_ids:
        n = old_nodes[nid]
        old_by_name.setdefault((str(n["category"]), str(n["name"]).strip().casefold()), []).append(nid)
    for nid in only_new_ids:
        n = new_nodes[nid]
        new_by_name.setdefault((str(n["category"]), str(n["name"]).strip().casefold()), []).append(nid)

    for key in sorted(set(old_by_name) & set(new_by_name)):
        if len(old_by_name[key]) == 1 and len(new_by_name[key]) == 1:
            oid = old_by_name[key][0]
            nid = new_by_name[key][0]
            matched_old.add(oid)
            matched_new.add(nid)
            moved_or_renamed.append(
                {
                    "old_id": oid,
                    "new_id": nid,
                    "kind": "moved",
                    "old_parent": old_nodes[oid].get("parent"),
                    "new_parent": new_nodes[nid].get("parent"),
                }
            )
            if old_nodes[oid].get("rubric_hash") != new_nodes[nid].get("rubric_hash"):
                rubric_edited.append(nid)

    # Pass 2: match renamed nodes (same category + rubric_hash, unique among remaining)
    old_by_rubric: dict[tuple[str, str], list[str]] = {}
    new_by_rubric: dict[tuple[str, str], list[str]] = {}
    for oid in only_old_ids:
        if oid in matched_old:
            continue
        n = old_nodes[oid]
        old_by_rubric.setdefault((str(n["category"]), str(n.get("rubric_hash") or "")), []).append(oid)
    for nid in only_new_ids:
        if nid in matched_new:
            continue
        n = new_nodes[nid]
        new_by_rubric.setdefault((str(n["category"]), str(n.get("rubric_hash") or "")), []).append(nid)

    for key in sorted(set(old_by_rubric) & set(new_by_rubric)):
        if not key[1]:
            continue
        if len(old_by_rubric[key]) == 1 and len(new_by_rubric[key]) == 1:
            oid = old_by_rubric[key][0]
            nid = new_by_rubric[key][0]
            matched_old.add(oid)
            matched_new.add(nid)
            same_parent = old_nodes[oid].get("parent") == new_nodes[nid].get("parent")
            moved_or_renamed.append(
                {
                    "old_id": oid,
                    "new_id": nid,
                    "kind": "renamed" if same_parent else "moved_and_renamed",
                    "old_parent": old_nodes[oid].get("parent"),
                    "new_parent": new_nodes[nid].get("parent"),
                }
            )

    removed = sorted(oid for oid in only_old_ids if oid not in matched_old)
    added = sorted(nid for nid in only_new_ids if nid not in matched_new)
    moved_or_renamed.sort(key=lambda item: (item["old_id"], item["new_id"]))
    rubric_edited = sorted(set(rubric_edited))
    governance_edited = sorted(set(governance_edited))

    new_l1_subtrees = sorted(
        nid for nid in added if new_nodes[nid].get("parent") is None
    )

    baseline_count = len(old_nodes)
    current_count = len(new_nodes)
    denom = max(baseline_count, 1)
    structural_churn_count = len(added) + len(removed) + len(moved_or_renamed)
    root_desc_changed = (
        baseline.get("root_descriptions_hash") != current.get("root_descriptions_hash")
    )
    content_churn_count = structural_churn_count + len(rubric_edited)

    structural_churn_pct = round(100.0 * structural_churn_count / denom, 2)
    content_churn_pct = round(100.0 * content_churn_count / denom, 2)

    return {
        "baseline_tag": baseline.get("tag"),
        "current_tag": current.get("tag"),
        "baseline_structure_hash": baseline.get("structure_hash"),
        "current_structure_hash": current.get("structure_hash"),
        "baseline_content_hash": baseline.get("content_hash"),
        "current_content_hash": current.get("content_hash"),
        "structure_changed": baseline.get("structure_hash") != current.get("structure_hash"),
        "content_changed": baseline.get("content_hash") != current.get("content_hash"),
        "root_descriptions_changed": root_desc_changed,
        "baseline_node_count": baseline_count,
        "current_node_count": current_count,
        "added": added,
        "removed": removed,
        "moved_or_renamed": moved_or_renamed,
        "rubric_edited": rubric_edited,
        "governance_edited": governance_edited,
        "new_l1_subtrees": new_l1_subtrees,
        "structural_churn_count": structural_churn_count,
        "content_churn_count": content_churn_count,
        "structural_churn_pct": structural_churn_pct,
        "content_churn_pct": content_churn_pct,
    }


def load_drift_policy(
    policy_path: Optional[Union[str, Path]] = None,
    *,
    tree_ref: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Load the declarative 3-tier drift policy YAML."""
    target = resolve_drift_policy_path(policy_path, tree_ref=tree_ref)
    if not target.is_file():
        raise FileNotFoundError(f"Drift policy file not found: {target}")
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping) or not isinstance(data.get("tiers"), Mapping):
        raise ValueError(f"Invalid drift policy YAML (expected top-level 'tiers' mapping): {target}")
    return dict(data)


def _format_commands(commands: Sequence[str], *, baseline_ref: str) -> list[str]:
    return [str(cmd).replace("{baseline}", baseline_ref) for cmd in commands]


def evaluate_drift(
    diff: Mapping[str, Any],
    *,
    policy: Optional[Mapping[str, Any]] = None,
    baseline_ref: Optional[str] = None,
) -> dict[str, Any]:
    """Classify a snapshot diff into Tier 0 (re-embed), Tier 1 (prototype refresh), or Tier 2 (full retrain)."""
    pol = dict(policy) if policy is not None else load_drift_policy()
    tiers = pol.get("tiers") or {}
    ref_label = baseline_ref or str(diff.get("baseline_tag") or "v2-baseline")

    t0 = tiers.get("tier_0_reembed") or {}
    t1 = tiers.get("tier_1_prototype_refresh") or {}
    t2 = tiers.get("tier_2_full_retrain") or {}
    t1_th = t1.get("thresholds") or {}
    t2_th = t2.get("thresholds") or {}

    n_added = len(diff.get("added") or [])
    n_removed = len(diff.get("removed") or [])
    n_moved = len(diff.get("moved_or_renamed") or [])
    n_rubric = len(diff.get("rubric_edited") or [])
    n_new_l1 = len(diff.get("new_l1_subtrees") or [])
    struct_count = int(diff.get("structural_churn_count") or 0)
    struct_pct = float(diff.get("structural_churn_pct") or 0.0)
    content_pct = float(diff.get("content_churn_pct") or 0.0)

    # Check Tier 2 triggers first
    t2_reasons: list[str] = []
    if n_removed >= int(t2_th.get("min_removed_nodes", 1)):
        t2_reasons.append(f"{n_removed} node(s) removed (threshold >= {t2_th.get('min_removed_nodes', 1)})")
    if n_new_l1 >= int(t2_th.get("min_new_l1_subtrees", 1)):
        t2_reasons.append(
            f"{n_new_l1} new L1 top-level subtree(s) added: {', '.join(diff.get('new_l1_subtrees') or [])}"
        )
    if n_moved >= int(t2_th.get("min_moved_or_renamed", 5)):
        t2_reasons.append(
            f"{n_moved} node(s) moved/renamed (threshold >= {t2_th.get('min_moved_or_renamed', 5)})"
        )
    if struct_count >= int(t2_th.get("min_structural_churn_count", 10)):
        t2_reasons.append(
            f"{struct_count} structural change(s) (threshold >= {t2_th.get('min_structural_churn_count', 10)})"
        )
    if struct_pct >= float(t2_th.get("min_structural_churn_pct", 10.0)):
        t2_reasons.append(
            f"structural_churn_pct={struct_pct:.2f}% >= {float(t2_th.get('min_structural_churn_pct', 10.0)):.1f}%"
        )
    if content_pct >= float(t2_th.get("min_content_churn_pct", 20.0)):
        t2_reasons.append(
            f"content_churn_pct={content_pct:.2f}% >= {float(t2_th.get('min_content_churn_pct', 20.0)):.1f}%"
        )

    if t2_reasons:
        return {
            "tier": 2,
            "tier_id": "tier_2_full_retrain",
            "tier_label": str(t2.get("label") or "Tier 2: Full Periodic Retrain & Holdout Promotion Gate"),
            "action": str(t2.get("action") or "full_retrain"),
            "reasons": t2_reasons,
            "recommended_commands": _format_commands(
                t2.get("recommended_commands") or [], baseline_ref=ref_label
            ),
            "policy_version": int(pol.get("version", 1)),
            "diff": dict(diff),
        }

    # Check Tier 1 triggers
    t1_reasons: list[str] = []
    if n_added >= int(t1_th.get("min_added_nodes", 1)):
        t1_reasons.append(f"{n_added} node(s) added (threshold >= {t1_th.get('min_added_nodes', 1)})")
    if n_moved >= int(t1_th.get("min_moved_or_renamed", 1)):
        t1_reasons.append(
            f"{n_moved} node(s) moved/renamed (threshold >= {t1_th.get('min_moved_or_renamed', 1)})"
        )
    if n_rubric >= int(t1_th.get("min_rubric_edited", 5)):
        t1_reasons.append(
            f"{n_rubric} node rubric(s) edited (threshold >= {t1_th.get('min_rubric_edited', 5)})"
        )
    if struct_pct >= float(t1_th.get("min_structural_churn_pct", 1.0)):
        t1_reasons.append(
            f"structural_churn_pct={struct_pct:.2f}% >= {float(t1_th.get('min_structural_churn_pct', 1.0)):.1f}%"
        )
    if content_pct >= float(t1_th.get("min_content_churn_pct", 5.0)):
        t1_reasons.append(
            f"content_churn_pct={content_pct:.2f}% >= {float(t1_th.get('min_content_churn_pct', 5.0)):.1f}%"
        )

    if t1_reasons:
        return {
            "tier": 1,
            "tier_id": "tier_1_prototype_refresh",
            "tier_label": str(t1.get("label") or "Tier 1: Fast Prototype & Platt Calibration Refresh"),
            "action": str(t1.get("action") or "prototype_refresh"),
            "reasons": t1_reasons,
            "recommended_commands": _format_commands(
                t1.get("recommended_commands") or [], baseline_ref=ref_label
            ),
            "policy_version": int(pol.get("version", 1)),
            "diff": dict(diff),
        }

    # Tier 0: zero-retrain instant re-embed (or no change)
    if not diff.get("content_changed") and not diff.get("structure_changed"):
        t0_reasons = ["No structural or content drift against baseline snapshot."]
        action = "none"
        cmds: list[str] = []
    else:
        t0_reasons = [
            f"Minor content/rubric edit ({n_rubric} node(s), content_churn_pct={content_pct:.2f}%); "
            "safe for zero-retrain instant re-embedding."
        ]
        action = str(t0.get("action") or "reembed_only")
        cmds = _format_commands(t0.get("recommended_commands") or [], baseline_ref=ref_label)

    return {
        "tier": 0,
        "tier_id": "tier_0_reembed",
        "tier_label": str(t0.get("label") or "Tier 0: Zero-Retrain Instant Re-Embed"),
        "action": action,
        "reasons": t0_reasons,
        "recommended_commands": cmds,
        "policy_version": int(pol.get("version", 1)),
        "diff": dict(diff),
    }


def render_drift_report(report: Mapping[str, Any]) -> str:
    """Format a drift report for terminal display."""
    d = report["diff"]
    lines = [
        f"Soul Tree Drift: Tier {report['tier']} ({report['tier_label']})",
        f"  Baseline: {d.get('baseline_tag')} -> Current: {d.get('current_tag')} "
        f"({d.get('baseline_node_count')} -> {d.get('current_node_count')} nodes)",
        f"  Hashes:   structure_changed={d['structure_changed']}, content_changed={d['content_changed']}",
        f"  Changes:  +{len(d['added'])} added, -{len(d['removed'])} removed, "
        f"~{len(d['moved_or_renamed'])} moved/renamed, *{len(d['rubric_edited'])} rubric_edited, "
        f"{len(d['new_l1_subtrees'])} new_l1",
        f"  Churn:    structural={d['structural_churn_pct']:.2f}% ({d['structural_churn_count']}), "
        f"content={d['content_churn_pct']:.2f}% ({d['content_churn_count']})",
        f"  Action:   {report['action']}",
    ]
    if report.get("reasons"):
        lines.append("  Reasons:")
        for reason in report["reasons"]:
            lines.append(f"    - {reason}")
    if report.get("recommended_commands"):
        lines.append("  Recommended commands:")
        for cmd in report["recommended_commands"]:
            lines.append(f"    $ {cmd}")
    return "\n".join(lines)


def _load_benchmark_cases(benchmark_path: Union[str, Path]) -> list[dict[str, Any]]:
    target = Path(benchmark_path).expanduser()
    if not target.is_file():
        raise FileNotFoundError(f"Benchmark file not found: {target}")
    raw = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("cases"), list):
        return [dict(c) for c in raw["cases"]]
    if isinstance(raw, list):
        return [dict(c) for c in raw]
    raise ValueError(f"Benchmark JSON must be a list or object with 'cases': {target}")


def expand_check(
    tree: SoulTree,
    *,
    baseline_snapshot: Mapping[str, Any],
    benchmark_path: Optional[Union[str, Path]] = None,
    benchmark_cases: Optional[Sequence[Mapping[str, Any]]] = None,
    min_cases_per_node: int = 2,
    required_splits: Sequence[str] = ("dev_cal", "holdout"),
) -> dict[str, Any]:
    """Verify benchmark expansion quality for new/renamed Soul Tree nodes.

    Checks:
      1. Zero broken paths across all non-abstain benchmark cases (primary, accepted, and multi-tag).
      2. Zero copied example-title leakage from Soul Tree node examples (exempting ``real-*`` tasks).
      3. Every newly added or moved/renamed node has >= ``min_cases_per_node`` benchmark cases
         covering every split in ``required_splits`` (default: ``dev_cal`` and ``holdout``).
    """
    current_snap = build_snapshot(tree)
    diff = diff_snapshots(baseline_snapshot, current_snap)
    target_nodes = sorted(
        set(diff["added"]) | {item["new_id"] for item in diff["moved_or_renamed"]}
    )

    bench_path = Path(benchmark_path).expanduser() if benchmark_path is not None else DEFAULT_BENCHMARK_REAL_PATH
    cases = [dict(c) for c in benchmark_cases] if benchmark_cases is not None else _load_benchmark_cases(bench_path)

    # Map canonical (category, path_tuple) -> node_id
    path_to_id: dict[tuple[str, tuple[str, ...]], str] = {}
    example_titles: dict[str, str] = {}
    for node in tree.sorted_nodes():
        path_to_id[(node.category, tuple(tree.path_names(node.id)))] = node.id
        for ex in node.examples:
            norm = _normalize_example_title(ex)
            if norm:
                example_titles.setdefault(norm, node.id)

    broken_paths: list[dict[str, Any]] = []
    leaked_examples: list[dict[str, Any]] = []
    coverage_by_node: dict[str, dict[str, list[str]]] = {}

    for idx, case in enumerate(cases, 1):
        case_id = str(case.get("id") or f"case-{idx:03d}")
        title = str(case.get("title") or "")
        split = str(case.get("split") or "").strip()
        expect_abstain = bool(case.get("expect_abstain", False))

        # Leakage check: non-real-* titles must not copy Soul Tree node examples verbatim
        if not case_id.startswith("real-"):
            norm_title = _normalize_example_title(title)
            if norm_title and norm_title in example_titles:
                leaked_examples.append(
                    {
                        "case_id": case_id,
                        "title": title,
                        "matched_node_id": example_titles[norm_title],
                        "split": split or None,
                    }
                )

        if expect_abstain:
            continue

        resolved_for_case: set[str] = set()
        exp_cat = str(case.get("expected_category") or "")
        exp_path = [str(seg) for seg in (case.get("expected_path") or [])]
        if exp_path:
            nid = path_to_id.get((exp_cat, tuple(exp_path)))
            if nid is None:
                broken_paths.append(
                    {
                        "case_id": case_id,
                        "field": "expected_path",
                        "category": exp_cat,
                        "path": exp_path,
                    }
                )
            else:
                resolved_for_case.add(nid)

        for alt_path in case.get("accepted_paths") or []:
            alt_list = [str(seg) for seg in alt_path]
            if not alt_list:
                continue
            nid = path_to_id.get((exp_cat, tuple(alt_list)))
            if nid is None:
                broken_paths.append(
                    {
                        "case_id": case_id,
                        "field": "accepted_paths",
                        "category": exp_cat,
                        "path": alt_list,
                    }
                )

        for item in case.get("expected_paths") or []:
            if not isinstance(item, Mapping):
                continue
            p_cat = str(item.get("category") or exp_cat)
            p_segs = [str(seg) for seg in (item.get("path") or [])]
            if not p_segs:
                continue
            nid = path_to_id.get((p_cat, tuple(p_segs)))
            if nid is None:
                broken_paths.append(
                    {
                        "case_id": case_id,
                        "field": "expected_paths",
                        "category": p_cat,
                        "path": p_segs,
                    }
                )
            else:
                resolved_for_case.add(nid)

        for nid in resolved_for_case:
            bucket = coverage_by_node.setdefault(nid, {})
            bucket.setdefault(split or "_unsplit", []).append(case_id)

    missing_coverage: list[dict[str, Any]] = []
    req_splits = [str(s) for s in required_splits]
    for nid in target_nodes:
        by_split = coverage_by_node.get(nid, {})
        total = sum(len(ids) for ids in by_split.values())
        missing_splits = [sp for sp in req_splits if len(by_split.get(sp, [])) < 1]
        if total < min_cases_per_node or missing_splits:
            missing_coverage.append(
                {
                    "node_id": nid,
                    "total_cases": total,
                    "min_required": min_cases_per_node,
                    "missing_splits": missing_splits,
                    "splits_found": {k: len(v) for k, v in sorted(by_split.items())},
                }
            )

    passed = not broken_paths and not leaked_examples and not missing_coverage
    return {
        "passed": passed,
        "baseline_tag": baseline_snapshot.get("tag"),
        "benchmark_file": str(bench_path),
        "total_benchmark_cases": len(cases),
        "target_nodes": target_nodes,
        "broken_paths": broken_paths,
        "leaked_examples": leaked_examples,
        "missing_coverage": missing_coverage,
        "summary": {
            "target_node_count": len(target_nodes),
            "broken_path_count": len(broken_paths),
            "leaked_example_count": len(leaked_examples),
            "missing_coverage_count": len(missing_coverage),
        },
    }


def render_expand_check_report(report: Mapping[str, Any]) -> str:
    """Format an expand-check report for terminal display."""
    status = "PASS" if report["passed"] else "FAIL"
    s = report["summary"]
    lines = [
        f"Soul Tree Expand Check [{status}]: baseline={report.get('baseline_tag')} "
        f"benchmark={Path(str(report.get('benchmark_file'))).name} "
        f"({report.get('total_benchmark_cases')} cases)",
        f"  Target new/renamed nodes: {s['target_node_count']} | "
        f"broken_paths={s['broken_path_count']}, "
        f"leaked_examples={s['leaked_example_count']}, "
        f"missing_coverage={s['missing_coverage_count']}",
    ]
    for item in report.get("broken_paths") or []:
        lines.append(
            f"  [BROKEN_PATH] {item['case_id']} ({item['field']}): "
            f"{item['category']}/{'/'.join(item['path'])}"
        )
    for item in report.get("leaked_examples") or []:
        lines.append(
            f"  [LEAKED_EXAMPLE] {item['case_id']} copies example from {item['matched_node_id']}: "
            f"{item['title']!r}"
        )
    for item in report.get("missing_coverage") or []:
        lines.append(
            f"  [MISSING_COVERAGE] {item['node_id']}: {item['total_cases']}/{item['min_required']} cases, "
            f"missing splits={item['missing_splits']} (found={item['splits_found']})"
        )
    return "\n".join(lines)

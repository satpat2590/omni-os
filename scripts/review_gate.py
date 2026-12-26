#!/usr/bin/env python3
"""Risk-tiered automated review and merge gate for Omni Dev.

    python3 scripts/review_gate.py origin/main...HEAD
    python3 scripts/review_gate.py origin/main...HEAD --json
    python3 scripts/review_gate.py origin/main...HEAD --check --json
    python3 scripts/review_gate.py origin/main...HEAD --card-tier human

Classifies a git diff as:
- ``auto``: localized change eligible for automated merge once CI/tests/hygiene/trailers pass.
- ``human``: touches high-risk paths, exceeds size thresholds, triggers Soul Tree Drift Tier 2,
  or has an explicit human tier override.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Iterable

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import domain_ops  # noqa: E402

DEFAULT_MAX_FILES = 10
DEFAULT_MAX_LINES = 400
SOUL_TREE_MAX_LINES = 1200

SOUL_TREE_YAML_PATH = "atma/soul_tree/omni_soul_tree.yaml"
SOUL_TREE_SHARDS_PREFIX = "atma/soul_tree/tree/"

# Soul Tree YAML + benchmark/snapshot expansion globs eligible for SOUL_TREE_MAX_LINES
# when the diff is purely within the `soul-tree` domain and Drift Tier is 0 or 1.
SOUL_TREE_EXPANSION_GLOBS: tuple[str, ...] = (
    "atma/soul_tree/*.yaml",
    "atma/soul_tree/tree/**/*.yaml",
    "atma/soul_tree/soul-tree-pack.json",
    "atma/soul_tree/PACKAGES.md",
    "atma/soul_tree/snapshots/*.json",
    "atma/api/utils/classifiers/benchmark*.json",
)


def is_soul_tree_path(path: str) -> bool:
    """Return True for the Soul Tree index YAML or any per-L1 shard YAML file."""
    norm = _normalize_path(path)
    return norm == SOUL_TREE_YAML_PATH or (norm.startswith(SOUL_TREE_SHARDS_PREFIX) and norm.endswith(".yaml"))

# High-risk paths grouped by category. Each entry is (pattern, category_label).
HIGH_RISK_RULES: tuple[tuple[str, str], ...] = (
    # Core control plane & secrets
    ("core/omni_core/runner.py", "core control plane & secrets"),
    ("core/omni_core/registry.py", "core control plane & secrets"),
    ("core/omni_core/ledger.py", "core control plane & secrets"),
    ("core/omni_core/launchd.py", "core control plane & secrets"),
    ("core/bin/omni-svc", "core control plane & secrets"),
    ("core/board/*.sql", "core control plane & secrets"),
    # Schema & auth/security
    ("atma/api/migrations/*.sql", "schema & auth/security"),
    ("atma/api/utils/auth.py", "schema & auth/security"),
    ("atma/api/utils/connections.py", "schema & auth/security"),
    ("atma/mcp/local_server.py", "schema & auth/security"),
    # Governance & CI/supply chain
    (".github/workflows/*", "governance & CI/supply chain"),
    ("AGENTS.md", "governance & CI/supply chain"),
    ("scripts/hygiene.py", "governance & CI/supply chain"),
    ("scripts/check_trailers.py", "governance & CI/supply chain"),
    ("scripts/hooks/*", "governance & CI/supply chain"),
    ("scripts/review_gate.py", "governance & CI/supply chain"),
    ("install.sh", "governance & CI/supply chain"),
    # Soul Tree & domain governance
    ("atma/soul_tree/AGENTS.md", "soul-tree governance"),
    ("atma/soul_tree/drift_policy.yaml", "soul-tree governance"),
    (".agents/agents/*/manifest.yaml", "soul-tree governance"),
    (".agents/plugins/*/hooks/*", "soul-tree governance"),
)


def _normalize_path(path: str) -> str:
    return domain_ops.normalize_path(path)


def match_high_risk_path(path: str) -> str | None:
    """Return the high-risk category label if ``path`` matches a high-risk rule, else None."""
    normalized = _normalize_path(path)
    for pattern, category in HIGH_RISK_RULES:
        if fnmatchcase(normalized, pattern):
            return category
    return None


def _is_soul_tree_expansion_diff(files: list[str]) -> bool:
    """Return True when every changed file belongs to a Soul Tree expansion or package release."""
    return bool(files) and all(
        any(domain_ops.glob_match(path, pat) for pat in SOUL_TREE_EXPANSION_GLOBS)
        for path in files
    )


def classify_diff(
    changed_files: Iterable[str],
    lines_changed: int,
    *,
    card_tier: str | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_lines: int | None = None,
    soul_tree_drift_tier: int | None = None,
    soul_tree_drift_reasons: Iterable[str] | None = None,
    repo_root: Path | None = None,
) -> dict:
    """Classify a diff into ``auto`` vs ``human`` with explicit, deterministic reasons."""
    files = sorted({_normalize_path(f) for f in changed_files if f})
    domains = domain_ops.resolve_domains(files, repo_root=repo_root)
    reasons: list[str] = []

    if card_tier == "human":
        reasons.append("card tier override: human")

    for path in files:
        category = match_high_risk_path(path)
        if category is not None:
            reasons.append(f"high-risk path ({category}): {path}")

    if soul_tree_drift_tier is not None and soul_tree_drift_tier >= 2:
        detail_list = [str(r) for r in (soul_tree_drift_reasons or []) if str(r).strip()]
        if detail_list:
            reasons.append(
                f"soul-tree drift Tier {soul_tree_drift_tier} (full retrain required): "
                + "; ".join(detail_list)
            )
        else:
            reasons.append(
                f"soul-tree drift Tier {soul_tree_drift_tier} (full retrain required)"
            )

    if len(files) > max_files:
        reasons.append(f"diff size: {len(files)} changed files exceeds threshold of {max_files}")

    if max_lines is not None:
        effective_max_lines = max_lines
    elif (
        domains == ["soul-tree"]
        and _is_soul_tree_expansion_diff(files)
        and (soul_tree_drift_tier is None or soul_tree_drift_tier in (0, 1))
    ):
        effective_max_lines = SOUL_TREE_MAX_LINES
    else:
        effective_max_lines = DEFAULT_MAX_LINES

    if lines_changed > effective_max_lines:
        reasons.append(
            f"diff size: {lines_changed} lines changed exceeds threshold of {effective_max_lines}"
        )

    tier = "human" if reasons else "auto"
    return {
        "tier": tier,
        "reasons": reasons,
        "changed_files": files,
        "lines_changed": lines_changed,
        "domains": domains,
        "soul_tree_drift_tier": soul_tree_drift_tier,
        "hygiene_ok": None,
        "trailers_ok": None,
        "auto_merge_eligible": tier == "auto",
    }


def parse_numstat_z(raw: str) -> tuple[list[str], int]:
    """Parse ``git diff --no-renames --numstat -z`` output into (changed_files, lines_changed)."""
    files: list[str] = []
    lines_changed = 0
    for record in raw.split("\0"):
        if not record:
            continue
        parts = record.split("\t", 2)
        if len(parts) != 3:
            continue
        added_s, deleted_s, path = parts
        if added_s.isdigit():
            lines_changed += int(added_s)
        if deleted_s.isdigit():
            lines_changed += int(deleted_s)
        files.append(path)
    return sorted(set(files)), lines_changed


def git_diff_stats(repo_root: Path, diff_range: str) -> tuple[list[str], int]:
    """Return (changed_files, lines_changed) for ``diff_range`` inside ``repo_root``."""
    res = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--no-renames", "--numstat", "-z", diff_range],
        capture_output=True,
        text=True,
        check=True,
    )
    return parse_numstat_z(res.stdout)


def to_commit_range(diff_range: str) -> str:
    """Convert a three-dot diff range (A...B) to a two-dot commit range (A..B) for git log."""
    if "..." in diff_range:
        left, right = diff_range.split("...", 1)
        return f"{left}..{right}"
    return diff_range


def _resolve_diff_endpoints(repo_root: Path, diff_range: str) -> tuple[str, str | None]:
    """Return ``(base_rev, head_rev)`` for ``diff_range`` (``head_rev=None`` means working tree)."""
    if "..." in diff_range:
        left, right = diff_range.split("...", 1)
        right_rev = right or "HEAD"
        mb = subprocess.run(
            ["git", "-C", str(repo_root), "merge-base", left, right_rev],
            capture_output=True,
            text=True,
        )
        base_rev = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else left
        return base_rev, right_rev
    if ".." in diff_range:
        left, right = diff_range.split("..", 1)
        return left, right or "HEAD"
    return diff_range, None


def _git_show_file(repo_root: Path, rev: str | None, rel_path: str) -> str | None:
    if rev is None:
        target = repo_root / rel_path
        return target.read_text(encoding="utf-8") if target.is_file() else None
    res = subprocess.run(
        ["git", "-C", str(repo_root), "show", f"{rev}:{rel_path}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout


def _find_yaml_python(repo_root: Path) -> Path | None:
    """Locate a repository venv Python (with PyYAML) for canonical Soul Tree drift evaluation."""
    candidates: list[Path] = [
        repo_root / "atma" / "api" / ".venv" / "bin" / "python",
        repo_root / "core" / ".venv" / "bin" / "python",
    ]
    git_common = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
    )
    if git_common.returncode == 0 and git_common.stdout.strip():
        common_raw = Path(git_common.stdout.strip())
        common_root = (
            common_raw.parent
            if common_raw.is_absolute()
            else (repo_root / common_raw).resolve().parent
        )
        candidates.extend(
            [
                common_root / "atma" / "api" / ".venv" / "bin" / "python",
                common_root / "core" / ".venv" / "bin" / "python",
            ]
        )
    script_repo = Path(__file__).resolve().parents[1]
    candidates.extend(
        [
            script_repo / "atma" / "api" / ".venv" / "bin" / "python",
            script_repo / "core" / ".venv" / "bin" / "python",
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _parse_soul_tree_nodes_stdlib(yaml_text: str) -> dict[str, dict[str, Any]]:
    """Stdlib-only parser extracting node identity + rubric hash from omni_soul_tree.yaml.

    Supports both indented sequences (``  - id: ...`` from ``_IndentedSafeDumper``) and
    zero-indented sequences (``- id: ...`` from standard ``yaml.safe_dump``).
    """
    nodes: dict[str, dict[str, Any]] = {}
    in_nodes = False
    node_indent: int | None = None
    cur: dict[str, Any] | None = None
    cur_list_key: str | None = None
    cur_scalar_key: str | None = None

    def flush() -> None:
        if cur is not None and cur.get("id"):
            rubric_blob = json.dumps(
                {
                    "description": cur.get("description", ""),
                    "outcome": cur.get("outcome", ""),
                    "includes": cur.get("includes", []),
                    "excludes": cur.get("excludes", []),
                    "examples": cur.get("examples", []),
                    "governance": cur.get("governance"),
                },
                sort_keys=True,
            ).encode("utf-8")
            cur["rubric_hash"] = hashlib.sha256(rubric_blob).hexdigest()
            nodes[str(cur["id"])] = cur

    for raw in yaml_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0 and not stripped.startswith("- "):
            if stripped.startswith("nodes:"):
                in_nodes = True
                node_indent = None
                continue
            if in_nodes:
                flush()
                cur = None
                in_nodes = False
            continue
        if not in_nodes:
            continue

        if node_indent is None and stripped.startswith("- "):
            node_indent = indent
        if node_indent is None:
            continue
        field_indent = node_indent + 2

        if indent == node_indent and stripped.startswith("- "):
            flush()
            cur = {"includes": [], "excludes": [], "examples": [], "governance": None}
            cur_list_key = None
            cur_scalar_key = None
            rest = stripped[2:].strip()
            if ":" in rest:
                k, _, v = rest.partition(":")
                v_clean = v.strip().strip('"').strip("'")
                cur[k.strip()] = None if v_clean in ("null", "~", "") else v_clean
            continue

        if cur is None:
            continue

        if indent == field_indent and ":" in stripped and not stripped.startswith("- "):
            k, _, v = stripped.partition(":")
            k = k.strip()
            v = v.strip()
            cur_list_key = None
            cur_scalar_key = None
            if k in ("includes", "excludes", "examples"):
                cur[k] = []
                if v != "[]":
                    cur_list_key = k
            elif v in ("null", "~"):
                cur[k] = None
            elif v == "":
                cur[k] = ""
                cur_scalar_key = k
            else:
                cur[k] = v.strip('"').strip("'")
                if k in ("description", "outcome"):
                    cur_scalar_key = k
            continue

        if cur_list_key and stripped.startswith("- ") and indent >= field_indent:
            cur[cur_list_key].append(stripped[2:].strip().strip('"').strip("'"))
            continue

        if cur_scalar_key and not stripped.startswith("- ") and indent > field_indent:
            prev = str(cur.get(cur_scalar_key) or "")
            cur[cur_scalar_key] = f"{prev} {stripped}".strip() if prev else stripped

    flush()
    return nodes


def _evaluate_soul_tree_drift_stdlib(base_yaml: str, head_yaml: str) -> tuple[int, list[str]]:
    """Pure-stdlib mirror of ``atma.soul_tree.drift.diff_snapshots`` + ``evaluate_drift``."""
    old_nodes = _parse_soul_tree_nodes_stdlib(base_yaml)
    new_nodes = _parse_soul_tree_nodes_stdlib(head_yaml)

    old_ids = set(old_nodes)
    new_ids = set(new_nodes)
    shared = sorted(old_ids & new_ids)
    only_old = sorted(old_ids - new_ids)
    only_new = sorted(new_ids - old_ids)

    moved_or_renamed = 0
    rubric_edited = 0

    for nid in shared:
        if old_nodes[nid].get("parent") != new_nodes[nid].get("parent"):
            moved_or_renamed += 1
        if old_nodes[nid].get("rubric_hash") != new_nodes[nid].get("rubric_hash"):
            rubric_edited += 1

    matched_old: set[str] = set()
    matched_new: set[str] = set()

    # Pass 1: moved (same category + case-insensitive name)
    old_by_name: dict[tuple[str, str], list[str]] = {}
    new_by_name: dict[tuple[str, str], list[str]] = {}
    for oid in only_old:
        n = old_nodes[oid]
        old_by_name.setdefault((str(n.get("category")), str(n.get("name", "")).strip().casefold()), []).append(oid)
    for nid in only_new:
        n = new_nodes[nid]
        new_by_name.setdefault((str(n.get("category")), str(n.get("name", "")).strip().casefold()), []).append(nid)
    for key in sorted(set(old_by_name) & set(new_by_name)):
        if len(old_by_name[key]) == 1 and len(new_by_name[key]) == 1:
            oid, nid = old_by_name[key][0], new_by_name[key][0]
            matched_old.add(oid)
            matched_new.add(nid)
            moved_or_renamed += 1
            if old_nodes[oid].get("rubric_hash") != new_nodes[nid].get("rubric_hash"):
                rubric_edited += 1

    # Pass 2: renamed (same category + rubric_hash)
    old_by_rubric: dict[tuple[str, str], list[str]] = {}
    new_by_rubric: dict[tuple[str, str], list[str]] = {}
    for oid in only_old:
        if oid not in matched_old:
            n = old_nodes[oid]
            old_by_rubric.setdefault((str(n.get("category")), str(n.get("rubric_hash", ""))), []).append(oid)
    for nid in only_new:
        if nid not in matched_new:
            n = new_nodes[nid]
            new_by_rubric.setdefault((str(n.get("category")), str(n.get("rubric_hash", ""))), []).append(nid)
    for key in sorted(set(old_by_rubric) & set(new_by_rubric)):
        if key[1] and len(old_by_rubric[key]) == 1 and len(new_by_rubric[key]) == 1:
            matched_old.add(old_by_rubric[key][0])
            matched_new.add(new_by_rubric[key][0])
            moved_or_renamed += 1

    removed = [oid for oid in only_old if oid not in matched_old]
    added = [nid for nid in only_new if nid not in matched_new]
    new_l1 = [nid for nid in added if new_nodes[nid].get("parent") is None]

    denom = max(len(old_nodes), 1)
    struct_count = len(added) + len(removed) + moved_or_renamed
    content_count = struct_count + rubric_edited
    struct_pct = round(100.0 * struct_count / denom, 2)
    content_pct = round(100.0 * content_count / denom, 2)

    t2_reasons: list[str] = []
    if len(removed) >= 1:
        t2_reasons.append(f"{len(removed)} node(s) removed (threshold >= 1)")
    if len(new_l1) >= 1:
        t2_reasons.append(f"{len(new_l1)} new L1 top-level subtree(s) added: {', '.join(new_l1)}")
    if moved_or_renamed >= 5:
        t2_reasons.append(f"{moved_or_renamed} node(s) moved/renamed (threshold >= 5)")
    if struct_count >= 10:
        t2_reasons.append(f"{struct_count} structural change(s) (threshold >= 10)")
    if struct_pct >= 10.0:
        t2_reasons.append(f"structural_churn_pct={struct_pct:.2f}% >= 10.0%")
    if content_pct >= 20.0:
        t2_reasons.append(f"content_churn_pct={content_pct:.2f}% >= 20.0%")
    if t2_reasons:
        return 2, t2_reasons

    t1_reasons: list[str] = []
    if len(added) >= 1:
        t1_reasons.append(f"{len(added)} node(s) added (threshold >= 1)")
    if moved_or_renamed >= 1:
        t1_reasons.append(f"{moved_or_renamed} node(s) moved/renamed (threshold >= 1)")
    if rubric_edited >= 5:
        t1_reasons.append(f"{rubric_edited} node rubric(s) edited (threshold >= 5)")
    if struct_pct >= 1.0:
        t1_reasons.append(f"structural_churn_pct={struct_pct:.2f}% >= 1.0%")
    if content_pct >= 5.0:
        t1_reasons.append(f"content_churn_pct={content_pct:.2f}% >= 5.0%")
    if t1_reasons:
        return 1, t1_reasons

    return 0, []


def _parse_shard_list_stdlib(yaml_text: str) -> list[str]:
    """Extract top-level ``shards:`` relative YAML paths without requiring PyYAML."""
    shards: list[str] = []
    in_shards = False
    for raw in yaml_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_shards = stripped.startswith("shards:")
            continue
        if in_shards and stripped.startswith("- "):
            item = stripped[2:].strip().strip('"').strip("'")
            if item:
                shards.append(item)
    return shards


def _load_tree_files_from_git(repo_root: Path, rev: str, index_yaml: str) -> dict[str, str]:
    """Load the index YAML plus every shard referenced by ``shards:`` at ``rev``."""
    files: dict[str, str] = {"omni_soul_tree.yaml": index_yaml}
    for rel in _parse_shard_list_stdlib(index_yaml):
        if rel.startswith("/") or ".." in Path(rel).parts:
            continue
        content = _git_show_file(repo_root, rev, f"atma/soul_tree/{rel}")
        if content is not None:
            files[rel] = content
    return files


def _evaluate_soul_tree_drift_via_atma(
    repo_root: Path,
    base_yaml: str,
    head_yaml: str,
    *,
    base_files: dict[str, str] | None = None,
    head_files: dict[str, str] | None = None,
) -> tuple[int, list[str]] | None:
    """Evaluate drift using canonical ``atma.soul_tree.drift`` (in-process or repo venv)."""
    atma_root = (
        repo_root
        if (repo_root / "atma" / "soul_tree" / "drift.py").is_file()
        else Path(__file__).resolve().parents[1]
    )
    if not (atma_root / "atma" / "soul_tree" / "drift.py").is_file():
        return None

    policy_file = repo_root / "atma" / "soul_tree" / "drift_policy.yaml"
    if not policy_file.is_file():
        policy_file = atma_root / "atma" / "soul_tree" / "drift_policy.yaml"

    with tempfile.TemporaryDirectory(prefix="omni-review-drift-") as tmpdir:
        base_dir = Path(tmpdir) / "base"
        head_dir = Path(tmpdir) / "head"
        base_dir.mkdir(parents=True, exist_ok=True)
        head_dir.mkdir(parents=True, exist_ok=True)
        base_path = base_dir / "omni_soul_tree.yaml"
        head_path = head_dir / "omni_soul_tree.yaml"
        for rel, content in (base_files or {"omni_soul_tree.yaml": base_yaml}).items():
            dest = base_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        for rel, content in (head_files or {"omni_soul_tree.yaml": head_yaml}).items():
            dest = head_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

        # 1. Try in-process when PyYAML is available.
        try:
            import yaml as _unused_yaml  # noqa: F401

            if str(atma_root) not in sys.path:
                sys.path.insert(0, str(atma_root))
            from atma.soul_tree.drift import (
                build_snapshot,
                diff_snapshots,
                evaluate_drift,
                load_drift_policy,
            )
            from atma.soul_tree.schema import load_tree

            base_snap = build_snapshot(load_tree(base_path), tag="base")
            head_snap = build_snapshot(load_tree(head_path), tag="head")
            policy = load_drift_policy(policy_file) if policy_file.is_file() else None
            report = evaluate_drift(diff_snapshots(base_snap, head_snap), policy=policy)
            return int(report["tier"]), [str(r) for r in (report.get("reasons") or [])]
        except ImportError:
            pass
        except Exception as exc:
            return 2, [f"failed to validate/diff Soul Tree YAML: {exc}"]

        # 2. Try a repository venv Python that has PyYAML.
        venv_py = _find_yaml_python(repo_root)
        if venv_py is None:
            return None

        helper = (
            "import json, sys; from pathlib import Path; "
            "sys.path.insert(0, sys.argv[1]); "
            "from atma.soul_tree.schema import load_tree; "
            "from atma.soul_tree.drift import build_snapshot, diff_snapshots, evaluate_drift, load_drift_policy; "
            "b = build_snapshot(load_tree(Path(sys.argv[2])), tag='base'); "
            "h = build_snapshot(load_tree(Path(sys.argv[3])), tag='head'); "
            "pol = load_drift_policy(Path(sys.argv[4])) if Path(sys.argv[4]).is_file() else None; "
            "rep = evaluate_drift(diff_snapshots(b, h), policy=pol); "
            "print(json.dumps({'tier': int(rep['tier']), 'reasons': list(rep.get('reasons') or [])}))"
        )
        res = subprocess.run(
            [str(venv_py), "-c", helper, str(atma_root), str(base_path), str(head_path), str(policy_file)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            payload = json.loads(res.stdout)
            return int(payload["tier"]), [str(r) for r in payload.get("reasons", [])]
        if res.stderr.strip():
            return 2, [f"failed to validate/diff Soul Tree YAML: {res.stderr.strip().splitlines()[-1]}"]
        return None


def _combine_nodes_stdlib(files: dict[str, str]) -> str:
    """Concatenate ``nodes:`` blocks across index + shard files for pure-stdlib drift diffing."""
    index = files.get("omni_soul_tree.yaml", "")
    extra_blocks: list[str] = []
    for rel in sorted(files):
        if rel == "omni_soul_tree.yaml":
            continue
        for line in files[rel].splitlines():
            if line.strip() == "nodes:":
                continue
            extra_blocks.append(line)
    if not extra_blocks:
        return index
    return index.rstrip() + "\nnodes:\n" + "\n".join(extra_blocks) + "\n"


def compute_soul_tree_drift(
    repo_root: Path,
    diff_range: str,
    changed_files: Iterable[str],
) -> tuple[int | None, list[str]]:
    """Compute ``(soul_tree_drift_tier, reasons)`` if the Soul Tree index or any shard changed."""
    files = {_normalize_path(f) for f in changed_files}
    if not any(is_soul_tree_path(f) for f in files):
        return None, []

    base_rev, head_rev = _resolve_diff_endpoints(repo_root, diff_range)
    base_yaml = _git_show_file(repo_root, base_rev, SOUL_TREE_YAML_PATH)
    head_yaml = _git_show_file(repo_root, head_rev, SOUL_TREE_YAML_PATH)

    if head_yaml is None:
        return 2, [f"{SOUL_TREE_YAML_PATH} was deleted"]
    if base_yaml is None:
        return 2, [f"{SOUL_TREE_YAML_PATH} was newly introduced (no baseline in {base_rev})"]

    base_files = _load_tree_files_from_git(repo_root, base_rev, base_yaml)
    head_files = _load_tree_files_from_git(repo_root, head_rev, head_yaml)

    via_atma = _evaluate_soul_tree_drift_via_atma(
        repo_root, base_yaml, head_yaml, base_files=base_files, head_files=head_files
    )
    if via_atma is not None:
        return via_atma

    return _evaluate_soul_tree_drift_stdlib(
        _combine_nodes_stdlib(base_files),
        _combine_nodes_stdlib(head_files),
    )


def _script_path(repo_root: Path, name: str) -> Path:
    repo_script = repo_root / "scripts" / name
    if repo_script.is_file():
        return repo_script
    return Path(__file__).resolve().parent / name


def run_checks(repo_root: Path, diff_range: str) -> tuple[bool, bool, list[str]]:
    """Run hygiene.py and check_trailers.py and return (hygiene_ok, trailers_ok, diagnostics)."""
    diagnostics: list[str] = []

    hygiene_script = _script_path(repo_root, "hygiene.py")
    hygiene_res = subprocess.run(
        [sys.executable, str(hygiene_script)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    hygiene_ok = hygiene_res.returncode == 0
    if not hygiene_ok:
        detail = (hygiene_res.stdout + "\n" + hygiene_res.stderr).strip()
        diagnostics.append(f"hygiene failed: {detail}")

    trailers_script = _script_path(repo_root, "check_trailers.py")
    commit_range = to_commit_range(diff_range)
    trailers_res = subprocess.run(
        [sys.executable, str(trailers_script), commit_range],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    trailers_ok = trailers_res.returncode == 0
    if not trailers_ok:
        detail = (trailers_res.stdout + "\n" + trailers_res.stderr).strip()
        diagnostics.append(f"trailers failed: {detail}")

    return hygiene_ok, trailers_ok, diagnostics


def evaluate(
    repo_root: Path,
    diff_range: str,
    *,
    card_tier: str | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_lines: int | None = None,
    run_gate_checks: bool = False,
) -> tuple[dict, list[str]]:
    """Evaluate a git diff range and optionally run hygiene + trailer checks."""
    changed_files, lines_changed = git_diff_stats(repo_root, diff_range)
    drift_tier, drift_reasons = compute_soul_tree_drift(repo_root, diff_range, changed_files)
    verdict = classify_diff(
        changed_files,
        lines_changed,
        card_tier=card_tier,
        max_files=max_files,
        max_lines=max_lines,
        soul_tree_drift_tier=drift_tier,
        soul_tree_drift_reasons=drift_reasons,
        repo_root=repo_root,
    )
    diagnostics: list[str] = []
    if run_gate_checks:
        hygiene_ok, trailers_ok, diagnostics = run_checks(repo_root, diff_range)
        verdict["hygiene_ok"] = hygiene_ok
        verdict["trailers_ok"] = trailers_ok
        verdict["auto_merge_eligible"] = (
            verdict["tier"] == "auto" and hygiene_ok and trailers_ok
        )
    return verdict, diagnostics


def _format_human(verdict: dict) -> str:
    domains_str = ", ".join(verdict.get("domains") or []) or "none"
    lines = [
        f"review_gate: tier={verdict['tier']} "
        f"(files={len(verdict['changed_files'])}, lines={verdict['lines_changed']}, "
        f"domains=[{domains_str}], auto_merge_eligible={verdict['auto_merge_eligible']})"
    ]
    if verdict.get("soul_tree_drift_tier") is not None:
        lines.append(f"  soul_tree_drift_tier: {verdict['soul_tree_drift_tier']}")
    if verdict["hygiene_ok"] is not None:
        lines.append(f"  hygiene_ok: {verdict['hygiene_ok']}")
    if verdict["trailers_ok"] is not None:
        lines.append(f"  trailers_ok: {verdict['trailers_ok']}")
    if verdict["reasons"]:
        lines.append("  reasons:")
        for reason in verdict["reasons"]:
            lines.append(f"    - {reason}")
    else:
        lines.append("  reasons: none (within auto-merge thresholds)")
    return "\n".join(lines)


def _repo_root(start: Path) -> Path:
    res = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(res.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Risk-tiered automated review and merge gate for Omni Dev."
    )
    parser.add_argument(
        "diff_range",
        nargs="?",
        default="origin/main...HEAD",
        help="Git diff range to inspect (default: origin/main...HEAD).",
    )
    parser.add_argument(
        "--card-tier",
        choices=("auto", "human"),
        default=None,
        help="Optional card-level review tier override ('human' always forces human review).",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=DEFAULT_MAX_FILES,
        help=f"Maximum changed files for auto tier (default: {DEFAULT_MAX_FILES}).",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=None,
        help=(
            f"Maximum added+deleted lines for auto tier (default: {DEFAULT_MAX_LINES}, "
            f"or {SOUL_TREE_MAX_LINES} for pure Tier 0/1 soul-tree expansions)."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Also run scripts/hygiene.py and scripts/check_trailers.py.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured verdict as JSON.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Path inside the target git repository (default: current directory).",
    )
    args = parser.parse_args(argv)

    start = (args.repo or Path.cwd()).resolve()
    try:
        repo_root = _repo_root(start)
        verdict, diagnostics = evaluate(
            repo_root,
            args.diff_range,
            card_tier=args.card_tier,
            max_files=args.max_files,
            max_lines=args.max_lines,
            run_gate_checks=args.check,
        )
    except subprocess.CalledProcessError as exc:
        msg = exc.stderr.strip() or str(exc)
        print(f"review_gate: git error: {msg}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(verdict, indent=2))
    else:
        print(_format_human(verdict))

    for diag in diagnostics:
        print(diag, file=sys.stderr)

    if args.check and not (verdict["hygiene_ok"] and verdict["trailers_ok"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

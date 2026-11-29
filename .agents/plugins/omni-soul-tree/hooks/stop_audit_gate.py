#!/usr/bin/env python3
"""Stop audit gate for the Omni Soul Tree Agent plugin.

Blocks completion (``{"decision": "continue", "reason": "..."}``) whenever any dirty
Soul Tree YAML file fails ``atma soul-tree validate`` or ``atma soul-tree audit --strict``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping, Optional

_NON_TREE_YAML_NAMES = frozenset({"drift_policy.yaml", "manifest.yaml"})
_BYPASS_TERMINATION_REASONS = frozenset(
    {
        "USER_CANCELED",
        "ERROR",
        "MAX_INVOCATIONS",
        "MAX_FORCED_INVOCATIONS",
        "MAX_TOKEN_BUDGET_EXCEEDED",
    }
)


def _find_repo_root(payload: Mapping[str, Any]) -> Optional[Path]:
    candidates: list[Path] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(Path(cwd).expanduser())
    ws = payload.get("workspacePaths")
    if isinstance(ws, list):
        for item in ws:
            if isinstance(item, str) and item.strip():
                candidates.append(Path(item).expanduser())
    candidates.append(Path(__file__).resolve().parents[4])

    for cand in candidates:
        cur = cand if cand.is_dir() else cand.parent
        for parent in (cur, *cur.parents):
            if (parent / ".git").exists() and (parent / "atma" / "soul_tree").is_dir():
                return parent.resolve()
            if (parent / "atma" / "soul_tree").is_dir():
                return parent.resolve()
    return None


def _resolve_python(repo_root: Path) -> str:
    candidates = [
        os.environ.get("ATMA_PYTHON", ""),
        os.environ.get("OMNI_PYTHON", ""),
        str(repo_root / "atma" / "api" / ".venv" / "bin" / "python"),
        str(repo_root / ".omni-local" / "api" / "bin" / "python"),
    ]
    git_common = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    if git_common.returncode == 0 and git_common.stdout.strip():
        raw_common = Path(git_common.stdout.strip())
        common_dir = raw_common if raw_common.is_absolute() else (repo_root / raw_common).resolve()
        common_root = common_dir.parent
        candidates.extend(
            [
                str(common_root / "atma" / "api" / ".venv" / "bin" / "python"),
                str(common_root / ".omni-local" / "api" / "bin" / "python"),
            ]
        )
    candidates.append(sys.executable)
    for cand in candidates:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return sys.executable


def find_dirty_soul_tree_yamls(repo_root: Path) -> list[Path]:
    """Return existing dirty (modified/staged/untracked) Soul Tree catalog YAML files."""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain", "--", "atma/soul_tree"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []

    dirty: list[Path] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        rel = line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        rel = rel.strip('"')
        cand = (repo_root / rel).resolve()
        if (
            cand.is_file()
            and cand.suffix.lower() in (".yaml", ".yml")
            and cand.name not in _NON_TREE_YAML_NAMES
        ):
            dirty.append(cand)
    return sorted(set(dirty))


def evaluate_stop_gate(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate a Stop hook payload; return ``continue`` if dirty Soul Tree YAML fails strict audit."""
    term = str(payload.get("terminationReason") or "").strip().upper()
    if term in _BYPASS_TERMINATION_REASONS:
        return {"decision": "allow"}

    repo_root = _find_repo_root(payload)
    if repo_root is None:
        return {"decision": "allow"}

    dirty_files = find_dirty_soul_tree_yamls(repo_root)
    if not dirty_files:
        return {"decision": "allow"}

    py = _resolve_python(repo_root)
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{repo_root}:{repo_root / 'atma' / 'api'}:{repo_root / 'lib' / 'src'}"

    failures: list[str] = []
    for yaml_path in dirty_files:
        rel = yaml_path.relative_to(repo_root).as_posix()
        val_proc = subprocess.run(
            [py, "-P", "-m", "atma.cli", "soul-tree", "validate", "--file", str(yaml_path), "--json"],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if val_proc.returncode != 0:
            failures.append(f"{rel}: failed `atma soul-tree validate`")
            continue

        audit_proc = subprocess.run(
            [py, "-P", "-m", "atma.cli", "soul-tree", "audit", "--strict", "--file", str(yaml_path), "--json"],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if audit_proc.returncode != 0:
            detail = ""
            try:
                rep = json.loads(audit_proc.stdout)
                detail = f" ({rep.get('error_count', 0)} error(s), {rep.get('warning_count', 0)} warning(s))"
            except Exception:
                pass
            failures.append(f"{rel}: failed `atma soul-tree audit --strict`{detail}")

    if failures:
        return {
            "decision": "continue",
            "reason": (
                "Soul Tree stop audit gate blocked completion because dirty Soul Tree YAML failed "
                "strict checks:\n- "
                + "\n- ".join(failures)
                + "\nFix all schema errors and audit warnings, then re-run `atma/bin/atma soul-tree audit --strict`."
            ),
        }

    return {"decision": "allow"}


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        print(json.dumps({"decision": "allow"}))
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {}
    decision = evaluate_stop_gate(payload if isinstance(payload, Mapping) else {})
    print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""PostToolUse fast validation hook for edited Soul Tree YAML files."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping, Optional

_NON_TREE_YAML_NAMES = frozenset({"drift_policy.yaml", "manifest.yaml"})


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
            if (parent / "atma" / "soul_tree").is_dir():
                return parent.resolve()
    return None


def _extract_edited_path(payload: Mapping[str, Any], cwd: Path) -> Optional[Path]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, Mapping):
        return None
    args = tool_call.get("args")
    if not isinstance(args, Mapping):
        return None
    for key in ("Path", "path", "file_path", "TargetFile", "target_file"):
        raw = args.get(key)
        if isinstance(raw, str) and raw.strip():
            cand = Path(raw.strip()).expanduser()
            return (cand if cand.is_absolute() else cwd / cand).resolve()
    return None


def validation_target(target: Path, repo_root: Path) -> Optional[Path]:
    """Validate a sharded pack through its index, including after a shard deletion."""
    root = repo_root.resolve() / "atma" / "soul_tree"
    try:
        rel = target.resolve().relative_to(root)
    except ValueError:
        return None
    if (rel.suffix.lower() not in (".yaml", ".yml") or rel.name in _NON_TREE_YAML_NAMES
            or rel.parts[0] == "blueprints"):
        return None
    if rel.parts[0] == "tree" or rel.as_posix() in {"activity_catalog.yaml", "dokim_groups.yaml"}:
        return root / "omni_soul_tree.yaml"
    return target if target.is_file() else None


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


def run_post_edit_validate(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an edited Soul Tree YAML file and return structured diagnostics."""
    if payload.get("error"):
        return {"checked": False, "reason": "tool_error"}

    repo_root = _find_repo_root(payload)
    if repo_root is None:
        return {"checked": False, "reason": "repo_not_found"}

    cwd_raw = payload.get("cwd")
    cwd = Path(cwd_raw).expanduser().resolve() if isinstance(cwd_raw, str) and cwd_raw.strip() else repo_root
    target = _extract_edited_path(payload, cwd)
    target = validation_target(target, repo_root) if target else None
    if target is None:
        return {"checked": False, "reason": "not_soul_tree_yaml"}

    py = _resolve_python(repo_root)
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{repo_root}:{repo_root / 'atma' / 'api'}:{repo_root / 'lib' / 'src'}"
    proc = subprocess.run(
        [py, "-P", "-m", "atma.cli", "soul-tree", "validate", "--file", str(target), "--json"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    parsed: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            parsed = {"raw_output": proc.stdout.strip()}
    return {
        "checked": True,
        "file": str(target),
        "valid": proc.returncode == 0,
        "returncode": proc.returncode,
        "result": parsed,
        "stderr": proc.stderr.strip(),
    }


def main() -> int:
    raw = sys.stdin.read().strip()
    if raw:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {}
        if isinstance(payload, Mapping):
            outcome = run_post_edit_validate(payload)
            if outcome.get("checked") and not outcome.get("valid"):
                errs = outcome.get("result", {}).get("errors") or []
                summary = "; ".join(str(e) for e in errs[:5]) or outcome.get("stderr") or "validation failed"
                print(
                    f"[soul-tree-post-edit-validate] INVALID {outcome['file']}: {summary}",
                    file=sys.stderr,
                )
    # Per Antigravity PostToolUse hook contract, stdout must be an empty JSON object.
    print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

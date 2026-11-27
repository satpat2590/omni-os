#!/usr/bin/env python3
"""Risk-tiered automated review and merge gate for Omni Dev.

    python3 scripts/review_gate.py origin/main...HEAD
    python3 scripts/review_gate.py origin/main...HEAD --json
    python3 scripts/review_gate.py origin/main...HEAD --check --json
    python3 scripts/review_gate.py origin/main...HEAD --card-tier human

Classifies a git diff as:
- ``auto``: localized change eligible for automated merge once CI/tests/hygiene/trailers pass.
- ``human``: touches high-risk paths, exceeds size thresholds, or has an explicit human tier override.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
import subprocess
import sys
from pathlib import Path
from typing import Iterable

DEFAULT_MAX_FILES = 10
DEFAULT_MAX_LINES = 400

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
)


def _normalize_path(path: str) -> str:
    normalized = path
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def match_high_risk_path(path: str) -> str | None:
    """Return the high-risk category label if ``path`` matches a high-risk rule, else None."""
    normalized = _normalize_path(path)
    for pattern, category in HIGH_RISK_RULES:
        if fnmatchcase(normalized, pattern):
            return category
    return None


def classify_diff(
    changed_files: Iterable[str],
    lines_changed: int,
    *,
    card_tier: str | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_lines: int = DEFAULT_MAX_LINES,
) -> dict:
    """Classify a diff into ``auto`` vs ``human`` with explicit, deterministic reasons."""
    files = sorted({_normalize_path(f) for f in changed_files if f})
    reasons: list[str] = []

    if card_tier == "human":
        reasons.append("card tier override: human")

    for path in files:
        category = match_high_risk_path(path)
        if category is not None:
            reasons.append(f"high-risk path ({category}): {path}")

    if len(files) > max_files:
        reasons.append(f"diff size: {len(files)} changed files exceeds threshold of {max_files}")

    if lines_changed > max_lines:
        reasons.append(f"diff size: {lines_changed} lines changed exceeds threshold of {max_lines}")

    tier = "human" if reasons else "auto"
    return {
        "tier": tier,
        "reasons": reasons,
        "changed_files": files,
        "lines_changed": lines_changed,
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
    max_lines: int = DEFAULT_MAX_LINES,
    run_gate_checks: bool = False,
) -> tuple[dict, list[str]]:
    """Evaluate a git diff range and optionally run hygiene + trailer checks."""
    changed_files, lines_changed = git_diff_stats(repo_root, diff_range)
    verdict = classify_diff(
        changed_files,
        lines_changed,
        card_tier=card_tier,
        max_files=max_files,
        max_lines=max_lines,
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
    lines = [
        f"review_gate: tier={verdict['tier']} "
        f"(files={len(verdict['changed_files'])}, lines={verdict['lines_changed']}, "
        f"auto_merge_eligible={verdict['auto_merge_eligible']})"
    ]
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
        default=DEFAULT_MAX_LINES,
        help=f"Maximum added+deleted lines for auto tier (default: {DEFAULT_MAX_LINES}).",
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

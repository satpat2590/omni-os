#!/usr/bin/env python3
"""Cheap decision-model triage for second-opinion review.

Outcomes:
  no_review_needed     — docs/tests-only, small, no structural or classifier paths
  review_recommended   — mixed or larger diffs that are not forced
  review_required      — structural Soul Tree or classifier changes, always

A configured decision model may escalate. It may never downgrade a forced
``review_required``. Missing models fail closed to the deterministic floor.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
import os
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence

OUTCOMES = ("no_review_needed", "review_recommended", "review_required")
SEVERITY = {name: index for index, name in enumerate(OUTCOMES)}

STRUCTURAL_GLOBS = (
    "atma/soul_tree/*.yaml",
    "atma/soul_tree/tree/**/*.yaml",
    "atma/soul_tree/soul-tree-pack.json",
    "atma/soul_tree/snapshots/*.json",
    "atma/soul_tree/dokim_groups.yaml",
    "atma/api/utils/classifiers/benchmark*.json",
)
CLASSIFIER_GLOBS = (
    "atma/api/utils/classifiers/*.py",
    "scripts/atma-train",
    "scripts/atma-classify",
    "scripts/atma-distill",
    "scripts/gardener_sync.py",
)
LOW_RISK_GLOBS = (
    "docs/**",
    "*.md",
    "tests/**",
    "core/tests/**",
    "atma/api/tests/**",
)


def _normalize(path: str) -> str:
    return str(path).replace("\\", "/").lstrip("./")


def _matches(path: str, globs: Iterable[str]) -> bool:
    normalized = _normalize(path)
    return any(fnmatchcase(normalized, pattern) for pattern in globs)


def force_review(changed_files: Sequence[str]) -> list[str]:
    reasons = []
    for path in changed_files:
        if _matches(path, STRUCTURAL_GLOBS):
            reasons.append(f"structural change: {_normalize(path)}")
        elif _matches(path, CLASSIFIER_GLOBS):
            reasons.append(f"classifier change: {_normalize(path)}")
    return reasons


def cheap_outcome(changed_files: Sequence[str], lines_changed: int = 0) -> tuple[str, list[str]]:
    files = [_normalize(path) for path in changed_files if path]
    forced = force_review(files)
    if forced:
        return "review_required", forced
    if not files:
        return "no_review_needed", ["empty diff"]
    if all(_matches(path, LOW_RISK_GLOBS) for path in files) and lines_changed <= 80 and len(files) <= 4:
        return "no_review_needed", ["docs or tests only"]
    reasons = []
    if lines_changed > 80:
        reasons.append(f"diff size: {lines_changed} lines")
    if len(files) > 4:
        reasons.append(f"diff size: {len(files)} files")
    if not reasons:
        reasons.append("mixed paths need a second look")
    return "review_recommended", reasons


def _max_outcome(left: str, right: str) -> str:
    return left if SEVERITY[left] >= SEVERITY[right] else right


def ask_decision_model(
    state: Mapping[str, Any],
    decide: Callable[[Mapping[str, Any]], str | None] | None = None,
) -> str | None:
    """Ask an optional decision model. Returns None when unavailable."""
    if decide is not None:
        answer = decide(state)
        return answer if answer in OUTCOMES else None
    if (os.environ.get("OMNI_REVIEW_TRIAGE_MODEL") or "").strip() in ("", "0", "off"):
        return None
    # Hosted/local decision models are optional. Without an injected client the
    # cheap floor stands; callers that have omnikit.jev can wrap this function.
    return None


def triage(
    changed_files: Sequence[str],
    *,
    lines_changed: int = 0,
    decide: Callable[[Mapping[str, Any]], str | None] | None = None,
) -> dict[str, Any]:
    files = [_normalize(path) for path in changed_files if path]
    outcome, reasons = cheap_outcome(files, lines_changed)
    forced = outcome == "review_required" and bool(force_review(files))
    model = ask_decision_model(
        {"files": files, "lines_changed": lines_changed, "floor": outcome},
        decide=decide,
    )
    if model:
        if forced and SEVERITY[model] < SEVERITY["review_required"]:
            reasons.append("decision model cannot downgrade structural or classifier review")
        else:
            outcome = _max_outcome(outcome, model)
            reasons.append(f"decision model: {model}")
    return {
        "outcome": outcome,
        "forced": forced,
        "reasons": reasons,
        "changed_files": files,
        "lines_changed": lines_changed,
        "model": model,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", help="Changed paths")
    parser.add_argument("--lines", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = triage(args.files, lines_changed=args.lines)
    if args.json:
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(result["outcome"])
        for reason in result["reasons"]:
            print(f"  {reason}")
    return 0 if result["outcome"] != "review_required" else 2


if __name__ == "__main__":
    raise SystemExit(main())

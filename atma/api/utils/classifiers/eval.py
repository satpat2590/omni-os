"""Offline evaluation harness for Soul Tree classifiers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from .base import SoulTreeClassifier, SoulTreeView

DEFAULT_BENCHMARK_PATH = Path(__file__).resolve().with_name("benchmark.json")


def load_benchmark(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load evaluation cases from a JSON benchmark file."""
    target = Path(path) if path is not None else DEFAULT_BENCHMARK_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        return list(data["cases"])
    if isinstance(data, list):
        return list(data)
    raise ValueError(f"Benchmark JSON must be a list or an object with a 'cases' list: {target}")


def evaluate(
    classifier: SoulTreeClassifier,
    tree: SoulTreeView | None = None,
    cases: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate a SoulTreeClassifier against a labeled benchmark dataset.

    Reports root accuracy, exact path accuracy, abstention accuracy, average
    candidates evaluated, total tree nodes, context reduction ratio, and
    per-case diagnostics.
    """
    tree = tree or SoulTreeView.load_default()
    dataset = list(cases) if cases is not None else load_benchmark()

    classifiable_total = 0
    root_correct = 0
    exact_correct = 0
    abstain_total = 0
    abstain_correct = 0
    overall_correct = 0
    total_candidates_evaluated = 0
    diagnostics: list[dict[str, Any]] = []

    for idx, case in enumerate(dataset, 1):
        case_id = str(case.get("id") or f"case-{idx:02d}")
        title = str(case["title"])
        description = str(case.get("description") or "")
        hint = case.get("hint")
        expect_abstain = bool(case.get("expect_abstain", False))
        expected_category = case.get("expected_category")
        expected_path = list(case.get("expected_path") or [])
        accepted_paths = [list(p) for p in case.get("accepted_paths") or []]
        if expected_path and expected_path not in accepted_paths:
            accepted_paths.insert(0, expected_path)

        result = classifier.classify(
            title=title,
            description=description,
            hint=hint,
            tree=tree,
        )
        total_candidates_evaluated += result.candidates_evaluated
        did_abstain = result.method == "needs_context" or not result.path

        if expect_abstain:
            abstain_total += 1
            abstain_ok = did_abstain
            if abstain_ok:
                abstain_correct += 1
                overall_correct += 1
            root_ok = None
            exact_ok = None
            passed = abstain_ok
        else:
            classifiable_total += 1
            root_ok = (not did_abstain) and (result.category == expected_category)
            exact_ok = root_ok and (
                (not accepted_paths and bool(result.path))
                or (list(result.path) in accepted_paths)
            )
            if root_ok:
                root_correct += 1
            if exact_ok:
                exact_correct += 1
                overall_correct += 1
            abstain_ok = None
            passed = exact_ok

        diagnostics.append(
            {
                "id": case_id,
                "title": title,
                "description": description,
                "hint": hint,
                "expect_abstain": expect_abstain,
                "expected_category": expected_category,
                "expected_path": expected_path,
                "predicted_category": result.category,
                "predicted_path": list(result.path),
                "predicted_node_id": result.node_id,
                "method": result.method,
                "confidence": result.confidence,
                "abstain_reason": result.abstain_reason,
                "candidates_evaluated": result.candidates_evaluated,
                "root_ok": root_ok,
                "exact_ok": exact_ok,
                "abstain_ok": abstain_ok,
                "passed": passed,
            }
        )

    total_cases = len(dataset)
    avg_candidates = (total_candidates_evaluated / total_cases) if total_cases else 0.0
    total_nodes = tree.total_nodes
    context_reduction = (
        max(0.0, 1.0 - (avg_candidates / total_nodes)) if total_nodes > 0 else 0.0
    )

    return {
        "tree_name": tree.name,
        "classifier_name": getattr(classifier, "name", type(classifier).__name__),
        "total_cases": total_cases,
        "classifiable_cases": classifiable_total,
        "abstain_cases": abstain_total,
        "root_accuracy": round(root_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "exact_path_accuracy": round(exact_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "abstention_accuracy": round(abstain_correct / abstain_total, 4) if abstain_total else 1.0,
        "overall_accuracy": round(overall_correct / total_cases, 4) if total_cases else 1.0,
        "avg_candidates_evaluated": round(avg_candidates, 2),
        "total_tree_nodes": total_nodes,
        "context_reduction_ratio": round(context_reduction, 4),
        "cases": diagnostics,
    }

"""Offline evaluation harness for Soul Tree classifiers.

A case expects either an abstention or one or more tag paths:

    {"id", "title", "description", "expected_category", "expected_path", "accepted_paths",
     "expected_paths": [{"category": "...", "path": [...]}, ...], "expect_abstain"}

``expected_path`` / ``accepted_paths`` grade the primary prediction (exact path accuracy).
``expected_paths`` lists every tag the task should carry (for example a skill tag and a venture
tag); the primary prediction is exact when it is any of them, and the full predicted set (the
primary plus any ``secondary`` results a classifier returns) is graded with set precision/recall.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from .base import SoulTreeClassifier, SoulTreeView

DEFAULT_BENCHMARK_PATH = Path(__file__).resolve().with_name("benchmark.json")
REAL_BENCHMARK_PATH = Path(__file__).resolve().with_name("benchmark_real.json")
ECE_BINS = 10
UNCLASSIFIED = "unclassified"


def load_benchmark(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load evaluation cases from a JSON benchmark file."""
    target = Path(path) if path is not None else DEFAULT_BENCHMARK_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        return list(data["cases"])
    if isinstance(data, list):
        return list(data)
    raise ValueError(f"Benchmark JSON must be a list or an object with a 'cases' list: {target}")


def _key(category: Any, path: Iterable[Any]) -> tuple[str, tuple[str, ...]]:
    return (str(category or ""), tuple(str(p) for p in path))


def expected_set(case: dict[str, Any]) -> set[tuple[str, tuple[str, ...]]]:
    """Every (category, path) the case expects; empty for an abstention case."""
    if case.get("expect_abstain"):
        return set()
    raw = case.get("expected_paths")
    if raw:
        return {_key(item.get("category"), item.get("path") or []) for item in raw}
    path = list(case.get("expected_path") or [])
    return {_key(case.get("expected_category"), path)} if path else set()


def predicted_set(result: Any) -> set[tuple[str, tuple[str, ...]]]:
    """The primary prediction plus any ``secondary`` results; empty when it abstained."""
    if result.method == "needs_context" or not result.path:
        return set()
    out = {_key(result.category, result.path)}
    for extra in getattr(result, "secondary", None) or ():
        if getattr(extra, "path", None):
            out.add(_key(extra.category, extra.path))
    return out


def expected_calibration_error(points: Sequence[tuple[float, bool]], bins: int = ECE_BINS) -> float | None:
    """ECE over (confidence, correct) pairs for answered cases; None with no answers."""
    if not points:
        return None
    total = len(points)
    ece = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(c, ok) for c, ok in points if (lo <= c < hi) or (b == bins - 1 and c == 1.0)]
        if not sel:
            continue
        conf = sum(c for c, _ in sel) / len(sel)
        acc = sum(1 for _, ok in sel if ok) / len(sel)
        ece += abs(acc - conf) * len(sel) / total
    return round(ece, 4)


def evaluate(
    classifier: SoulTreeClassifier,
    tree: SoulTreeView | None = None,
    cases: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate a SoulTreeClassifier against a labeled benchmark dataset.

    Reports root accuracy, exact path accuracy, abstention accuracy, the wrong-answer rate
    (answered but wrong, which is worse than abstaining), set precision/recall/F1 over all tag
    paths, a per-root confusion table, expected calibration error, average candidates evaluated,
    context reduction, and per-case diagnostics.
    """
    tree = tree or SoulTreeView.load_default()
    dataset = list(cases) if cases is not None else load_benchmark()

    classifiable_total = 0
    root_correct = 0
    exact_correct = 0
    strict_exact_correct = 0
    abstain_total = 0
    abstain_correct = 0
    overall_correct = 0
    wrong_answers = 0
    total_candidates_evaluated = 0
    tp = fp = fn = 0
    confusion: dict[str, dict[str, int]] = {}
    calibration: list[tuple[float, bool]] = []
    diagnostics: list[dict[str, Any]] = []

    for idx, case in enumerate(dataset, 1):
        case_id = str(case.get("id") or f"case-{idx:02d}")
        title = str(case["title"])
        description = str(case.get("description") or "")
        hint = case.get("hint")
        expect_abstain = bool(case.get("expect_abstain", False))
        expected = expected_set(case)
        expected_category = case.get("expected_category")
        expected_path = list(case.get("expected_path") or [])
        if not expected_category and expected:
            expected_category = sorted(expected)[0][0]
        accepted_paths = [list(p) for p in case.get("accepted_paths") or []]
        if expected_path and expected_path not in accepted_paths:
            accepted_paths.insert(0, expected_path)
        accepted_keys = {_key(expected_category, p) for p in accepted_paths} | expected

        result = classifier.classify(
            title=title,
            description=description,
            hint=hint,
            tree=tree,
        )
        total_candidates_evaluated += result.candidates_evaluated
        did_abstain = result.method == "needs_context" or not result.path
        predicted = predicted_set(result)
        primary_key = _key(result.category, result.path)
        if primary_key in predicted and primary_key in accepted_keys and primary_key not in expected:
            # An accepted alternate stands in for the expected primary path.
            primary_expected = _key(expected_category, expected_path)
            predicted = (predicted - {primary_key}) | {primary_expected}

        tp += len(predicted & expected)
        fp += len(predicted - expected)
        fn += len(expected - predicted)

        if expect_abstain:
            abstain_total += 1
            abstain_ok = did_abstain
            if abstain_ok:
                abstain_correct += 1
                overall_correct += 1
            else:
                wrong_answers += 1
            root_ok = None
            exact_ok = None
            strict_exact_ok = None
            passed = abstain_ok
            expected_roots = {UNCLASSIFIED}
        else:
            classifiable_total += 1
            expected_roots = {cat for cat, _ in expected} or {str(expected_category)}
            root_ok = (not did_abstain) and (result.category in expected_roots)
            exact_ok = root_ok and (
                (not accepted_keys and bool(result.path)) or (primary_key in accepted_keys)
            )
            strict_exact_ok = (not did_abstain) and (
                (not expected and bool(result.path)) or (predicted == expected)
            )
            if root_ok:
                root_correct += 1
            if exact_ok:
                exact_correct += 1
                overall_correct += 1
            elif not did_abstain:
                wrong_answers += 1
            if strict_exact_ok:
                strict_exact_correct += 1
            abstain_ok = None
            passed = exact_ok

        got_root = UNCLASSIFIED if did_abstain else result.category
        for exp_root in sorted(expected_roots):
            row = confusion.setdefault(exp_root, {})
            row[got_root] = row.get(got_root, 0) + 1
        if not did_abstain:
            calibration.append((max(0.0, min(1.0, float(result.confidence))), bool(passed)))

        diagnostics.append(
            {
                "id": case_id,
                "title": title,
                "description": description,
                "hint": hint,
                "expect_abstain": expect_abstain,
                "expected_category": expected_category,
                "expected_path": expected_path,
                "expected_paths": [{"category": c, "path": list(p)} for c, p in sorted(expected)],
                "predicted_category": result.category,
                "predicted_path": list(result.path),
                "predicted_paths": [{"category": c, "path": list(p)} for c, p in sorted(predicted)],
                "predicted_node_id": result.node_id,
                "method": result.method,
                "confidence": result.confidence,
                "abstain_reason": result.abstain_reason,
                "candidates_evaluated": result.candidates_evaluated,
                "root_ok": root_ok,
                "exact_ok": exact_ok,
                "strict_exact_ok": strict_exact_ok,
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
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return {
        "tree_name": tree.name,
        "classifier_name": getattr(classifier, "name", type(classifier).__name__),
        "total_cases": total_cases,
        "classifiable_cases": classifiable_total,
        "abstain_cases": abstain_total,
        "root_accuracy": round(root_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "exact_path_accuracy": round(exact_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "strict_exact_match": round(strict_exact_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "abstention_accuracy": round(abstain_correct / abstain_total, 4) if abstain_total else 1.0,
        "overall_accuracy": round(overall_correct / total_cases, 4) if total_cases else 1.0,
        "wrong_answer_rate": round(wrong_answers / total_cases, 4) if total_cases else 0.0,
        "path_precision": round(precision, 4),
        "path_recall": round(recall, 4),
        "path_f1": round(f1, 4),
        "expected_calibration_error": expected_calibration_error(calibration),
        "answered_cases": len(calibration),
        "root_confusion": confusion,
        "avg_candidates_evaluated": round(avg_candidates, 2),
        "total_tree_nodes": total_nodes,
        "context_reduction_ratio": round(context_reduction, 4),
        "cases": diagnostics,
    }


def seed_cases_from_tasks(tasks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn ``atma task list --json`` output into benchmark cases.

    A task whose classification method is ``manual`` is gold: its tag paths become
    ``expected_paths``. Every other task is emitted with ``needs_label: true`` and its current
    paths under ``current_paths``, for a person (or a teacher model, then a person) to label.
    """
    cases: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for task in tasks:
        title = str(task.get("title") or "").strip()
        description = str(task.get("description") or "").strip()
        if not title or (title.lower(), description.lower()) in seen:
            continue
        seen.add((title.lower(), description.lower()))
        cls = task.get("classification") or {}
        paths: list[dict[str, Any]] = []
        # The classification snapshot holds full paths; task_tags rows only carry a tag name.
        for item in cls.get("paths") or []:
            if isinstance(item, dict) and item.get("path"):
                paths.append({"category": item.get("category"), "path": list(item["path"])})
        if not paths and cls.get("path"):
            paths.append({"category": cls.get("assigned_category") or task.get("category"), "path": list(cls["path"])})
        if not paths:
            for tag in task.get("tags") or []:
                if isinstance(tag, dict) and tag.get("name"):
                    paths.append({"category": tag.get("category") or task.get("category"),
                                  "path": [tag["name"]], "partial": True})
        case: dict[str, Any] = {
            "id": f"task-{task.get('id')}",
            "title": title,
            "description": description,
            "source": "atma-task",
        }
        if cls.get("method") == "manual" and paths and not any(p.get("partial") for p in paths):
            case["expected_paths"] = paths
            case["expected_category"] = paths[0]["category"]
            case["expected_path"] = paths[0]["path"]
        else:
            case["needs_label"] = True
            case["current_paths"] = paths
            case["current_method"] = cls.get("method")
        cases.append(case)
    return cases

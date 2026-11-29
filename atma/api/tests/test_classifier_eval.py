"""Tests for the classifier eval metrics, the real-phrasing benchmark and benchmark seeding (OMNI-31)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from utils.classifiers import SoulTreeView
from utils.classifiers.eval import (
    DEFAULT_BENCHMARK_PATH,
    REAL_BENCHMARK_PATH,
    evaluate,
    expected_calibration_error,
    expected_set,
    load_benchmark,
    predicted_set,
    seed_cases_from_tasks,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _res(category: str, path: list[str], confidence: float = 0.9, secondary=None) -> SimpleNamespace:
    """A classifier result stand-in; real results are frozen and carry no ``secondary`` yet."""
    return SimpleNamespace(
        category=category,
        path=path,
        node_id="x" if path else None,
        confidence=confidence,
        method="stub" if path else "needs_context",
        abstain_reason=None if path else "stub",
        candidates_evaluated=1,
        secondary=list(secondary or []),
    )


class _Lookup:
    """Returns a canned result per title."""

    name = "stub"

    def __init__(self, answers: dict[str, SimpleNamespace]):
        self.answers = answers

    def classify(self, *, title: str, description: str = "", hint: Any = None, tree: Any = None) -> SimpleNamespace:
        return self.answers.get(title) or _res("unclassified", [], 0.0)


def test_expected_and_predicted_sets_cover_two_tags():
    case = {
        "expected_category": "mental",
        "expected_path": ["Computer Science", "Algorithms"],
        "expected_paths": [
            {"category": "mental", "path": ["Computer Science", "Algorithms"]},
            {"category": "financial", "path": ["Income and Career", "Career and Interviews"]},
        ],
    }
    assert len(expected_set(case)) == 2
    assert expected_set({"expect_abstain": True, "expected_path": ["X"]}) == set()

    secondary = _res("financial", ["Income and Career", "Career and Interviews"])
    result = _res("mental", ["Computer Science", "Algorithms"], secondary=[secondary])
    assert predicted_set(result) == expected_set(case)
    assert predicted_set(_res("unclassified", [])) == set()


def test_evaluate_reports_set_scores_wrong_answers_confusion_and_ece():
    tree = SoulTreeView.load_default()
    cases = [
        {   # two-tag case, only the primary predicted: recall 1/2 here
            "id": "two", "title": "mock coding interview",
            "expected_category": "mental", "expected_path": ["Computer Science", "Algorithms"],
            "expected_paths": [
                {"category": "mental", "path": ["Computer Science", "Algorithms"]},
                {"category": "financial", "path": ["Income and Career", "Career and Interviews"]},
            ],
        },
        {"id": "right", "title": "pay rent", "expected_category": "financial", "expected_path": ["Bills and Obligations"]},
        {"id": "wrong", "title": "call sister", "expected_category": "social", "expected_path": ["Family"]},
        {"id": "abstain-ok", "title": "stuff", "expect_abstain": True},
        {"id": "abstain-missed", "title": "do the thing", "expect_abstain": True},
    ]
    clf = _Lookup({
        "mock coding interview": _res("mental", ["Computer Science", "Algorithms"], 0.8),
        "pay rent": _res("financial", ["Bills and Obligations"], 0.95),
        "call sister": _res("financial", ["Investing"], 0.7),
        "do the thing": _res("mental", ["Learning"], 0.6),
    })
    report = evaluate(clf, tree=tree, cases=cases)

    assert report["exact_path_accuracy"] == round(2 / 3, 4)
    # Missing the 2nd tag on the two-tag case MUST fail strict_exact_match (1/3, not 2/3!).
    assert report["strict_exact_match"] == round(1 / 3, 4)
    by_id = {c["id"]: c for c in report["cases"]}
    assert by_id["two"]["strict_exact_ok"] is False
    assert by_id["right"]["strict_exact_ok"] is True
    assert by_id["abstain-ok"]["strict_exact_ok"] is None
    assert report["abstention_accuracy"] == 0.5
    assert report["wrong_answer_rate"] == round(2 / 5, 4)  # the wrong root and the missed abstention
    # predicted: Algorithms, Bills and Obligations, Investing, Learning; expected: Algorithms, Career, Bills, Family
    assert report["path_precision"] == 0.5
    assert report["path_recall"] == 0.5
    assert report["root_confusion"]["social"] == {"financial": 1}
    assert report["root_confusion"]["unclassified"] == {"unclassified": 1, "mental": 1}
    assert report["answered_cases"] == 4
    assert 0.0 <= report["expected_calibration_error"] <= 1.0

    clf.answers["mock coding interview"].secondary = [_res("financial", ["Income and Career", "Career and Interviews"])]
    full_report = evaluate(clf, tree=tree, cases=cases)
    assert full_report["path_recall"] == 0.75
    assert full_report["strict_exact_match"] == round(2 / 3, 4)
    assert {c["id"]: c for c in full_report["cases"]}["two"]["strict_exact_ok"] is True

    # Spurious extra secondary tag on a single-path case MUST also fail strict_exact_match.
    clf.answers["pay rent"].secondary = [_res("mental", ["Writing"])]
    spurious_report = evaluate(clf, tree=tree, cases=cases)
    assert {c["id"]: c for c in spurious_report["cases"]}["right"]["strict_exact_ok"] is False
    assert spurious_report["strict_exact_match"] == round(1 / 3, 4)


def test_accepted_alternate_path_counts_as_a_set_match():
    tree = SoulTreeView.load_default()
    cases = [{
        "id": "kanji", "title": "kanji",
        "expected_category": "mental", "expected_path": ["Languages", "Japanese", "Kanji"],
        "accepted_paths": [["Languages", "Japanese"]],
    }]
    clf = _Lookup({"kanji": _res("mental", ["Languages", "Japanese"])})
    report = evaluate(clf, tree=tree, cases=cases)
    assert report["exact_path_accuracy"] == 1.0
    assert report["path_f1"] == 1.0


def test_expected_calibration_error():
    assert expected_calibration_error([]) is None
    assert expected_calibration_error([(1.0, True), (1.0, True)]) == 0.0
    assert expected_calibration_error([(0.9, False), (0.9, False)]) == 0.9


def test_real_benchmark_paths_all_exist_in_the_default_tree():
    tree = SoulTreeView.load_default()
    for bench_path in (DEFAULT_BENCHMARK_PATH, REAL_BENCHMARK_PATH):
        raw_text = bench_path.read_text(encoding="utf-8")
        assert "ventures" not in raw_text.lower(), f"Stale ventures reference in {bench_path}"
        cases = load_benchmark(bench_path)
        ids = [c["id"] for c in cases]
        assert len(ids) == len(set(ids)), f"Duplicate IDs in {bench_path}"
        missing = []
        for case in cases:
            for category, path in expected_set(case):
                if tree.find_by_path(category, list(path)) is None:
                    missing.append((case["id"], category, path))
        assert not missing, f"Missing paths in {bench_path}: {missing}"

    real_cases = load_benchmark(REAL_BENCHMARK_PATH)
    assert 160 <= len(real_cases) <= 200
    assert sum(1 for c in real_cases if c.get("expect_abstain")) >= 10
    assert sum(1 for c in real_cases if len(expected_set(c)) > 1) >= 8

    # Valid stratified dev_cal / holdout splits
    splits = [c.get("split") for c in real_cases]
    assert all(s in {"dev_cal", "holdout"} for s in splits)
    dev_ratio = splits.count("dev_cal") / len(splits)
    assert 0.45 <= dev_ratio <= 0.55

    # Mathematics coverage (both tasks and exam/problem style)
    math_cases = [
        c for c in real_cases
        if any(cat == "mental" and path and path[0] == "Mathematics" for cat, path in expected_set(c))
    ]
    assert len(math_cases) >= 15
    assert any(c.get("style") == "exam" for c in math_cases)


def test_real_benchmark_titles_do_not_copy_tree_examples():
    tree = SoulTreeView.load_default()
    examples = set()
    for category in tree.roots:
        for node in tree.descendants_of(category):
            examples.update(e.strip().lower() for e in node.examples)
    # The owner's own captured tasks may match an example; everything else must be new phrasing.
    copied = [c["id"] for c in load_benchmark(REAL_BENCHMARK_PATH)
              if c["title"].strip().lower() in examples and not c["id"].startswith("real-")]
    assert not copied, copied


def test_seed_cases_from_tasks_marks_manual_tags_gold_and_dedupes():
    tasks = [
        {"id": 1, "title": "Learn the hiragana alphabet", "description": None, "category": "mental",
         "classification": None, "tags": []},
        {"id": 2, "title": "Learn the hiragana alphabet", "description": None, "category": "mental",
         "classification": None, "tags": []},
        {"id": 3, "title": "pay rent", "description": "", "category": "financial",
         "classification": {"method": "manual", "path": ["Bills"], "assigned_category": "financial"},
         "tags": [{"id": 9, "name": "Bills", "category": "financial", "parent_tag_id": None}]},
        {"id": 4, "title": "cook curry", "description": "from a recipe", "category": "physical",
         "classification": {"method": "pending", "path": []}, "tags": []},
        {"id": 5, "title": "lift", "description": "", "category": "physical",
         "classification": {"method": "manual"},
         "tags": [{"id": 7, "name": "Squats", "category": "physical", "parent_tag_id": 3}]},
    ]
    cases = seed_cases_from_tasks(tasks)
    by_id = {c["id"]: c for c in cases}
    assert set(by_id) == {"task-1", "task-3", "task-4", "task-5"}
    assert by_id["task-3"]["expected_paths"] == [{"category": "financial", "path": ["Bills"]}]
    assert by_id["task-4"]["needs_label"] is True and by_id["task-4"]["current_method"] == "pending"
    # A manual tag known only by name (no full path) is not gold.
    assert by_id["task-5"]["needs_label"] is True
    assert by_id["task-5"]["current_paths"][0]["partial"] is True


def test_cli_eval_real_and_seed_benchmark(tmp_path: Path):
    script = REPO_ROOT / "scripts" / "atma-classify"
    env = dict(os.environ, OMNI_PYTHON=sys.executable)
    out = subprocess.run([str(script), "eval", "--benchmark", "real", "--json"],
                         capture_output=True, text=True, check=True, env=env)
    report = json.loads(out.stdout)
    assert report["total_cases"] >= 100
    for key in ("wrong_answer_rate", "path_f1", "expected_calibration_error", "root_confusion"):
        assert key in report

    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([{"id": 1, "title": "pay rent", "classification": None, "tags": []}]))
    dest = tmp_path / "bench.json"
    subprocess.run([str(script), "seed-benchmark", "--tasks-json", str(tasks), "--out", str(dest)],
                   capture_output=True, text=True, check=True, env=env)
    seeded = json.loads(dest.read_text())
    assert seeded["cases"][0]["needs_label"] is True

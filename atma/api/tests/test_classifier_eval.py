"""Tests for the classifier eval metrics, the real-phrasing benchmark and benchmark seeding (OMNI-31),
plus graded closeness, ranking metrics, the curated benchmark and live seeding (OMNI-60)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from utils.classifiers import SoulTreeView
from utils.classifiers.base import ClassificationResult, DrillStep
from utils.classifiers.eval import (
    ABSTAIN_CREDIT,
    CURATED_BENCHMARK_PATH,
    DEFAULT_BENCHMARK_PATH,
    FALSE_ANSWER_PENALTY,
    REAL_BENCHMARK_PATH,
    evaluate,
    expected_calibration_error,
    expected_set,
    gold_slots,
    load_benchmark,
    load_benchmarks,
    node_closeness,
    path_closeness,
    predicted_set,
    ranked_candidates,
    ranking_metrics,
    seed_cases_from_tasks,
    seed_curated_from_live,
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
    assert len(real_cases) >= 256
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
    for key in ("wrong_answer_rate", "path_f1", "expected_calibration_error", "root_confusion",
                "graded_score", "recall_at_3", "mrr", "ndcg_at_5"):
        assert key in report

    out = subprocess.run([str(script), "eval", "--benchmark", "curated"],
                         capture_output=True, text=True, check=True, env=env)
    assert "Graded Score:" in out.stdout and "MRR" in out.stdout

    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([{"id": 1, "title": "pay rent", "classification": None, "tags": []}]))
    dest = tmp_path / "bench.json"
    subprocess.run([str(script), "seed-benchmark", "--tasks-json", str(tasks), "--out", str(dest)],
                   capture_output=True, text=True, check=True, env=env)
    seeded = json.loads(dest.read_text())
    assert seeded["cases"][0]["needs_label"] is True

    curated = tmp_path / "curated.json"
    curated.write_text(json.dumps({"version": 1, "cases": []}))
    feedback = tmp_path / "feedback.json"
    feedback.write_text(json.dumps([{"id": 1, "task_id": 3, "title": "Squat 5x5", "description": "",
                                     "created_at": "2026-11-01", "corrected_category": "physical",
                                     "corrected_paths": [{"category": "physical", "path": ["Strength Training", "Squats"]}]}]))
    dry = subprocess.run([str(script), "seed-curated", "--feedback", str(feedback), "--into", str(curated),
                          "--dry-run", "--json"], capture_output=True, text=True, check=True, env=env)
    assert json.loads(dry.stdout)["stats"]["added"] == 1
    assert json.loads(curated.read_text())["cases"] == []
    subprocess.run([str(script), "seed-curated", "--feedback", str(feedback), "--into", str(curated)],
                   capture_output=True, text=True, check=True, env=env)
    assert [c["split"] for c in json.loads(curated.read_text())["cases"]] == ["holdout"]


# --- OMNI-60: graded closeness, ranking metrics, curated benchmark, live seeding -------------------

HIKING = ("physical", ("Movement", "Hiking"))


def test_closeness_orders_outcomes_from_exact_to_answering_an_abstain_case():
    slots = [{HIKING}]

    def score(pred):
        return path_closeness({pred} if pred else set(), slots, expect_abstain=False)

    exact = score(HIKING)
    ancestor = score(("physical", ("Movement",)))
    sibling = score(("physical", ("Movement", "Walking")))
    other_branch = score(("physical", ("Endurance", "Running")))
    abstained = score(None)
    wrong_root = score(("mental", ("Music",)))
    false_answer = path_closeness({HIKING}, [], expect_abstain=True)
    assert exact == 1.0
    assert exact > ancestor > sibling > other_branch > abstained > wrong_root > false_answer
    assert abstained == ABSTAIN_CREDIT and wrong_root == 0.0 and false_answer == FALSE_ANSWER_PENALTY
    assert path_closeness(set(), [], expect_abstain=True) == 1.0
    assert node_closeness(("physical", ("Movement", "Hiking")), ("physical", ("Movement",))) < ancestor


def test_closeness_credits_accepted_paths_and_penalizes_extra_tags():
    case = {"expected_category": "financial", "expected_path": ["Debt and Credit", "Debt Payoff"],
            "accepted_paths": [["Bills and Obligations"]]}
    slots = gold_slots(case)
    assert slots == [{("financial", ("Debt and Credit", "Debt Payoff")), ("financial", ("Bills and Obligations",))}]
    assert path_closeness({("financial", ("Bills and Obligations",))}, slots, expect_abstain=False) == 1.0
    with_junk = path_closeness({("financial", ("Bills and Obligations",)), ("mental", ("Music",))}, slots,
                               expect_abstain=False)
    assert 0.0 < with_junk < 1.0

    two = {"expected_category": "mental", "expected_path": ["Computer Science", "Algorithms"],
           "expected_paths": [{"category": "mental", "path": ["Computer Science", "Algorithms"]},
                              {"category": "financial", "path": ["Income and Career", "Career and Interviews"]}]}
    half = path_closeness({("mental", ("Computer Science", "Algorithms"))}, gold_slots(two), expect_abstain=False)
    assert 0.5 < half < 1.0


def _node_id(tree: SoulTreeView, category: str, path: list[str]) -> str:
    node = tree.find_by_path(category, path)
    assert node is not None, (category, path)
    return node.id


def test_ranking_metrics_read_the_trace_ranking():
    tree = SoulTreeView.load_default()
    walking = _node_id(tree, "physical", ["Movement", "Walking"])
    running = _node_id(tree, "physical", ["Endurance", "Running"])
    hiking = _node_id(tree, "physical", ["Movement", "Hiking"])
    result = ClassificationResult(
        category="physical", path=["Movement", "Walking"], node_id=walking, confidence=0.7, method="stub",
        trace=[DrillStep(level=1, scope="flat_multilabel", candidates_count=3, chosen=walking, score=0.7,
                         scores={walking: 0.7, running: 0.5, hiking: 0.4, "abstain": 0.1})],
    )
    ranked, source = ranked_candidates(result, tree)
    assert source == "global"
    assert ranked[:3] == [("physical", ("Movement", "Walking")), ("physical", ("Endurance", "Running")), HIKING]
    metrics = ranking_metrics(ranked, [{HIKING}])
    assert metrics["recall_at_1"] == 0.0 and metrics["recall_at_3"] == 1.0
    assert metrics["rank_of_gold"] == 3 and metrics["reciprocal_rank"] == round(1 / 3, 4)
    assert metrics["ndcg_at_5"] == 0.5  # 1/log2(4) over an ideal of 1

    abstained = ClassificationResult(
        category="unclassified", path=[], node_id=None, confidence=0.3, method="needs_context",
        trace=[DrillStep(level=1, scope="movement", candidates_count=2, chosen=None, score=0.3,
                         scores={hiking: 0.6, walking: 0.3})],
    )
    ranked, source = ranked_candidates(abstained, tree)
    assert source == "tree_walk" and ranked[0] == HIKING
    assert ranking_metrics(ranked, [{HIKING}])["reciprocal_rank"] == 1.0
    assert ranking_metrics(ranked, []) == {}


def test_evaluate_reports_graded_and_ranking_summary():
    tree = SoulTreeView.load_default()
    cases = [
        {"id": "a", "title": "hike", "expected_category": "physical", "expected_path": ["Movement", "Hiking"]},
        {"id": "b", "title": "walk", "expected_category": "physical", "expected_path": ["Movement", "Hiking"]},
        {"id": "c", "title": "vague", "expect_abstain": True},
    ]
    clf = _Lookup({"hike": _res("physical", ["Movement", "Hiking"]),
                   "walk": _res("physical", ["Movement", "Walking"]),
                   "vague": _res("physical", ["Movement", "Hiking"])})
    report = evaluate(clf, tree=tree, cases=cases)
    by_id = {c["id"]: c for c in report["cases"]}
    assert by_id["a"]["closeness"] == 1.0 and by_id["a"]["rank_of_gold"] == 1
    assert 0.0 < by_id["b"]["closeness"] < 1.0 and by_id["b"]["rank_of_gold"] is None
    assert by_id["c"]["closeness"] == FALSE_ANSWER_PENALTY and "rank_of_gold" not in by_id["c"]
    assert report["graded_score"] == round((1.0 + by_id["b"]["closeness"] + FALSE_ANSWER_PENALTY) / 3, 4)
    assert report["recall_at_1"] == 0.5 and report["mrr"] == 0.5 and report["ranked_cases"] == 2
    assert report["ranking_sources"] == {"returned": 2}


def test_curated_benchmark_is_valid_stratified_and_new():
    tree = SoulTreeView.load_default()
    cases = load_benchmark(CURATED_BENCHMARK_PATH)
    assert len(cases) >= 50
    assert {c["split"] for c in cases} == {"dev_cal", "holdout"}
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        for slot in gold_slots(case):
            for category, path in slot:
                assert tree.find_by_path(category, list(path)) is not None, (case["id"], category, path)
    abstain = [c for c in cases if c.get("expect_abstain")]
    assert len(abstain) >= 5
    by_title = {c["title"]: c for c in cases}
    assert by_title["Scale a part of the Appalachian Mountains"]["expected_path"] == ["Movement", "Hiking"]
    assert by_title["Get a pump in"]["expected_path"] == ["Strength Training"]
    assert by_title["Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky"]["expected_path"] == [
        "Reading and Research"]
    assert by_title["Pay rent?"]["expected_category"] == "financial"
    assert all(c["split"] == "holdout" for c in cases if c["id"].startswith("hard-"))

    examples = set()
    for category in tree.roots:
        for node in tree.descendants_of(category):
            examples.update(e.strip().lower() for e in node.examples)
    real_titles = {c["title"].strip().lower() for c in load_benchmark(REAL_BENCHMARK_PATH)}
    curated_only = [c for c in cases if not c["id"].startswith("live-")]
    assert not [c["id"] for c in curated_only if c["title"].strip().lower() in examples]
    assert not [c["id"] for c in cases if c["title"].strip().lower() in real_titles]
    assert len(load_benchmarks("curated,real")) == len(cases) + len(load_benchmark(REAL_BENCHMARK_PATH))


def test_seed_curated_from_live_dedupes_and_targets_holdout():
    feedback = [
        {"id": 1, "task_id": 7, "title": "Hike Bear Mountain", "description": "", "created_at": "2026-11-01",
         "corrected_category": "physical", "corrected_paths": [{"category": "physical", "path": ["Endurance"]}]},
        {"id": 2, "task_id": 7, "title": "Hike Bear Mountain", "description": "", "created_at": "2026-11-02",
         "corrected_category": "physical", "corrected_paths": [{"category": "physical", "path": ["Movement", "Hiking"]}]},
        {"id": 3, "task_id": 8, "title": "pay december rent", "description": "", "created_at": "2026-11-03",
         "corrected_category": "financial", "corrected_paths": [{"category": "financial", "path": ["Bills and Obligations"]}]},
        {"id": 4, "task_id": 9, "title": "groceries", "description": "", "created_at": "2026-11-03",
         "corrected_category": "physical", "corrected_paths": []},
    ]
    tasks = [
        {"id": 7, "title": "hike  bear mountain", "classification": {"method": "manual", "paths": [
            {"category": "physical", "path": ["Movement", "Hiking"]}]}, "tags": []},
        {"id": 10, "title": "Bench 3x5", "classification": {"method": "manual", "paths": [
            {"category": "physical", "path": ["Strength Training", "Bench Press"]}]}, "tags": []},
        {"id": 11, "title": "random", "classification": {"method": "local", "paths": []}, "tags": []},
    ]
    added, stats = seed_curated_from_live(feedback, tasks, existing=load_benchmark(REAL_BENCHMARK_PATH))
    titles = {c["title"]: c for c in added}
    assert set(titles) == {"Hike Bear Mountain", "Bench 3x5"}
    assert titles["Hike Bear Mountain"]["expected_path"] == ["Movement", "Hiking"]  # latest feedback wins
    assert all(c["split"] == "holdout" and c["id"].startswith("live-") for c in added)
    assert titles["Hike Bear Mountain"]["source"] == "live-feedback"
    assert titles["Bench 3x5"]["source"] == "live-manual-tag"
    assert stats["duplicate"] == 2 and stats["unlabeled"] == 2 and stats["added"] == 2

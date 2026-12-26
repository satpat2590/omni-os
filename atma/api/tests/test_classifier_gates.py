"""Trained-node release gates, trained snapshots, and backend names."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import replace
from pathlib import Path
from typing import Sequence

import pytest

from utils.classifiers.base import ClassificationResult, SoulTreeView, TreeNode
from utils.classifiers.runtime import HostedClassifierClient


def _build_tree() -> SoulTreeView:
    nodes = [
        TreeNode("physical/movement", "Movement", "physical", None, ("Movement",), "General movement."),
        TreeNode("physical/movement/walking", "Walking", "physical", "physical/movement", ("Movement", "Walking"), "Walking."),
        TreeNode("physical/movement/hiking", "Hiking", "physical", "physical/movement", ("Movement", "Hiking"), "Trail hiking."),
        TreeNode("mental/cs", "Computer Science", "mental", None, ("Computer Science",), "Software engineering."),
        TreeNode("mental/cs/python", "Python", "mental", "mental/cs", ("Computer Science", "Python"), "Python code."),
        TreeNode("mental/cs/databases", "Databases", "mental", "mental/cs", ("Computer Science", "Databases"), "SQL & Postgres."),
        TreeNode("financial/investing", "Investing", "financial", None, ("Investing",), "Investments."),
    ]
    return SoulTreeView(name="gate-test-tree", roots=("physical", "mental", "financial"), nodes=nodes)


class _ScriptedClassifier:
    def __init__(self, name: str, answers: dict[str, ClassificationResult]) -> None:
        self.name = name
        self._answers = answers

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        return self._answers[title]


def test_get_classifier_and_router_resolve_backend_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify base.get_classifier and ATMA_CLASSIFIER_BACKEND resolve the optional backends."""
    from utils import router
    from utils.classifiers.base import get_classifier, list_classifiers
    from utils.classifiers.flat_discriminative import (
        ModernDiscriminativeClassifier,
        ONNXFlatMultiLabelClassifier,
    )

    available = list_classifiers()
    for name in ("onnx_flat", "modern_discriminative", "flat_fusion", "hosted"):
        assert name in available

    assert isinstance(get_classifier("onnx_flat"), ONNXFlatMultiLabelClassifier)
    assert isinstance(get_classifier("onnx-flat"), ONNXFlatMultiLabelClassifier)
    assert isinstance(get_classifier("modern_discriminative"), ModernDiscriminativeClassifier)
    assert isinstance(get_classifier("hosted"), HostedClassifierClient)

    # Verify ATMA_CLASSIFIER_BACKEND + ATMA_CLASSIFIER_NLP_DIR work cleanly in router._load()
    try:
        monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", str(tmp_path))
        for backend_name, expected_cls in (
            ("onnx_flat", ONNXFlatMultiLabelClassifier),
            ("modern_discriminative", ModernDiscriminativeClassifier),
            ("hosted", HostedClassifierClient),
        ):
            monkeypatch.setenv("ATMA_CLASSIFIER_BACKEND", backend_name)
            router.reset()
            clf, _ = router._load()
            assert isinstance(clf, expected_cls)
            if backend_name == "onnx_flat":
                assert clf.nlp_dir == tmp_path
    finally:
        router.reset()


def test_live_backend_real_benchmark_coverage():
    from utils import router
    from utils.classifiers.base import get_classifier
    from utils.classifiers.eval import (
        check_expansion_regression_gate,
        evaluate_trained_split,
        format_trained_split_summary,
        load_benchmark,
        load_latest_trained_snapshot,
        trained_node_ids_from_snapshot,
    )

    nlp = Path(os.environ.get("ATMA_TEST_NLP_DIR", ""))
    if not (nlp / "encoder.onnx").is_file():
        pytest.skip("Local ONNX NLP assets not installed")

    tree = SoulTreeView.load_default()
    cases = load_benchmark("real")
    trained_snapshot = load_latest_trained_snapshot(nlp_dir=nlp)
    trained_node_ids = trained_node_ids_from_snapshot(trained_snapshot)

    split_report = evaluate_trained_split(
        get_classifier(router.DEFAULT_BACKEND, nlp_dir=nlp),
        cases=cases,
        trained_node_ids=trained_node_ids,
        tree=tree,
        snapshot_tag=str(trained_snapshot.get("tag") or "unknown"),
    )
    summary = format_trained_split_summary(split_report)
    logging.getLogger(__name__).info("\n%s", summary)
    print(summary)

    assert split_report["trained_case_count"] + split_report["untrained_case_count"] == len(cases)
    assert split_report["trained_case_count"] > 0
    failures = check_expansion_regression_gate(
        split_report,
        max_wrong_answer_rate=0.07,
        min_answered_ratio=0.90,
        min_answered_cases=230,
    )
    assert not failures, "\n".join(failures) + "\n" + summary


def test_trained_snapshot_resolution_prefers_marked_trained_and_manifest_hash(tmp_path: Path) -> None:
    from utils.classifiers.eval import load_latest_trained_snapshot, trained_node_ids_from_snapshot

    snap_dir = tmp_path / "snapshots"
    snap_dir.mkdir()

    def _write_snap(
        filename: str,
        *,
        tag: str,
        created_at: str,
        structure_hash: str,
        node_ids: Sequence[str],
        marked_trained: bool,
    ) -> None:
        payload = {
            "schema_version": 1,
            "tag": tag,
            "created_at": created_at,
            "structure_hash": structure_hash,
            "trained_manifest": (
                {"marked_trained": True, "tree_hash": structure_hash, "created_at": created_at}
                if marked_trained
                else None
            ),
            "nodes": {nid: {"id": nid} for nid in node_ids},
        }
        (snap_dir / filename).write_text(json.dumps(payload), encoding="utf-8")

    # No trained snapshots yet -> FileNotFoundError
    _write_snap(
        "v2-baseline.json",
        tag="v2-baseline",
        created_at="2026-11-29T00:00:00+00:00",
        structure_hash="hash-base",
        node_ids=("mental/cs/python",),
        marked_trained=False,
    )
    with pytest.raises(FileNotFoundError, match="No trained Soul Tree snapshot"):
        load_latest_trained_snapshot(snap_dir)

    # Trained wave1 + newer untrained wave2 pointed to by latest.json -> must still pick wave1!
    _write_snap(
        "wave1-stem.json",
        tag="wave1-stem",
        created_at="2026-11-29T02:00:00+00:00",
        structure_hash="hash-wave1",
        node_ids=("mental/cs/python", "mental/cs/databases"),
        marked_trained=True,
    )
    _write_snap(
        "v2-wave2.json",
        tag="v2-wave2",
        created_at="2026-11-30T16:00:00+00:00",
        structure_hash="hash-wave2",
        node_ids=("mental/cs/python", "mental/cs/databases", "financial/investing"),
        marked_trained=False,
    )
    (snap_dir / "latest.json").write_text(json.dumps({"snapshot": "v2-wave2.json"}), encoding="utf-8")

    chosen = load_latest_trained_snapshot(snap_dir)
    assert chosen["tag"] == "wave1-stem"
    assert trained_node_ids_from_snapshot(chosen) == frozenset({"mental/cs/python", "mental/cs/databases"})

    # A newer trained snapshot supersedes wave1 by default
    _write_snap(
        "wave3-trained.json",
        tag="wave3-trained",
        created_at="2026-12-05T10:00:00+00:00",
        structure_hash="hash-wave3",
        node_ids=("mental/cs/python", "mental/cs/databases", "financial/investing"),
        marked_trained=True,
    )
    assert load_latest_trained_snapshot(snap_dir)["tag"] == "wave3-trained"

    # When nlp_dir carries a manifest.json whose tree_hash matches an earlier snapshot, match that snapshot
    nlp_dir = tmp_path / "nlp"
    nlp_dir.mkdir()
    (nlp_dir / "manifest.json").write_text(json.dumps({"tree_hash": "hash-wave1"}), encoding="utf-8")
    assert load_latest_trained_snapshot(snap_dir, nlp_dir=nlp_dir)["tag"] == "wave1-stem"


def test_expansion_regression_gate_splits_trained_and_untrained_cases() -> None:
    from utils.classifiers.eval import (
        check_expansion_regression_gate,
        evaluate_trained_split,
        format_trained_split_summary,
        load_benchmark,
        load_latest_trained_snapshot,
        split_cases_by_trained_nodes,
        trained_node_ids_from_snapshot,
    )

    tree = _build_tree()
    # Pretend the model was trained on movement/walking + cs/python + cs/databases,
    # while movement/hiking and financial/investing are newly expanded untrained nodes.
    trained_ids = frozenset({"physical/movement/walking", "mental/cs/python", "mental/cs/databases"})

    # Build 15 trained cases (13 single-tag, 1 multi-tag all-trained, 1 expected abstain)
    # plus 4 untrained cases (3 single-tag new nodes + 1 multi-tag touching a new node).
    trained_spec = [
        {
            "id": f"tr-py-{i}",
            "title": f"Python task {i}",
            "expected_category": "mental",
            "expected_path": ["Computer Science", "Python"],
            "expect_abstain": False,
        }
        for i in range(13)
    ] + [
        {
            "id": "tr-multi",
            "title": "Python and SQL task",
            "expected_paths": [
                {"category": "mental", "path": ["Computer Science", "Python"]},
                {"category": "mental", "path": ["Computer Science", "Databases"]},
            ],
            "expect_abstain": False,
        },
        {
            "id": "tr-abstain",
            "title": "Vague errand",
            "expect_abstain": True,
        },
    ]
    untrained_spec = [
        {
            "id": "un-hike-1",
            "title": "Trail hike 1",
            "expected_category": "physical",
            "expected_path": ["Movement", "Hiking"],
            "expect_abstain": False,
        },
        {
            "id": "un-hike-2",
            "title": "Trail hike 2",
            "expected_category": "physical",
            "expected_path": ["Movement", "Hiking"],
            "expect_abstain": False,
        },
        {
            "id": "un-inv-1",
            "title": "Rebalance index fund",
            "expected_category": "financial",
            "expected_path": ["Investing"],
            "expect_abstain": False,
        },
        {
            "id": "un-multi",
            "title": "Python ETF backtest",
            "expected_paths": [
                {"category": "mental", "path": ["Computer Science", "Python"]},
                {"category": "financial", "path": ["Investing"]},
            ],
            "expect_abstain": False,
        },
    ]
    all_cases = trained_spec + untrained_spec

    got_trained, got_untrained = split_cases_by_trained_nodes(all_cases, trained_ids, tree=tree)
    assert [c["id"] for c in got_trained] == [c["id"] for c in trained_spec]
    assert [c["id"] for c in got_untrained] == [c["id"] for c in untrained_spec]

    py_ok = ClassificationResult("mental", ["Computer Science", "Python"], "mental/cs/python", 0.92, "flat_fusion")
    db_ok = ClassificationResult("mental", ["Computer Science", "Databases"], "mental/cs/databases", 0.90, "flat_fusion")
    walk_wrong = ClassificationResult("physical", ["Movement", "Walking"], "physical/movement/walking", 0.88, "flat_fusion")
    abstain_ok = ClassificationResult("unclassified", [], None, 0.90, "needs_context", abstain_reason="vague")

    # 1. Untrained-node misses (100% wrong on untrained!) must NOT fail the expansion regression gate
    #    when trained-node cases stay within the 7% wrong-answer budget (1/15 = 6.67% <= 7%).
    answers_pass = {f"Python task {i}": py_ok for i in range(13)}
    answers_pass["Python task 0"] = walk_wrong  # 1/15 = 6.67% wrong on trained (within 7% budget)
    answers_pass["Python and SQL task"] = replace(py_ok, secondary=(db_ok,))
    answers_pass["Vague errand"] = abstain_ok
    answers_pass["Trail hike 1"] = walk_wrong  # wrong on untrained
    answers_pass["Trail hike 2"] = abstain_ok  # abstained on untrained
    answers_pass["Rebalance index fund"] = walk_wrong  # wrong on untrained
    answers_pass["Python ETF backtest"] = walk_wrong  # wrong on untrained

    report_pass = evaluate_trained_split(
        _ScriptedClassifier("expansion-ok", answers_pass),
        cases=all_cases,
        trained_node_ids=trained_ids,
        tree=tree,
        snapshot_tag="test-trained",
    )
    assert report_pass["trained_case_count"] == 15
    assert report_pass["untrained_case_count"] == 4
    assert report_pass["trained"]["wrong_answer_rate"] == pytest.approx(1 / 15, abs=1e-4)
    assert report_pass["untrained"]["wrong_answer_rate"] == pytest.approx(3 / 4, abs=1e-4)
    assert report_pass["untrained_coverage"] == pytest.approx(3 / 4, abs=1e-4)
    assert check_expansion_regression_gate(
        report_pass,
        max_wrong_answer_rate=0.07,
        min_answered_ratio=0.90,
    ) == []
    summary = format_trained_split_summary(report_pass)
    assert "Trained (gated):" in summary
    assert "Untrained (report-only):" in summary
    assert "cases=4" in summary

    # 2. A trained-node regression above 7% (2/15 = 13.33%) MUST fail the gate!
    answers_fail_trained = dict(answers_pass)
    answers_fail_trained["Python task 1"] = walk_wrong
    report_fail_trained = evaluate_trained_split(
        _ScriptedClassifier("trained-regressed", answers_fail_trained),
        cases=all_cases,
        trained_node_ids=trained_ids,
        tree=tree,
        snapshot_tag="test-trained",
    )
    failures_trained = check_expansion_regression_gate(
        report_fail_trained,
        max_wrong_answer_rate=0.07,
        min_answered_ratio=0.90,
    )
    assert any("wrong_answer_rate" in msg for msg in failures_trained)

    # 3. An abstain false positive on an expected abstain case also counts in the trained gate!
    answers_fail_abstain = dict(answers_pass)
    answers_fail_abstain["Vague errand"] = walk_wrong  # pushes trained wrong answers to 2/15 = 13.33%
    report_fail_abstain = evaluate_trained_split(
        _ScriptedClassifier("abstain-regressed", answers_fail_abstain),
        cases=all_cases,
        trained_node_ids=trained_ids,
        tree=tree,
        snapshot_tag="test-trained",
    )
    failures_abstain = check_expansion_regression_gate(
        report_fail_abstain,
        max_wrong_answer_rate=0.07,
        min_answered_ratio=0.90,
    )
    assert any("wrong_answer_rate" in msg for msg in failures_abstain)

    # 4. When every node is trained (e.g., immediately after a Tier 2 retrain), untrained slice is empty cleanly
    all_node_ids = {n.id for n in tree.nodes}
    report_post_retrain = evaluate_trained_split(
        _ScriptedClassifier("post-retrain", {c["title"]: py_ok for c in trained_spec[:14]} | {"Vague errand": abstain_ok}),
        cases=trained_spec,
        trained_node_ids=all_node_ids,
        tree=tree,
        snapshot_tag="post-retrain",
    )
    assert report_post_retrain["untrained_case_count"] == 0
    assert report_post_retrain["untrained_coverage"] is None
    assert "cases=0" in format_trained_split_summary(report_post_retrain)

    # 5. Real repository trained snapshot resolves cleanly and partitions benchmark_real.json
    repo_snap = load_latest_trained_snapshot()
    assert repo_snap["trained_manifest"]["marked_trained"] is True
    repo_trained_ids = trained_node_ids_from_snapshot(repo_snap)
    assert len(repo_trained_ids) > 0
    real_cases = load_benchmark("real")
    real_trained, real_untrained = split_cases_by_trained_nodes(real_cases, repo_trained_ids)
    assert len(real_trained) > 0
    assert len(real_trained) + len(real_untrained) == len(real_cases)


def test_expansion_only_projects_new_nodes_to_their_nearest_trained_ancestor():
    from utils.classifiers.eval import check_expansion_regression_gate, evaluate_trained_split

    base = _build_tree()
    trail = TreeNode("trail", "Trail", "physical", "physical/movement/hiking",
                     ("Movement", "Hiking", "Trail"), "Trail routes.")
    tree = SoulTreeView(name="expanded", roots=base.roots, nodes=[*base.nodes, trail])
    movement, hiking, walking = "physical/movement", "physical/movement/hiking", "physical/movement/walking"
    answer = ClassificationResult("physical", list(trail.path), trail.id, 0.95, "flat_fusion")
    case = {"title": "Trail outing", "expected_category": "physical", "expected_path": ["Movement"]}

    def score(expected=case, result=answer, trained=(movement, walking)):
        return evaluate_trained_split(
            _ScriptedClassifier("expansion", {expected["title"]: result}),
            cases=[expected], trained_node_ids=trained, tree=tree,
        )

    report = score()
    assert report["trained"]["exact_path_accuracy"] == 0
    assert report["trained"]["wrong_answer_rate"] == 1
    assert report["trained"]["cases"][0]["predicted_node_id"] == "trail"
    assert report["trained"]["cases"][0]["trained_ancestor"] == movement
    assert report["new_descendant_answers"] == 1
    assert report["regression_wrong_answer_rate"] == 0
    assert not check_expansion_regression_gate(report)

    # A known sub-branch cannot hide behind a broader parent, even after another expansion.
    for ids in ((movement, hiking), (movement, hiking, trail.id)):
        assert check_expansion_regression_gate(score(trained=ids))
    assert check_expansion_regression_gate(score({**case, "expected_path": ["Movement", "Walking"]}))
    assert check_expansion_regression_gate(score({"title": "Declined", "expect_abstain": True}))
    assert check_expansion_regression_gate(score(result=replace(answer, node_id="unknown")))
    assert check_expansion_regression_gate(score(result=replace(answer, category="mental")))
    assert check_expansion_regression_gate(score(result=replace(answer, path=["Movement", "Invented"])))
    assert not check_expansion_regression_gate(score({
        **case, "expected_path": ["Movement", "Walking"], "accepted_paths": [["Movement"]],
    }))
    assert not check_expansion_regression_gate(score({
        "title": "Two activities", "expected_paths": [
            {"category": "mental", "path": ["Computer Science"]},
            {"category": "physical", "path": ["Movement"]},
        ],
    }, trained=(movement, "mental/cs")))


def test_expansion_gate_reports_staleness_and_enforces_optional_guardrails() -> None:
    from utils.classifiers.eval import (
        check_expansion_regression_gate,
        evaluate_trained_split,
        format_trained_split_summary,
    )

    tree = _build_tree()
    trained = frozenset({"physical/movement/walking"})
    cases = [
        {"title": "Walk outside", "expected_category": "physical", "expected_path": ["Movement", "Walking"]},
        {"title": "Hike mountain", "expected_category": "physical", "expected_path": ["Movement", "Hiking"]},
    ]
    clf = _ScriptedClassifier("stub", {
        "Walk outside": ClassificationResult("physical", ["Movement", "Walking"], "physical/movement/walking", 0.9, "flat_fusion"),
        "Hike mountain": ClassificationResult("mental", ["Computer Science", "Python"], "mental/cs/python", 0.9, "flat_fusion"),
    })
    rep = evaluate_trained_split(clf, cases=cases, trained_node_ids=trained, tree=tree, snapshot_tag="snap-1")
    assert rep["tree_node_count"] == tree.total_nodes
    assert rep["untrained_node_count"] == tree.total_nodes - 1
    assert rep["untrained_node_ratio"] > 0.5
    assert "untrained_nodes=" in format_trained_split_summary(rep)

    # Default mode remains report-only on untrained nodes.
    assert check_expansion_regression_gate(rep) == []
    # Optional OMNI-226 guardrails signal end of expansion mode.
    node_fails = check_expansion_regression_gate(rep, max_untrained_node_ratio=0.10)
    assert any("untrained_node_ratio" in msg for msg in node_fails)
    wrong_fails = check_expansion_regression_gate(rep, max_untrained_wrong_answer_rate=0.20)
    assert any("Untrained-node wrong_answer_rate" in msg for msg in wrong_fails)

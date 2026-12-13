"""Deterministic unit tests for dual_system.py and bakeoff.py."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import pytest

from utils.classifiers.backends import DecisionModelScorer, LLMBranchScorer
from utils.classifiers.bakeoff import (
    BakeoffContender,
    filter_cases_by_split,
    main as bakeoff_cli_main,
    render_markdown_table,
    run_bakeoff,
)
from utils.classifiers.base import ClassificationResult, SoulTreeView, TreeNode
from utils.classifiers.calibration import Calibration
from utils.classifiers.dual_system import (
    DualSystemClassifier,
    DualSystemPolicy,
    System2Decision,
    top_candidates_from_result,
)
from utils.classifiers.flat_discriminative import NodeScoringResult, enforce_hierarchy_coherence
from utils.classifiers.hierarchical import HierarchicalClassifier
from utils.classifiers.memory import DynamicKNNMemory, HashingTextEncoder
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
    return SoulTreeView(name="dual-test-tree", roots=("physical", "mental", "financial"), nodes=nodes)


class _StubSystem1:
    """Deterministic System-1 stub returning exact configured node probabilities."""

    name = "stub-s1"

    def __init__(
        self,
        scores: Mapping[str, float],
        *,
        abstain_score: float = 0.0,
        abstain_reason: str | None = None,
    ) -> None:
        self._scores = dict(scores)
        self._abstain_score = abstain_score
        self._abstain_reason = abstain_reason

    def score_nodes(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> NodeScoringResult:
        tree = tree or _build_tree()
        raw = {n.id: float(self._scores.get(n.id, 0.0)) for n in tree.nodes}
        return NodeScoringResult(
            raw_scores=raw,
            coherent_scores=enforce_hierarchy_coherence(raw, tree),
            abstain_score=self._abstain_score,
            abstain_reason=self._abstain_reason,
            candidates_evaluated=len(tree.nodes),
            method="flat:stub",
        )

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# dual_system.py tests
# ---------------------------------------------------------------------------


def test_dual_system_auto_tag_single_and_multilabel() -> None:
    tree = _build_tree()
    s1 = _StubSystem1({"mental/cs/python": 0.91, "financial/investing": 0.74})
    dual = DualSystemClassifier(system1=s1)
    res = dual.classify("Build Python ETF backtester", tree=tree)
    assert res.method == "dual:system1"
    assert res.node_id == "mental/cs/python"
    assert len(res.secondary) == 1
    assert res.secondary[0].node_id == "financial/investing"


def test_dual_system_knn_personal_memory_override_without_retraining() -> None:
    tree = _build_tree()
    # System 1 is uncertain and leans wrong
    s1 = _StubSystem1({"physical/movement/walking": 0.35, "mental/cs/databases": 0.25})
    memory = DynamicKNNMemory(encoder=HashingTextEncoder(dim=256), min_similarity=0.35)
    memory.add_correction(
        "Quarterly pg_stat_statements index audit",
        node_ids=("mental/cs/databases",),
    )

    dual = DualSystemClassifier(system1=s1, memory=memory)
    res = dual.classify("Quarterly pg_stat_statements index audit", tree=tree)
    assert res.method == "dual:system1+knn"
    assert res.node_id == "mental/cs/databases"
    assert res.confidence >= 0.78


def test_dual_system_hierarchical_parent_backoff_on_sibling_ambiguity() -> None:
    tree = _build_tree()
    # Walking (0.52) vs Hiking (0.48): both moderate, narrow gap (0.04), noisy-OR = 0.7504 >= 0.72!
    s1 = _StubSystem1(
        {
            "physical/movement/walking": 0.52,
            "physical/movement/hiking": 0.48,
        }
    )
    dual = DualSystemClassifier(system1=s1)
    res = dual.classify("Go out on the park path", tree=tree)
    assert res.method == "dual:parent_backoff"
    assert res.node_id == "physical/movement"
    assert res.path == ["Movement"]
    # Regression (#20.2b): Noisy-OR pooling does NOT saturate to 1.0 on 0.52/0.48.
    assert res.confidence == pytest.approx(1.0 - 0.48 * 0.52, abs=1e-3)
    assert res.confidence < 0.90

    # Regression (#20.2a): Non-top ambiguous sibling pair must NOT hijack a stronger unrelated branch!
    s1_hijack = _StubSystem1(
        {
            "financial/investing": 0.74,
            "physical/movement/walking": 0.52,
            "physical/movement/hiking": 0.48,
        }
    )
    s2_called = []
    dual_no_hijack = DualSystemClassifier(
        system1=s1_hijack,
        system2=lambda t, d, cands, ex, tr: (
            s2_called.append(True)
            or System2Decision(node_scores={"financial/investing": 0.92})
        ),
    )
    res_nh = dual_no_hijack.classify("Review ETF allocation", tree=tree)
    assert s2_called == [True]
    assert res_nh.method == "dual:system2"
    assert res_nh.node_id == "financial/investing"


def test_dual_system_regressions_calibration_zeros_hint_knn_and_s2_merge() -> None:
    tree = _build_tree()

    # Regression (#20.3): Flat Platt calibration with positive bias must NOT lift 0.0 / hint-masked nodes.
    flat_cal = Calibration(a=0.2, b=1.5, scorer="stub")
    s1_zero = _StubSystem1({"mental/cs/python": 0.92})
    dual_cal = DualSystemClassifier(system1=s1_zero, calibration=flat_cal)
    res_cal = dual_cal.classify("Write Python code", hint="mental", tree=tree)
    assert res_cal.node_id == "mental/cs/python"
    assert res_cal.secondary == ()  # zero-scored nodes stayed 0.0 instead of leaking as secondaries

    # Regression (#20.4): kNN memory must respect `hint` root filter.
    memory = DynamicKNNMemory(encoder=HashingTextEncoder(dim=256), min_similarity=0.35)
    memory.add_correction("Quarterly portfolio review", node_ids=("mental/cs/python",))
    dual_hint = DualSystemClassifier(
        system1=_StubSystem1({"financial/investing": 0.40}),
        memory=memory,
    )
    res_hint = dual_hint.classify("Quarterly portfolio review", hint="financial", tree=tree)
    assert res_hint.category != "mental"

    # Regression (#20.5a): S2 merge on pre-coherence raw scores prevents phantom parent secondary tag.
    s1_phantom = _StubSystem1({"mental/cs/python": 0.70, "financial/investing": 0.45})
    dual_s2 = DualSystemClassifier(
        system1=s1_phantom,
        system2=lambda t, d, cands, ex, tr: System2Decision(
            node_scores={"financial/investing": 0.95, "mental/cs/python": 0.05}
        ),
        policy=DualSystemPolicy(escalate_top_k=5),
    )
    res_s2 = dual_s2.classify("Buy index ETF", tree=tree)
    assert res_s2.method == "dual:system2"
    assert res_s2.node_id == "financial/investing"
    assert res_s2.secondary == ()  # mental/cs must NOT leak as a phantom secondary tag

    # Regression (#20.5b): If System 2 rejects both siblings, do NOT fall back to stale pre-S2 sibling_amb!
    s1_sib = _StubSystem1({"physical/movement/walking": 0.52, "physical/movement/hiking": 0.48})
    dual_reject = DualSystemClassifier(
        system1=s1_sib,
        system2=lambda t, d, cands, ex, tr: System2Decision(
            node_scores={"physical/movement/walking": 0.05, "physical/movement/hiking": 0.05},
            abstain_score=0.40,
        ),
        policy=DualSystemPolicy(prefer_system2_over_backoff=True),
    )
    res_rej = dual_reject.classify("Ambiguous non-movement note", tree=tree)
    assert res_rej.method == "needs_context"


def test_dual_system_escalates_top_k_and_knn_examples_to_system2_adapters() -> None:
    tree = _build_tree()
    # Uncertain System 1 -> triggers System 2 escalation
    s1 = _StubSystem1({"mental/cs/python": 0.46, "mental/cs/databases": 0.42, "financial/investing": 0.15})
    memory = DynamicKNNMemory(encoder=HashingTextEncoder(dim=256), min_similarity=0.25)
    memory.add_correction("Write Postgres SQL trigger", node_ids=("mental/cs/databases",))

    # 1. Custom callable System 2 receives bounded shortlist + nearest kNN examples
    seen_calls: list[dict[str, Any]] = []

    def fake_s2(title, desc, candidates, nearest_examples, _tree):
        seen_calls.append({
            "candidates": [c.id for c in candidates],
            "nearest": [m.entry.title for m in nearest_examples],
        })
        return System2Decision(node_scores={"mental/cs/databases": 0.94}, reason="resolved_db")

    policy = DualSystemPolicy(
        escalate_top_k=3,
        escalate_memory_k=2,
        sibling_backoff_enabled=False,  # force System-2 escalation
    )
    dual_callable = DualSystemClassifier(system1=s1, memory=memory, system2=fake_s2, policy=policy)
    res = dual_callable.classify("Write Postgres index migration", tree=tree)
    assert res.method == "dual:system2"
    assert res.node_id == "mental/cs/databases"
    assert len(seen_calls) == 1
    assert len(seen_calls[0]["candidates"]) <= 3
    assert "Write Postgres SQL trigger" in seen_calls[0]["nearest"]

    # 2. LLMBranchScorer System-2 adapter
    llm_scorer = LLMBranchScorer(
        complete_fn=lambda msgs: json.dumps(
            {"scores": {"mental/cs/python": 0.95, "mental/cs/databases": 0.10, "abstain": 0.02}}
        )
    )
    dual_llm = DualSystemClassifier(system1=s1, memory=memory, system2=llm_scorer, policy=policy)
    res_llm = dual_llm.classify("Debug asyncio event loop", tree=tree)
    assert res_llm.method == "dual:system2"
    assert res_llm.node_id == "mental/cs/python"
    assert len(llm_scorer.call_log) == 1

    # 3. DecisionModelScorer System-2 adapter
    class _FakeJevClient:
        enabled = True

        def decide(self, state, questions):
            return {"branch": {"probabilities": {"mental/cs/databases": 0.92, "abstain": 0.03}}}

    dec_scorer = DecisionModelScorer(client=_FakeJevClient())
    dual_dec = DualSystemClassifier(system1=s1, system2=dec_scorer, policy=policy)
    res_dec = dual_dec.classify("Analyze slow query plan", tree=tree)
    assert res_dec.method == "dual:system2"
    assert res_dec.node_id == "mental/cs/databases"

    # 4. HostedClassifierClient System-2 adapter
    hosted = HostedClassifierClient(
        base_url="https://classifier.example.invalid",
        transport=lambda u, p, h, t: {"scores": {"mental/cs/python": 0.96, "abstain": 0.01}},
    )
    dual_hosted = DualSystemClassifier(system1=s1, system2=hosted, policy=policy)
    res_hosted = dual_hosted.classify("Package python wheel", tree=tree)
    assert res_hosted.method == "dual:system2"
    assert res_hosted.node_id == "mental/cs/python"


def test_dual_system_abstain_needs_context_and_ui_top_candidates() -> None:
    tree = _build_tree()

    # Abstain-aware calibration: System-1 abstain must stay needs_context even with calibration attached
    s1_abstain = _StubSystem1({"mental/cs/python": 0.10}, abstain_score=0.92, abstain_reason="observer_only")
    cal = Calibration(a=1.2, b=0.1, scorer="stub")
    dual_abs = DualSystemClassifier(system1=s1_abstain, calibration=cal)
    res_abs = dual_abs.classify("Watched my friend code", tree=tree)
    assert res_abs.method == "needs_context"
    assert res_abs.abstain_reason == "observer_only"

    # Uncertain with no System 2 -> needs_context + top_candidates for 1-tap UI confirm
    s1_low = _StubSystem1({"mental/cs/python": 0.42, "financial/investing": 0.36})
    dual_low = DualSystemClassifier(system1=s1_low)
    res_low = dual_low.classify("Check numbers", tree=tree)
    assert res_low.method == "needs_context"
    assert res_low.abstain_reason == "low_confidence"
    ui_cands = top_candidates_from_result(res_low, tree, limit=3)
    assert len(ui_cands) >= 2
    assert ui_cands[0]["node_id"] in {"mental/cs", "mental/cs/python"}

    # Adapts ANY SoulTreeClassifier (e.g. HierarchicalClassifier("local")) cleanly
    dual_wrapped = DualSystemClassifier(system1=HierarchicalClassifier("local"))
    res_wrapped = dual_wrapped.classify("Write pytest tests in Python", tree=tree)
    assert res_wrapped.category in {"mental", "unclassified"}


# ---------------------------------------------------------------------------
# bakeoff.py & scripts/atma-bakeoff tests
# ---------------------------------------------------------------------------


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


def test_bakeoff_metrics_including_abstain_fp_and_split_filter(tmp_path: Path) -> None:
    tree = _build_tree()
    cases = [
        {
            "id": "c1",
            "title": "Single tag task",
            "expected_category": "mental",
            "expected_path": ["Computer Science", "Python"],
            "expect_abstain": False,
            "split": "holdout",
        },
        {
            "id": "c2",
            "title": "Two tag task",
            "expected_paths": [
                {"category": "mental", "path": ["Computer Science", "Python"]},
                {"category": "mental", "path": ["Computer Science", "Databases"]},
            ],
            "expect_abstain": False,
            "split": "holdout",
        },
        {
            "id": "c3",
            "title": "Vague abstain task",
            "expect_abstain": True,
            "split": "holdout",
        },
        {
            "id": "c4",
            "title": "Dev calibration item",
            "expected_category": "financial",
            "expected_path": ["Investing"],
            "expect_abstain": False,
            "split": "dev_cal",
        },
    ]

    assert len(filter_cases_by_split(cases, "holdout")) == 3
    assert len(filter_cases_by_split(cases, "dev_cal")) == 1

    # Contender A: perfect on all 3 holdout cases (including 2-tag and abstain)
    perfect = _ScriptedClassifier(
        "perfect",
        {
            "Single tag task": ClassificationResult("mental", ["Computer Science", "Python"], "mental/cs/python", 0.95, "flat"),
            "Two tag task": ClassificationResult(
                "mental",
                ["Computer Science", "Python"],
                "mental/cs/python",
                0.92,
                "flat",
                secondary=(
                    ClassificationResult("mental", ["Computer Science", "Databases"], "mental/cs/databases", 0.88, "flat"),
                ),
            ),
            "Vague abstain task": ClassificationResult("unclassified", [], None, 0.90, "needs_context", abstain_reason="vague"),
        },
    )

    # Contender B: misses 2nd tag on Two tag task AND commits an abstain false positive above gate!
    reckless = _ScriptedClassifier(
        "reckless",
        {
            "Single tag task": ClassificationResult("mental", ["Computer Science", "Python"], "mental/cs/python", 0.90, "flat"),
            "Two tag task": ClassificationResult("mental", ["Computer Science", "Python"], "mental/cs/python", 0.85, "flat"),
            "Vague abstain task": ClassificationResult("physical", ["Movement"], "physical/movement", 0.95, "flat"),
        },
    )

    report = run_bakeoff(
        [
            BakeoffContender("perfect", perfect),
            BakeoffContender("reckless", reckless),
        ],
        tree=tree,
        cases=cases,
        split="holdout",
        gate=0.80,
    )
    assert report["total_cases"] == 3
    r_perf, r_reck = report["results"]

    assert r_perf["strict_exact_match"] == pytest.approx(1.0)
    assert r_perf["set_f1"] == pytest.approx(1.0)
    assert r_perf["two_tag_recall"] == pytest.approx(1.0)
    assert r_perf["auto_tag_precision"] == pytest.approx(1.0)
    assert r_perf["wrong_answer_rate_at_gate"] == pytest.approx(0.0)
    assert r_perf["abstain_false_positives_at_gate"] == 0

    # Reckless: 1/3 strict exact (Single tag task only); 2-tag recall is 1/2 = 0.5;
    # auto_tagged_count = 3 (all >= 0.80), only 1 is exact -> auto_tag_precision = 1/3,
    # abstain_false_positives_at_gate = 1, wrong_answer_rate_at_gate = 2/3!
    assert r_reck["strict_exact_match"] == pytest.approx(1 / 3, abs=1e-3)
    assert r_reck["two_tag_recall"] == pytest.approx(0.5)
    assert r_reck["auto_tagged_count"] == 3
    assert r_reck["abstain_false_positives_at_gate"] == 1
    assert r_reck["auto_tag_precision"] == pytest.approx(1 / 3, abs=1e-3)
    assert r_reck["wrong_answer_rate_at_gate"] == pytest.approx(2 / 3, abs=1e-3)
    assert r_reck["ece"] is not None and r_reck["ece"] > 0.5

    md = render_markdown_table(report)
    assert "| Contender |" in md
    assert "| perfect |" in md
    assert "| reckless |" in md


def test_bakeoff_cli_and_script_invocation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench_path = tmp_path / "mini_bench.json"
    bench_path.write_text(
        json.dumps(
            {
                "version": 1,
                "cases": [
                    {
                        "id": "b1",
                        "title": "Practice hiragana",
                        "expected_category": "mental",
                        "expected_path": ["Languages", "Japanese", "Hiragana"],
                        "expect_abstain": False,
                        "split": "holdout",
                    },
                    {
                        "id": "b2",
                        "title": "Don't study French",
                        "expect_abstain": True,
                        "split": "holdout",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    out_json = tmp_path / "report.json"
    out_md = tmp_path / "report.md"

    rc = bakeoff_cli_main([
        "--contenders", "local", "onnx-flat", "dual-system",
        "--benchmark", str(bench_path),
        "--split", "holdout",
        "--gate", "0.80",
        "--out-json", str(out_json),
        "--out-md", str(out_md),
    ])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "| local |" in stdout
    assert "| onnx-flat |" in stdout
    assert "| dual-system |" in stdout
    assert out_json.is_file()
    assert out_md.is_file()

    # Verify scripts/atma-bakeoff wrapper runs cleanly
    repo_root = Path(__file__).resolve().parents[3]
    script = repo_root / "scripts" / "atma-bakeoff"
    proc = subprocess.run(
        [
            "bash",
            str(script),
            "--contenders",
            "local,onnx-flat",
            "--benchmark",
            str(bench_path),
            "--json",
        ],
        env={**os.environ, "OMNI_PYTHON": sys.executable},
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert len(parsed["results"]) == 2

    # Regression (#20.7): resolve_contender must preserve nlp_dir for 'local' even when device='auto' is passed!
    from utils.classifiers.bakeoff import resolve_contender

    contender_local = resolve_contender("local", nlp_dir=str(tmp_path), device="auto")
    assert contender_local.classifier.scorer.nlp_dir == tmp_path


def test_get_classifier_and_router_resolve_new_backend_aliases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify base.get_classifier and ATMA_CLASSIFIER_BACKEND resolve all OMNI-40 aliases."""
    from utils import router
    from utils.classifiers.base import get_classifier, list_classifiers
    from utils.classifiers.flat_discriminative import (
        ModernDiscriminativeClassifier,
        ONNXFlatMultiLabelClassifier,
    )

    available = list_classifiers()
    for name in ("onnx_flat", "modern_discriminative", "dual_system", "hosted"):
        assert name in available

    assert isinstance(get_classifier("onnx_flat"), ONNXFlatMultiLabelClassifier)
    assert isinstance(get_classifier("onnx-flat"), ONNXFlatMultiLabelClassifier)
    assert isinstance(get_classifier("modern_discriminative"), ModernDiscriminativeClassifier)
    assert isinstance(get_classifier("dual_system"), DualSystemClassifier)
    assert isinstance(get_classifier("hosted"), HostedClassifierClient)

    # Verify ATMA_CLASSIFIER_BACKEND + ATMA_CLASSIFIER_NLP_DIR work cleanly in router._load()
    try:
        monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", str(tmp_path))
        for backend_name, expected_cls in (
            ("onnx_flat", ONNXFlatMultiLabelClassifier),
            ("dual_system", DualSystemClassifier),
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


def test_neural_coarse_system1_uses_its_raw_score_scale(monkeypatch):
    from utils.classifiers.coarse_to_fine import CoarseToFineGraphClassifier

    tree = _build_tree()
    s1 = CoarseToFineGraphClassifier()
    monkeypatch.setattr(s1, "_is_neural_bi_encoder", lambda: True)
    scores = _StubSystem1({"mental/cs/python": 0.46, "mental/cs/databases": 0.25})

    def score_nodes(**kwargs):
        return replace(scores.score_nodes(**kwargs), method="coarse_to_fine:onnx")

    monkeypatch.setattr(s1, "score_nodes", score_nodes)
    dual = DualSystemClassifier(system1=s1)
    result = dual.classify("Implement a small program", tree=tree)
    assert result.node_id == "mental/cs/python"
    assert result.confidence >= 0.65
    assert result.secondary == ()

    # Explicit OOD/observer signals still win before selection or calibration.
    scores._abstain_score = 0.95
    scores._abstain_reason = "observer_only"
    assert dual.classify("Watch someone else program", tree=tree).method == "needs_context"
    scores._abstain_score = 0.0
    scores._abstain_reason = None

    # Explicit caller policy still wins over the neural backend defaults.
    strict = DualSystemClassifier(system1=s1, policy=DualSystemPolicy(auto_tag_threshold=0.99))
    assert strict.classify("Implement a small program", tree=tree).method == "needs_context"


def test_neural_coarse_dual_real_benchmark_coverage():
    from utils.classifiers.coarse_to_fine import CoarseToFineGraphClassifier
    from utils.classifiers.eval import (
        check_expansion_regression_gate,
        evaluate_trained_split,
        format_trained_split_summary,
        load_benchmark,
        load_latest_trained_snapshot,
        trained_node_ids_from_snapshot,
    )

    nlp = Path(os.environ.get("ATMA_TEST_NLP_DIR", ""))
    if not (nlp / "encoder.onnx").is_file() or not (nlp / "verifier.onnx").is_file():
        pytest.skip("Local ONNX NLP assets not installed")

    tree = SoulTreeView.load_default()
    cases = load_benchmark("real")
    trained_snapshot = load_latest_trained_snapshot(nlp_dir=nlp)
    trained_node_ids = trained_node_ids_from_snapshot(trained_snapshot)

    dual = DualSystemClassifier(system1=CoarseToFineGraphClassifier(nlp_dir=nlp))
    split_report = evaluate_trained_split(
        dual,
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

    py_ok = ClassificationResult("mental", ["Computer Science", "Python"], "mental/cs/python", 0.92, "dual:system1")
    db_ok = ClassificationResult("mental", ["Computer Science", "Databases"], "mental/cs/databases", 0.90, "dual:system1")
    walk_wrong = ClassificationResult("physical", ["Movement", "Walking"], "physical/movement/walking", 0.88, "dual:system1")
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


def test_neural_coarse_system2_cannot_promote_unreviewed_candidates(monkeypatch):
    from utils.classifiers.coarse_to_fine import CoarseToFineGraphClassifier

    tree = _build_tree()
    s1 = CoarseToFineGraphClassifier()
    monkeypatch.setattr(s1, "_is_neural_bi_encoder", lambda: True)
    scores = _StubSystem1({node.id: 0.41 for node in tree.nodes})
    monkeypatch.setattr(s1, "score_nodes", lambda **kw: replace(
        scores.score_nodes(**kw), method="coarse_to_fine:onnx"))
    seen = []

    def reject(title, description, candidates, examples, tree):
        seen.extend(node.id for node in candidates)
        return System2Decision(node_scores={node.id: 0.0 for node in candidates})

    dual = DualSystemClassifier(system1=s1, system2=reject)
    result = dual.classify("Uncertain request", tree=tree)
    assert len(seen) == dual.policy.escalate_top_k
    assert result.method == "needs_context"
    assert result.secondary == ()

    # A clear S2 answer stays in its probability scale (no second calibration).
    dual = DualSystemClassifier(system1=s1, system2=lambda *args: System2Decision(
        node_scores={"mental/cs/python": 0.95}))
    result = dual.classify("Uncertain request", tree=tree)
    calibration = dual._resolve_calibration("coarse_to_fine:onnx")
    expected = 0.25 * calibration.apply(0.41) + 0.75 * 0.95
    assert result.node_id == "mental/cs/python"
    assert result.method == "dual:system2"
    assert result.confidence == pytest.approx(expected, abs=1e-4)
    assert result.secondary == ()


def test_neural_coarse_memory_override_respects_root_hint(monkeypatch):
    from utils.classifiers.coarse_to_fine import CoarseToFineGraphClassifier

    tree = _build_tree()
    s1 = CoarseToFineGraphClassifier()
    monkeypatch.setattr(s1, "_is_neural_bi_encoder", lambda: True)
    scores = _StubSystem1({"mental/cs/python": 0.1})
    monkeypatch.setattr(s1, "score_nodes", lambda **kw: replace(
        scores.score_nodes(**kw), method="coarse_to_fine:onnx"))
    memory = DynamicKNNMemory(encoder=HashingTextEncoder(dim=256))
    memory.add_correction("Quarterly compiler review", node_ids=("mental/cs/python",))
    dual = DualSystemClassifier(system1=s1, memory=memory)
    assert dual.classify("Quarterly compiler review", tree=tree).node_id == "mental/cs/python"
    assert dual.classify("Quarterly compiler review", hint="financial", tree=tree).category != "mental"

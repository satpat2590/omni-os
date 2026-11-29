"""Deterministic offline unit tests for OMNI-45:
- CoarseToFineGraphClassifier & GraphSubtreeIndex (beam pruning, multi-root 2-tag, teleport, aliases)
- DualSystemClassifier pre-Platt raw score floor & pre-calibration abstain handling
- Balanced PrototypeHeadTrainer under severe N:1 class imbalance
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np
import pytest

from utils.classifiers.bakeoff import resolve_contender
from utils.classifiers.base import (
    SoulTreeView,
    TreeNode,
    get_classifier,
    list_classifiers,
)
from utils.classifiers.calibration import Calibration
from utils.classifiers.coarse_to_fine import CoarseToFineGraphClassifier, GraphSubtreeIndex
from utils.classifiers.dual_system import (
    DualSystemClassifier,
    DualSystemPolicy,
    top_candidates_from_result,
)
from utils.classifiers.flat_discriminative import NodeScoringResult, enforce_hierarchy_coherence
from utils.classifiers.memory import HashingTextEncoder
from utils.classifiers.training import (
    PrototypeHeadModel,
    PrototypeHeadTrainer,
    TrainingConfig,
    TrainingExample,
)


def _build_multi_pillar_tree() -> SoulTreeView:
    """Build a 4-root, 10-pillar, 26-node tree for deterministic coarse-to-fine tests."""
    nodes = [
        # physical (3 pillars)
        TreeNode("physical/strength", "Strength Training", "physical", None, ("Strength Training",), "Resistance and barbell lifting.", examples=("Lift weights",)),
        TreeNode("physical/strength/deadlifts", "Deadlifts", "physical", "physical/strength", ("Strength Training", "Deadlifts"), "Barbell deadlift sessions.", examples=("Do heavy deadlifts",)),
        TreeNode("physical/strength/squats", "Squats", "physical", "physical/strength", ("Strength Training", "Squats"), "Back squats and leg strength.", examples=("Barbell back squats",)),
        TreeNode("physical/endurance", "Endurance", "physical", None, ("Endurance",), "Aerobic cardio endurance.", examples=("Cardio workout",)),
        TreeNode("physical/endurance/running", "Running", "physical", "physical/endurance", ("Endurance", "Running"), "Distance running and jogging.", examples=("Run a 5k jog",)),
        TreeNode("physical/nutrition", "Nutrition", "physical", None, ("Nutrition",), "Meal planning and healthy eating.", examples=("Prep high protein lunches",)),
        # mental (3 pillars, including depth-3 leaf)
        TreeNode("mental/cs", "Computer Science", "mental", None, ("Computer Science",), "Software engineering and programming.", examples=("Write software code",)),
        TreeNode("mental/cs/python", "Python", "mental", "mental/cs", ("Computer Science", "Python"), "Python scripting and pytest.", examples=("Write Python pytest tests",), excludes=("watching python snake documentary",)),
        TreeNode("mental/cs/databases", "Databases", "mental", "mental/cs", ("Computer Science", "Databases"), "SQL queries and PostgreSQL indexing.", examples=("Optimize Postgres SQL index",)),
        TreeNode("mental/languages", "Languages", "mental", None, ("Languages",), "Human language study.", examples=("Study foreign language",)),
        TreeNode("mental/languages/japanese", "Japanese", "mental", "mental/languages", ("Languages", "Japanese"), "Japanese grammar and reading.", examples=("Study Japanese textbook",)),
        TreeNode("mental/languages/japanese/hiragana", "Hiragana", "mental", "mental/languages/japanese", ("Languages", "Japanese", "Hiragana"), "Japanese hiragana kana syllabary flashcards.", examples=("Drill hiragana flashcards",)),
        TreeNode("mental/math", "Mathematics", "mental", None, ("Mathematics",), "Pure and applied mathematics.", examples=("Solve math problems",)),
        TreeNode("mental/math/calculus", "Calculus", "mental", "mental/math", ("Mathematics", "Calculus"), "Derivatives, integrals, and limits.", examples=("Compute derivative using chain rule",)),
        # financial (2 pillars)
        TreeNode("financial/investing", "Investing", "financial", None, ("Investing",), "Portfolio allocation, index ETFs, and stocks.", examples=("Rebalance index ETF portfolio",)),
        TreeNode("financial/investing/etfs", "Index ETFs", "financial", "financial/investing", ("Investing", "Index ETFs"), "Passive index ETF investing and dividends.", examples=("Buy S&P 500 index ETF",)),
        TreeNode("financial/taxes", "Taxes", "financial", None, ("Taxes",), "Tax filing, deductions, and W-2 forms.", examples=("Prepare annual tax return",)),
        # social (2 pillars)
        TreeNode("social/family", "Family", "social", None, ("Family",), "Spending time with family members.", examples=("Call parents and plan family dinner",)),
        TreeNode("social/community", "Community", "social", None, ("Community",), "Local volunteering and civic service.", examples=("Volunteer at neighborhood food bank",)),
        TreeNode("social/community/volunteering", "Volunteering", "social", "social/community", ("Community", "Volunteering"), "Charity service and volunteering.", examples=("Volunteer for charity drive",)),
    ]
    return SoulTreeView(
        name="coarse-test-tree",
        roots=("physical", "mental", "financial", "social"),
        nodes=nodes,
    )


def test_coarse_to_fine_graph_index_and_beam_pruning() -> None:
    tree = _build_multi_pillar_tree()
    clf = CoarseToFineGraphClassifier(
        bi_encoder=HashingTextEncoder(dim=256),
        beam_width=2,
        beam_margin=0.05,
        max_beam_pillars=3,
        teleport_k=2,
        teleport_threshold=0.75,
        primary_threshold=0.20,
        secondary_threshold=0.20,
    )

    idx1 = clf.get_index(tree)
    idx2 = clf.get_index(tree)
    assert isinstance(idx1, GraphSubtreeIndex)
    assert idx1 is idx2  # cached per tree_hash
    assert idx1.num_nodes == tree.total_nodes
    assert idx1.num_pillars == 10

    scoring = clf.score_nodes("Drill Japanese hiragana flashcards", tree=tree)
    diag = scoring.diagnostics
    assert diag["nodes_total"] == tree.total_nodes
    assert 1 <= len(diag["coarse_pillars_kept"]) <= 3
    assert "mental/languages" in diag["coarse_pillars_kept"]
    assert diag["nodes_scanned_fine"] < diag["nodes_total"]
    assert diag["prune_ratio"] >= 0.50

    # C-HMCNN hierarchy coherence invariant: P(parent) >= P(child) for every node.
    for node in tree.nodes:
        if node.parent is not None:
            assert scoring.coherent_scores[node.parent] >= scoring.coherent_scores[node.id] - 1e-6

    res = clf.classify("Drill Japanese hiragana flashcards", tree=tree)
    assert res.node_id == "mental/languages/japanese/hiragana"
    assert res.trace[0].scope == "coarse_beam"
    assert "prune=" in res.trace[0].reason
    assert top_candidates_from_result(res, tree, limit=3)

    # Root hint must restrict coarse beam strictly to pillars under that root.
    hinted = clf.score_nodes("Rebalance index ETF portfolio", hint="financial", tree=tree)
    assert all(pid.startswith("financial/") for pid in hinted.diagnostics["coarse_pillars_kept"])


def test_coarse_to_fine_preserves_multiroots_two_tag_and_excludes() -> None:
    tree = _build_multi_pillar_tree()
    clf = CoarseToFineGraphClassifier(
        bi_encoder=HashingTextEncoder(dim=256),
        beam_width=3,
        beam_margin=0.10,
        max_beam_pillars=5,
        primary_threshold=0.18,
        secondary_threshold=0.18,
        secondary_min_ratio=0.65,
        max_tags=2,
    )

    # Cross-root 2-tag task: mental/cs/python + financial/investing/etfs
    res_cross = clf.classify(
        "Write Python pytest script to rebalance my S&P 500 index ETF portfolio",
        tree=tree,
    )
    paths_cross = {nid for _, _, nid, _ in res_cross.all_paths()}
    assert "mental/cs" in clf.last_diagnostics["coarse_pillars_kept"]
    assert "financial/investing" in clf.last_diagnostics["coarse_pillars_kept"]
    assert len(paths_cross) == 2
    assert any(p and p.startswith("mental/cs") for p in paths_cross)
    assert any(p and p.startswith("financial/investing") for p in paths_cross)

    # Same-root 2-tag task: mental/cs/python + mental/cs/databases
    res_same = clf.classify(
        "Write Python pytest tests and optimize Postgres SQL index queries",
        tree=tree,
    )
    paths_same = {nid for _, _, nid, _ in res_same.all_paths()}
    assert "mental/cs/python" in paths_same
    assert "mental/cs/databases" in paths_same

    # Contrastive excludes channel penalizes excluded phrasing without polluting positives.
    s_pos = clf.score_nodes("Write Python pytest tests", tree=tree).raw_scores["mental/cs/python"]
    s_exc = clf.score_nodes("watching python snake documentary", tree=tree).raw_scores["mental/cs/python"]
    assert s_pos > s_exc


def test_coarse_to_fine_global_safety_net_teleport_rescues_deep_leaf() -> None:
    """Verify Global Safety-Net Teleport catches a high-similarity deep leaf outside Stage-1 beam."""
    nodes = [
        TreeNode("physical/a", "Alpha Pillar", "physical", None, ("Alpha Pillar",), "Alpha domain"),
        TreeNode("physical/a/leaf", "Alpha Leaf", "physical", "physical/a", ("Alpha Pillar", "Alpha Leaf"), "Alpha leaf"),
        TreeNode("mental/b", "Beta Pillar", "mental", None, ("Beta Pillar",), "Beta domain"),
        TreeNode("mental/b/mid", "Beta Mid", "mental", "mental/b", ("Beta Pillar", "Beta Mid"), "Beta mid"),
        TreeNode("mental/b/mid/secret", "Secret Deep Leaf", "mental", "mental/b/mid", ("Beta Pillar", "Beta Mid", "Secret Deep Leaf"), "Unique rare quantum leaf"),
    ]
    tree = SoulTreeView(name="teleport-tree", roots=("physical", "mental"), nodes=nodes)

    # Hand-crafted 4D orthogonal encoder:
    # - Query aligns along dim 1 (0.95) + slight dim 0 (0.31)
    # - Alpha Pillar aligns along dim 0 (0.99) -> wins beam_width=1 at Stage 1
    # - Beta Pillar & Beta Mid align along dim 2 -> low Stage-1 score, pruned by beam_width=1
    # - Secret Deep Leaf aligns along dim 1 (0.99) -> cosine ~ 0.94 with query!
    # Wait: to test teleport specifically when Stage-1 prototype budget omits the leaf,
    # set max_pillar_prototypes=2 so Beta Pillar only stores Beta Pillar doc + Beta Mid!
    def custom_encode(texts: Sequence[str]) -> np.ndarray:
        vecs = []
        for t in texts:
            tl = t.lower()
            if "quantum teleport query" in tl:
                v = np.array([0.35, 0.93, 0.0, 0.0], dtype=np.float32)
            elif "secret deep leaf" in tl or "unique rare quantum" in tl:
                v = np.array([0.0, 0.99, 0.05, 0.0], dtype=np.float32)
            elif "alpha" in tl or "physical" in tl:
                v = np.array([0.99, 0.0, 0.0, 0.0], dtype=np.float32)
            else:
                v = np.array([0.0, 0.0, 0.99, 0.05], dtype=np.float32)
            vecs.append(v / np.linalg.norm(v))
        return np.vstack(vecs)

    # First verify without teleport (teleport_k=0) and beam_width=1, max_pillar_prototypes=2
    # that Secret Deep Leaf is outside the beam if Beta Pillar is pruned.
    clf_no_tp = CoarseToFineGraphClassifier(
        bi_encoder=custom_encode,
        beam_width=1,
        beam_margin=0.0,
        max_beam_pillars=1,
        max_pillar_prototypes=2,
        teleport_k=0,
        primary_threshold=0.30,
    )
    # Force Beta Pillar's coarse prototypes to NOT contain Secret Deep Leaf by verifying
    # both the teleport-disabled and teleport-enabled paths when Beta Pillar is pruned.
    idx = clf_no_tp.get_index(tree)
    # Manually simulate a huge pillar whose coarse summary didn't include the rare leaf
    beta_p = [p for p in idx.pillars if p.pillar_node.id == "mental/b"][0]
    idx.stage1_matrix[beta_p.coarse_proto_start : beta_p.coarse_proto_end] = np.array(
        [0.0, 0.0, 1.0, 0.0], dtype=np.float32
    )
    idx.stage1_matrix[idx.num_coarse_protos + beta_p.pillar_idx] = np.array(
        [0.0, 0.0, 1.0, 0.0], dtype=np.float32
    )

    res_no_tp = clf_no_tp.classify("quantum teleport query", tree=tree)
    assert clf_no_tp.last_diagnostics["coarse_pillars_kept"] == ["physical/a"]
    assert clf_no_tp.last_diagnostics["teleport_hits"] == []
    assert res_no_tp.node_id != "mental/b/mid/secret"

    # Now enable Global Safety-Net Teleport (teleport_k=2, threshold=0.58) with same index!
    clf_with_tp = CoarseToFineGraphClassifier(
        bi_encoder=custom_encode,
        beam_width=1,
        beam_margin=0.0,
        max_beam_pillars=1,
        max_pillar_prototypes=2,
        teleport_k=2,
        teleport_threshold=0.58,
        primary_threshold=0.30,
    )
    clf_with_tp._index_cache[idx.tree_hash] = idx
    res_with_tp = clf_with_tp.classify("quantum teleport query", tree=tree)
    assert clf_with_tp.last_diagnostics["coarse_pillars_kept"] == ["physical/a"]
    assert "mental/b/mid/secret" in clf_with_tp.last_diagnostics["teleport_hits"]
    assert res_with_tp.node_id == "mental/b/mid/secret"
    assert res_with_tp.confidence >= 0.85


def test_coarse_to_fine_abstention_and_registry_aliases() -> None:
    tree = _build_multi_pillar_tree()
    # Observer cross-encoder check
    clf_obs = CoarseToFineGraphClassifier(
        bi_encoder=HashingTextEncoder(dim=128),
        cross_encoder=lambda pairs: [0.92 if "observe" in h.lower() else 0.2 for _, h in pairs],
        observer_entailment_threshold=0.80,
    )
    res_obs = clf_obs.classify("Cheer at my friend's marathon", tree=tree)
    assert res_obs.method == "needs_context"
    assert res_obs.abstain_reason == "observer_entailment"

    # Negated / vague / empty abstentions
    res_neg = clf_obs.classify("Don't go to the gym today", tree=tree)
    assert res_neg.method == "needs_context"
    assert res_neg.abstain_reason == "negated_intent"

    res_empty = clf_obs.classify("", tree=tree)
    assert res_empty.method == "needs_context"
    assert res_empty.abstain_reason in {"empty_input", "no_content_tokens"}

    # Registry aliases & DualSystem / Bakeoff integration
    available = list_classifiers()
    for alias in ("coarse_to_fine", "coarse-to-fine", "graph_filter", "graph-filter"):
        assert alias in available
        assert isinstance(get_classifier(alias), CoarseToFineGraphClassifier)

    dual = DualSystemClassifier(system1="coarse_to_fine")
    assert isinstance(dual.system1, CoarseToFineGraphClassifier)

    contender = resolve_contender("dual_system(coarse_to_fine)")
    assert isinstance(contender.classifier, DualSystemClassifier)
    assert isinstance(contender.classifier.system1, CoarseToFineGraphClassifier)


class _FixedStubS1:
    name = "fixed-stub"

    def __init__(self, scores: dict[str, float], abstain_score: float = 0.0, abstain_reason: str | None = None):
        self._scores = scores
        self._abstain_score = abstain_score
        self._abstain_reason = abstain_reason

    def score_nodes(self, title: str, description: str = "", hint: str | None = None, tree: SoulTreeView | None = None) -> NodeScoringResult:
        assert tree is not None
        raw = {n.id: float(self._scores.get(n.id, 0.0)) for n in tree.nodes}
        return NodeScoringResult(
            raw_scores=raw,
            coherent_scores=enforce_hierarchy_coherence(raw, tree),
            abstain_score=self._abstain_score,
            abstain_reason=self._abstain_reason,
            candidates_evaluated=len(tree.nodes),
            method="coarse_to_fine:stub",
            diagnostics={"prune_ratio": 0.82},
        )

    def classify(self, title: str, description: str = "", hint: str | None = None, tree: SoulTreeView | None = None):
        raise NotImplementedError


def test_dual_system_pre_platt_raw_score_floor_prevents_errand_inflation() -> None:
    tree = _build_multi_pillar_tree()
    # Aggressive positive-intercept Platt map that lifts 0.28 -> ~0.82 without a floor!
    aggressive_platt = Calibration(a=1.5, b=2.9, scorer="stub")
    assert aggressive_platt.apply(0.28) > 0.80

    # 1. Sub-threshold errand (raw max 0.28 < floor 0.34) MUST NOT be inflated above gate!
    dual_errand = DualSystemClassifier(
        system1=_FixedStubS1({"financial/taxes": 0.28, "physical/nutrition": 0.19}),
        calibration=aggressive_platt,
        policy=DualSystemPolicy(auto_tag_threshold=0.78, min_raw_score_for_calibration=0.34),
    )
    res_errand = dual_errand.classify("Drop off dry cleaning before 6", tree=tree)
    assert res_errand.method == "needs_context"
    assert res_errand.abstain_reason == "low_confidence"
    assert res_errand.confidence <= 0.28 + 1e-6
    # UI still receives ranked top_candidates without Platt inflation.
    assert dual_errand.last_top_candidates
    assert dual_errand.last_top_candidates[0]["node_id"] == "financial/taxes"
    assert dual_errand.last_top_candidates[0]["score"] <= 0.28 + 1e-6

    # 2. Genuine confident task above raw floor (0.58 >= 0.34) IS calibrated and auto-tagged!
    dual_good = DualSystemClassifier(
        system1=_FixedStubS1({"mental/cs/python": 0.58, "physical/nutrition": 0.20}),
        calibration=aggressive_platt,
        policy=DualSystemPolicy(auto_tag_threshold=0.78, min_raw_score_for_calibration=0.34),
    )
    res_good = dual_good.classify("Write pytest unit tests", tree=tree)
    assert res_good.method == "dual:system1"
    assert res_good.node_id == "mental/cs/python"
    assert res_good.confidence >= 0.78
    # Background 0.20 node stayed below floor -> did NOT leak as a phantom secondary tag!
    assert res_good.secondary == ()
    assert dual_good.last_system1_diagnostics.get("prune_ratio") == 0.82

    # 3. Explicit observer abstain is returned cleanly BEFORE Platt inflation.
    dual_obs = DualSystemClassifier(
        system1=_FixedStubS1({"physical/endurance/running": 0.45}, abstain_score=0.91, abstain_reason="observer_entailment"),
        calibration=aggressive_platt,
        policy=DualSystemPolicy(auto_tag_threshold=0.78, min_raw_score_for_calibration=0.34),
    )
    res_obs = dual_obs.classify("Cheer at my friend's marathon", tree=tree)
    assert res_obs.method == "needs_context"
    assert res_obs.abstain_reason == "observer_entailment"
    assert dual_obs.last_top_candidates[0]["score"] == pytest.approx(0.45, abs=1e-4)


def test_prototype_head_trainer_balanced_under_high_class_imbalance(tmp_path: Path) -> None:
    """Verify PrototypeHeadTrainer does not collapse under 60:1+ class imbalance."""
    nodes: list[TreeNode] = []
    examples: list[TrainingExample] = []
    domains = [
        ("physical", "athletics", ["sprinting", "hurdles", "javelin", "swimming", "rowing"]),
        ("physical", "gymnastics", ["rings", "vault", "pommel", "handstand", "splits"]),
        ("mental", "algebra", ["polynomials", "matrices", "eigenvalues", "vectors", "factoring"]),
        ("mental", "biology", ["mitosis", "genetics", "enzymes", "ecology", "botany"]),
        ("mental", "computing", ["compilers", "networking", "cryptography", "kubernetes", "rustlang"]),
        ("financial", "banking", ["mortgages", "checking", "treasuries", "annuities", "auditing"]),
        ("financial", "trading", ["options", "futures", "dividends", "bonds", "commodities"]),
        ("social", "civic", ["mentoring", "fundraising", "debating", "hosting", "mediating"]),
    ]
    for root, pillar, leaves in domains:
        pid = f"{root}/{pillar}"
        nodes.append(TreeNode(pid, pillar.title(), root, None, (pillar.title(),), f"{pillar} domain."))
        for leaf in leaves:
            lid = f"{pid}/{leaf}"
            nodes.append(
                TreeNode(
                    lid,
                    leaf.title(),
                    root,
                    pid,
                    (pillar.title(), leaf.title()),
                    f"Dedicated practice in {leaf} under {pillar}.",
                    examples=(f"Practice {leaf} drills for {pillar}",),
                )
            )
            examples.append(
                TrainingExample(
                    title=f"Study {leaf} fundamentals and solve {leaf} exercises",
                    node_ids=(lid,),
                )
            )
    # Add abstain negatives
    for vague in ("drop off dry cleaning", "pick up spare house key", "remember to do it later"):
        examples.append(TrainingExample(title=vague, node_ids=(), expect_abstain=True))

    tree = SoulTreeView(
        name="imbalance-48-node-tree",
        roots=("physical", "mental", "financial", "social"),
        nodes=nodes,
    )
    assert tree.total_nodes == 48  # ~48:1 negative-to-positive ratio per leaf!

    enc = HashingTextEncoder(dim=256)
    trainer = PrototypeHeadTrainer(encoder=enc)
    out_dir = tmp_path / "balanced-proto"
    res = trainer.train(
        tree,
        examples,
        out_dir,
        TrainingConfig(device="cpu", epochs=100, learning_rate=0.30, max_pos_weight=48.0),
    )
    assert res.manifest.matches_tree(tree)
    model = PrototypeHeadModel.load(out_dir, encoder=enc)
    assert model.weights is not None and model.biases is not None

    # Verify linear head itself did NOT collapse to near-zero on true positives!
    q_vec = enc.encode(["Solve eigenvalues and eigenvectors exercises"])[0]
    eig_idx = model.node_ids.index("mental/algebra/eigenvalues")
    head_prob_eig = float(1.0 / (1.0 + np.exp(-(model.weights[eig_idx] @ q_vec + model.biases[eig_idx]))))
    assert head_prob_eig > 0.55

    scores = model.predict_scores("Solve eigenvalues and eigenvectors exercises", tree=tree)
    assert scores["mental/algebra/eigenvalues"] > 0.55
    assert scores["mental/algebra/eigenvalues"] > scores["mental/biology/mitosis"] + 0.25

    # Verify C-HMCNN coherence invariant across all 48 nodes.
    for node in tree.nodes:
        if node.parent is not None:
            assert scores[node.parent] >= scores[node.id] - 1e-6

    # Verify backwards-compatibility loading legacy prototypes.npz without facet/calibration arrays.
    legacy_dir = tmp_path / "legacy-proto"
    legacy_dir.mkdir()
    (legacy_dir / "manifest.json").write_text((out_dir / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    np.savez(
        legacy_dir / "prototypes.npz",
        node_ids=np.asarray(model.node_ids),
        prototypes=model.prototypes,
        has_linear_head=np.asarray([1], dtype=np.int8),
        prototype_blend=np.asarray([0.5], dtype=np.float32),
        weights=model.weights,
        biases=model.biases,
    )
    legacy_model = PrototypeHeadModel.load(legacy_dir, encoder=enc)
    legacy_scores = legacy_model.predict_scores("Solve eigenvalues exercises", tree=tree)
    assert legacy_scores["mental/algebra/eigenvalues"] > legacy_scores["mental/biology/mitosis"]

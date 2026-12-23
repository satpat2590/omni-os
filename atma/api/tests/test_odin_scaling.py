"""Comprehensive unit and scale-stress tests for OMNI-56 (Odin v2 Retrieval & OOD):
- Disk-persisted GraphSubtreeIndex (save/load) + incremental node-diff re-embed
- BM25+ sparse retrieval with action-verb/numeral downweighting + RRF fusion
- CSLS hubness normalization precomputation and hub suppression
- Conditional contradiction-aware NLI reranking & OOD bi-encoder floor gating
- DualSystemClassifier default dev_cal Platt calibration & open-set OOD abstention
- 137 -> 1,000 -> 5,000-node scale, disk-load, incremental-update, and OOD stress tests
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Sequence

import numpy as np
import pytest

from utils.classifiers.base import SoulTreeView, TreeNode
from utils.classifiers.calibration import Calibration, default_calibration_for
from utils.classifiers.coarse_to_fine import (
    CoarseToFineGraphClassifier,
    GraphSubtreeIndex,
    _compute_csls_hubness,
    compute_encoder_id,
)
from utils.classifiers.dual_system import DualSystemClassifier, DualSystemPolicy
from utils.classifiers.flat_discriminative import (
    NodeScoringResult,
    _nli_probs_from_logits,
    build_concise_node_hypotheses,
    enforce_hierarchy_coherence,
)
from utils.classifiers.hybrid_sparse import (
    BM25SparseIndex,
    is_generic_action_token,
    reciprocal_rank_fusion,
    sparse_tokenize,
)
from utils.classifiers.memory import DynamicKNNMemory, HashingTextEncoder

# Wall-clock budgets are tuned for a local Mac. Shared CI runners are slower and noisier, so CI
# scales the absolute budgets (override with ODIN_LATENCY_SLACK). Relative checks stay as is.
LATENCY_SLACK = float(os.environ.get("ODIN_LATENCY_SLACK") or (4.0 if os.environ.get("CI") else 1.0))


def _make_synthetic_scaled_tree(base_tree: SoulTreeView, target_nodes: int) -> SoulTreeView:
    """Expand ``base_tree`` deterministically to ``target_nodes`` across all 4 roots."""
    nodes = list(base_tree.nodes)
    roots = list(base_tree.roots)
    idx = 0
    while len(nodes) < target_nodes:
        root = roots[idx % len(roots)]
        p_id = f"{root}/domain-pillar-{idx}"
        nodes.append(
            TreeNode(
                id=p_id,
                name=f"Domain Pillar {idx}",
                category=root,
                parent=None,
                path=(f"Domain Pillar {idx}",),
                description=f"Structured study and practice in specialty domain {idx}.",
                outcome=f"I intend to work on specialty domain {idx}.",
                examples=(
                    f"Practice specialty domain {idx} fundamentals",
                    f"Complete exercises for domain {idx}",
                ),
                includes=(f"Core principles of domain {idx}",),
                excludes=(f"Unrelated tasks outside domain {idx}",),
            )
        )
        for child_i in range(9):
            if len(nodes) >= target_nodes:
                break
            c_id = f"{p_id}/subtopic-{child_i}"
            nodes.append(
                TreeNode(
                    id=c_id,
                    name=f"Subtopic {idx}-{child_i}",
                    category=root,
                    parent=p_id,
                    path=(f"Domain Pillar {idx}", f"Subtopic {idx}-{child_i}"),
                    description=f"Focused subtopic {child_i} inside specialty domain {idx}.",
                    outcome=f"I intend to master subtopic {idx}-{child_i}.",
                    examples=(
                        f"Practice subtopic {idx}-{child_i} drills",
                        f"Solve subtopic {idx}-{child_i} challenges",
                    ),
                    includes=(f"Subtopic {idx}-{child_i} exercises",),
                    excludes=(f"Other subtopics outside {idx}-{child_i}",),
                )
            )
        idx += 1
    return SoulTreeView(
        name=f"scaled-{len(nodes)}",
        version=2,
        roots=base_tree.roots,
        nodes=tuple(nodes),
    )


class _CountingEncoder:
    """Wraps HashingTextEncoder to count exact texts encoded (verifies incremental diff)."""

    def __init__(self, dim: int = 128) -> None:
        self._inner = HashingTextEncoder(dim=dim)
        self.dim = dim
        self.calls: int = 0
        self.texts_encoded: int = 0

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        self.calls += 1
        self.texts_encoded += len(texts)
        return self._inner.encode(texts)


# ---------------------------------------------------------------------------
# 1. BM25+ Sparse Scorer & RRF Fusion
# ---------------------------------------------------------------------------


def test_bm25_sparse_downweights_action_verbs_and_strips_bare_numerals() -> None:
    toks = sparse_tokenize("Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky 2026")
    # Bare numerals '1' and '2026' must be stripped; alphanumeric domain terms kept.
    assert "1" not in toks
    assert "2026" not in toks
    assert "dostoevsky" in toks
    assert "5k" in sparse_tokenize("Run a 5k tempo jog and contribute to 401k and file w2 taxes")
    assert "401k" in sparse_tokenize("Run a 5k tempo jog and contribute to 401k and file w2 taxes")
    assert "w2" in sparse_tokenize("Run a 5k tempo jog and contribute to 401k and file w2 taxes")
    assert is_generic_action_token("read")
    assert is_generic_action_token("chapter")
    assert not is_generic_action_token("dostoevsky")

    tree = SoulTreeView.load_default()
    sparse = BM25SparseIndex.build(tree.nodes)

    # Generic action words + numeral '1' must NEVER cause Mathematics to score high as a content hit!
    cp_hits = sparse.search("Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky", top_k=10)
    math_hit = next((h for h in cp_hits if h.node_id == "mental/mathematics"), None)
    if math_hit is not None:
        assert not math_hit.has_content_hit
        assert math_hit.score <= 0.18

    # High-IDF domain entities/acronyms must rank accurately at the top!
    hiragana_hits = sparse.search("Practice hiragana syllabary flashcards", top_k=5)
    assert hiragana_hits and hiragana_hits[0].node_id == "mental/languages/japanese/hiragana"
    assert hiragana_hits[0].has_content_hit

    sql_hits = sparse.search("Optimize PostgreSQL B-tree index queries", top_k=5)
    assert sql_hits and sql_hits[0].node_id == "mental/computer-science/databases"
    assert sql_hits[0].has_content_hit

    # Scale invariance: expanding the tree to 5,000 unrelated nodes must NOT inflate a single-token
    # accidental overlap's normalized score via unbounded O(log N) IDF growth.
    tree_5k = _make_synthetic_scaled_tree(tree, 5000)
    sparse_5k = BM25SparseIndex.build(tree_5k.nodes)
    small_hit = next((h for h in sparse.search("Renew parking permit sticker", top_k=20) if h.has_content_hit), None)
    large_hit = next((h for h in sparse_5k.search("Renew parking permit sticker", top_k=20) if h.has_content_hit), None)
    if small_hit is not None and large_hit is not None:
        assert large_hit.score <= small_hit.score + 0.05
        assert large_hit.score < 0.46


def test_reciprocal_rank_fusion_combines_dense_and_sparse_ranks() -> None:
    dense = ["node/a", "node/b", "node/c", "node/d"]
    sparse = ["node/c", "node/e", "node/a"]
    fused = dict(reciprocal_rank_fusion(dense, sparse, k=60, dense_weight=1.0, sparse_weight=0.65))
    # node/a is rank 1 dense + rank 3 sparse; node/c is rank 3 dense + rank 1 sparse
    assert fused["node/a"] > fused["node/b"]
    assert fused["node/c"] > fused["node/b"]
    assert fused["node/a"] == pytest.approx(1.0 / 61 + 0.65 / 63, abs=1e-6)


# ---------------------------------------------------------------------------
# 2. Disk-Persisted GraphSubtreeIndex & Incremental Node-Diff Re-Embed
# ---------------------------------------------------------------------------


def test_graph_index_disk_persistence_and_incremental_node_diff(tmp_path: Path) -> None:
    tree = SoulTreeView.load_default()
    enc = _CountingEncoder(dim=128)
    cache_dir = tmp_path / "index_cache"

    clf1 = CoarseToFineGraphClassifier(bi_encoder=enc, cache_dir=cache_dir)
    idx1 = clf1.get_index(tree)
    assert idx1.build_stats["mode"] == "full"
    assert idx1.build_stats["reembedded_nodes"] == tree.total_nodes
    assert (cache_dir / "index.npz").is_file()
    assert (cache_dir / "index_meta.json").is_file()
    full_texts_encoded = enc.texts_encoded
    assert full_texts_encoded > tree.total_nodes

    # Fresh classifier loading from same cache_dir -> ZERO encode calls!
    enc2 = _CountingEncoder(dim=128)
    clf2 = CoarseToFineGraphClassifier(bi_encoder=enc2, cache_dir=cache_dir)
    idx2 = clf2.get_index(tree)
    assert idx2.build_stats["mode"] == "disk_exact"
    assert idx2.build_stats["reembedded_nodes"] == 0
    assert enc2.calls == 0
    assert enc2.texts_encoded == 0
    np.testing.assert_allclose(idx1.doc_vecs, idx2.doc_vecs, atol=1e-6)
    np.testing.assert_allclose(idx1.node_hubness, idx2.node_hubness, atol=1e-6)

    # Encoder mismatch must cleanly return None from GraphSubtreeIndex.load
    assert GraphSubtreeIndex.load(cache_dir, tree, encoder_id="different-encoder-v9") is None

    # Modify 2 nodes and add 3 new nodes -> incremental re-embed encodes ONLY those 5 nodes!
    mutated_nodes = list(tree.nodes)
    for i, node in enumerate(mutated_nodes):
        if node.id in {"mental/reading-and-research", "mental/writing"}:
            mutated_nodes[i] = TreeNode(
                id=node.id,
                name=node.name,
                category=node.category,
                parent=node.parent,
                path=node.path,
                description=node.description + " Updated rubric for incremental diff test.",
                outcome=node.outcome,
                includes=node.includes,
                excludes=node.excludes,
                examples=node.examples,
            )
    for k in range(3):
        mutated_nodes.append(
            TreeNode(
                id=f"mental/reading-and-research/classic-lit-{k}",
                name=f"Classic Literature {k}",
                category="mental",
                parent="mental/reading-and-research",
                path=("Reading and Research", f"Classic Literature {k}"),
                description=f"Classic Russian and European novels volume {k} including Dostoevsky.",
                outcome=f"I intend to read classic literature volume {k}.",
                examples=(f"Read Crime and Punishment chapter {k}",),
            )
        )
    tree_v2 = SoulTreeView(name=tree.name, version=tree.version, roots=tree.roots, nodes=tuple(mutated_nodes))

    enc3 = _CountingEncoder(dim=128)
    clf3 = CoarseToFineGraphClassifier(bi_encoder=enc3, cache_dir=cache_dir)
    idx3 = clf3.get_index(tree_v2)
    assert idx3.build_stats["mode"] == "incremental"
    assert idx3.build_stats["reembedded_nodes"] == 5
    assert idx3.build_stats["reused_nodes"] == tree.total_nodes - 2
    assert enc3.texts_encoded < full_texts_encoded * 0.15
    assert idx3.num_nodes == tree.total_nodes + 3
    # Verify newly added node is immediately retrievable
    res_lit = clf3.classify("Read Crime and Punishment chapter 1", tree=tree_v2)
    assert res_lit.category == "mental"


# ---------------------------------------------------------------------------
# 3. CSLS Hubness Precomputation & Suppression
# ---------------------------------------------------------------------------


def test_csls_hubness_identifies_and_penalizes_hub_node() -> None:
    rng = np.random.default_rng(7)
    dim = 32
    # 20 distinct orthogonal-ish specialist vectors + 1 hub vector pointing along the mean of all 20
    raw = rng.normal(size=(20, dim)).astype(np.float32)
    # Bias specialists slightly toward dim 0 so the hub along dim 0 has high cosine to everyone
    raw[:, 0] += 0.9
    specialists = raw / np.linalg.norm(raw, axis=1, keepdims=True)
    hub_vec = specialists.mean(axis=0)
    hub_vec = (hub_vec / np.linalg.norm(hub_vec)).astype(np.float32)
    # Add 1 true outlier specialist along dim 1
    outlier = np.zeros((dim,), dtype=np.float32)
    outlier[1] = 1.0
    mat = np.vstack([specialists, hub_vec.reshape(1, -1), outlier.reshape(1, -1)])

    hubness, mean_h = _compute_csls_hubness(mat, csls_k=8)
    hub_idx = 20
    outlier_idx = 21
    assert hubness[hub_idx] > mean_h
    assert hubness[hub_idx] > hubness[outlier_idx] + 0.25


# ---------------------------------------------------------------------------
# 4. Conditional Contradiction-Aware NLI Reranking & OOD Floor
# ---------------------------------------------------------------------------


def test_nli_logits_parser_and_conditional_contradiction_aware_reranking() -> None:
    # Verify 3-class [contradiction, entailment, neutral] logit parsing
    logits = np.array(
        [
            [-4.0, 5.0, -2.0],  # strong entailment
            [5.0, -4.0, -2.0],  # strong contradiction
            [-2.0, -2.0, 5.0],  # neutral
        ],
        dtype=np.float64,
    )
    ent, con = _nli_probs_from_logits(logits)
    assert ent[0] > 0.98 and con[0] < 0.01
    assert con[1] > 0.98 and ent[1] < 0.01
    assert ent[2] < 0.05 and con[2] < 0.05

    tree = SoulTreeView.load_default()
    hyps = build_concise_node_hypotheses(tree.get_node("mental/mathematics"), "math")
    assert 1 <= len(hyps) <= 2

    # Mock cross-encoder tracking calls & returning controlled (entail, contra)
    class _TrackingNLI:
        def __init__(self, mode: str) -> None:
            self.mode = mode
            self.pair_counts: list[int] = []

        def predict_nli(self, pairs: Sequence[tuple[str, str]]) -> tuple[np.ndarray, np.ndarray]:
            self.pair_counts.append(len(pairs))
            ent = np.zeros((len(pairs),), dtype=np.float32)
            con = np.zeros((len(pairs),), dtype=np.float32)
            for i, (_, h) in enumerate(pairs):
                if "observe" in h.lower():
                    ent[i] = 0.01
                    con[i] = 0.90
                elif self.mode == "entail":
                    ent[i] = 0.92
                    con[i] = 0.02
                elif self.mode == "contra":
                    ent[i] = 0.01
                    con[i] = 0.95
                else:
                    # neutral
                    ent[i] = 0.05
                    con[i] = 0.05
            return ent, con

    enc = HashingTextEncoder(dim=256)

    # (a) OOD below bi_floor -> candidate NLI MUST NOT trigger (only 1-pair observer check)
    ce_ood = _TrackingNLI("entail")
    clf_ood = CoarseToFineGraphClassifier(
        bi_encoder=enc,
        cross_encoder=ce_ood,
        ood_bi_floor=0.95,  # force every normal query below OOD floor
        nli_bi_floor=0.95,
    )
    res_ood = clf_ood.score_nodes("Clean kitchen and buy batteries", tree=tree)
    assert res_ood.abstain_reason == "ood_below_bi_floor"
    assert clf_ood.last_diagnostics["ood_rejected"] is True
    assert clf_ood.last_diagnostics["nli_triggered"] is False
    assert clf_ood.last_diagnostics["nli_pairs_evaluated"] == 0

    # (b) Ambiguous query -> triggers conditional NLI with <= nli_top_k * 2 pairs (<= 8),
    # and contradiction lowers score relative to entailment while neutral preserves bi score!
    ce_ent = _TrackingNLI("entail")
    ce_con = _TrackingNLI("contra")
    ce_neu = _TrackingNLI("neutral")
    base_kw = dict(
        bi_encoder=enc,
        nli_conditional=True,
        nli_top_k=4,
        nli_bi_floor=0.05,
        nli_bi_clear=0.99,
        ood_bi_floor=0.0,
    )
    clf_ent = CoarseToFineGraphClassifier(cross_encoder=ce_ent, **base_kw)
    clf_con = CoarseToFineGraphClassifier(cross_encoder=ce_con, **base_kw)
    clf_neu = CoarseToFineGraphClassifier(cross_encoder=ce_neu, **base_kw)

    q = "Practice Python unit testing with pytest"
    s_ent = clf_ent.score_nodes(q, tree=tree)
    s_con = clf_con.score_nodes(q, tree=tree)
    s_neu = clf_neu.score_nodes(q, tree=tree)
    assert clf_ent.last_diagnostics["nli_triggered"] is True
    assert 1 <= clf_ent.last_diagnostics["nli_pairs_evaluated"] <= 8
    top_id = clf_neu.last_diagnostics["shortlist"][0]
    assert s_ent.raw_scores[top_id] > s_neu.raw_scores[top_id] > s_con.raw_scores[top_id]


# ---------------------------------------------------------------------------
# 5. Default dev_cal Calibration & DualSystem Open-Set OOD Abstention
# ---------------------------------------------------------------------------


def test_default_calibration_and_dual_system_ood_abstention() -> None:
    cal = default_calibration_for("coarse_to_fine:onnx")
    assert cal is not None
    assert "dev_cal" in cal.source
    assert "holdout" not in cal.source
    assert cal.min_confidence is not None and 0.70 <= cal.min_confidence <= 0.90
    assert cal.applies_to(
        type("R", (), {"method": "coarse_to_fine:onnx"})()  # type: ignore[arg-type]
    )

    tree = SoulTreeView.load_default()

    class _OodStubS1:
        name = "ood-stub"

        def score_nodes(self, title: str, description: str = "", hint: str | None = None, tree: SoulTreeView | None = None) -> NodeScoringResult:
            assert tree is not None
            raw = {n.id: 0.0 for n in tree.nodes}
            raw["financial/bills-and-obligations"] = 0.26
            return NodeScoringResult(
                raw_scores=raw,
                coherent_scores=enforce_hierarchy_coherence(raw, tree),
                abstain_score=0.0,
                abstain_reason="ood_below_bi_floor",
                candidates_evaluated=8,
                method="coarse_to_fine:onnx",
            )

        def classify(self, *a, **kw):
            raise NotImplementedError

    # Without personal memory -> cleanly abstains with ood_below_bi_floor
    dual = DualSystemClassifier(
        system1=_OodStubS1(),
        calibration=Calibration(a=3.5, b=1.0, scorer="coarse_to_fine:onnx"),
        policy=DualSystemPolicy(auto_tag_threshold=0.78, min_raw_score_for_calibration=0.37),
    )
    res = dual.classify("Renew passport before international trip", tree=tree)
    assert res.method == "needs_context"
    assert res.abstain_reason == "ood_below_bi_floor"
    assert dual.last_top_candidates

    # With near-exact verified personal memory -> personal override still works!
    mem = DynamicKNNMemory(encoder=HashingTextEncoder(dim=256), min_similarity=0.35)
    mem.add_correction("Renew passport before international trip", node_ids=("financial/bills-and-obligations",))
    dual_mem = DualSystemClassifier(system1=_OodStubS1(), memory=mem)
    res_mem = dual_mem.classify("Renew passport before international trip", tree=tree)
    assert res_mem.method == "dual:system1+knn"
    assert res_mem.node_id == "financial/bills-and-obligations"


# ---------------------------------------------------------------------------
# 6. 137 -> 1,000 -> 5,000-Node Scale, Disk-Load, Incremental & OOD Stress Test
# ---------------------------------------------------------------------------


def test_5000_node_scale_disk_cache_incremental_and_ood_stress(tmp_path: Path) -> None:
    base_tree = SoulTreeView.load_default()
    tree_5k = _make_synthetic_scaled_tree(base_tree, 5000)
    assert tree_5k.total_nodes == 5000

    enc = HashingTextEncoder(dim=256)
    cache_dir = tmp_path / "scale_5k_cache"

    t_build0 = time.perf_counter()
    clf = CoarseToFineGraphClassifier(
        bi_encoder=enc,
        cross_encoder=None,
        cache_dir=cache_dir,
        ood_bi_floor=0.35,
        primary_threshold=0.36,
    )
    idx_5k = clf.get_index(tree_5k)
    full_build_ms = (time.perf_counter() - t_build0) * 1000.0
    assert idx_5k.num_nodes == 5000
    assert idx_5k.build_stats["mode"] == "full"

    # Warm query latency & pruning ratio at 5,000 nodes
    q_times: list[float] = []
    for q in (
        "Practice Python pytest unit tests",
        "Run a 5k tempo jog in the park",
        "Rebalance S&P 500 index ETF portfolio",
        "Practice Japanese hiragana flashcards",
        "Practice subtopic 120-4 drills",
    ):
        t0 = time.perf_counter()
        res = clf.score_nodes(q, tree=tree_5k)
        q_times.append((time.perf_counter() - t0) * 1000.0)
        assert res.diagnostics["prune_ratio"] >= 0.90

    median_q_ms = float(np.median(q_times))
    assert median_q_ms < 35.0 * LATENCY_SLACK, f"5k warm query too slow: {median_q_ms:.2f}ms"

    # Disk reload latency on 5,000 nodes (zero re-encoding)
    t_load0 = time.perf_counter()
    loaded = GraphSubtreeIndex.load(
        cache_dir,
        tree_5k,
        encoder_id=compute_encoder_id(enc),
    )
    disk_load_ms = (time.perf_counter() - t_load0) * 1000.0
    assert loaded is not None
    assert loaded.build_stats["mode"] == "disk_exact"
    assert loaded.build_stats["reembedded_nodes"] == 0
    assert disk_load_ms < 500.0 * LATENCY_SLACK, f"5k disk load too slow: {disk_load_ms:.2f}ms"

    # Incremental 5-node diff re-embed on 5,000-node tree
    mut_nodes = list(tree_5k.nodes)
    for k in range(5):
        orig = mut_nodes[k]
        mut_nodes[k] = TreeNode(
            id=orig.id,
            name=orig.name,
            category=orig.category,
            parent=orig.parent,
            path=orig.path,
            description=orig.description + f" incremental edit {k}",
            outcome=orig.outcome,
            includes=orig.includes,
            excludes=orig.excludes,
            examples=orig.examples,
        )
    tree_5k_v2 = SoulTreeView(name="scaled-5000-v2", version=2, roots=tree_5k.roots, nodes=tuple(mut_nodes))
    t_inc0 = time.perf_counter()
    inc_idx = GraphSubtreeIndex.update_incremental(loaded, tree_5k_v2, enc.encode)
    inc_ms = (time.perf_counter() - t_inc0) * 1000.0
    assert inc_idx.build_stats["mode"] == "incremental"
    assert inc_idx.build_stats["reembedded_nodes"] == 5
    assert inc_idx.build_stats["reused_nodes"] == 4995
    assert inc_ms < full_build_ms * 0.5, f"Incremental ({inc_ms:.1f}ms) not faster than full ({full_build_ms:.1f}ms)"

    # OOD stress on 5,000-node tree: no chore may link, and at most 5% may even name a node
    ood_queries = [
        "Buy AA batteries at hardware store",
        "Take out trash bins tonight",
        "Pick up dry cleaning before 6pm",
        "Water balcony succulents",
        "Vacuum living room rug",
        "Replace burnt porch lightbulb",
        "Drop off return parcel at UPS",
        "Get windshield wipers replaced",
        "Renew parking permit sticker",
        "Wash muddy doormat outside",
        "Defrost freezer compartment",
        "Mail birthday postcard to aunt",
        "Fold clean bedsheets and towels",
        "Schedule carpet steam cleaner",
        "Tighten loose kitchen cabinet hinge",
        "Buy garbage bags and dish soap",
        "Clean lint trap in clothes dryer",
        "Sweep fallen leaves from driveway",
        "Unclog bathroom sink drain",
        "Order replacement fridge water filter",
    ]
    fps = 0
    for ood_q in ood_queries:
        r = clf.classify(ood_q, tree=tree_5k)
        if r.path and r.method != "needs_context":
            fps += 1
            assert r.confidence < 0.65, f"{ood_q!r} would link to {r.node_id} at {r.confidence}"
    fp_rate = fps / len(ood_queries)
    assert fp_rate <= 0.05, f"5k OOD FP rate too high: {fps}/{len(ood_queries)} ({fp_rate:.1%})"


# ---------------------------------------------------------------------------
# 7. Optional Real ONNX Integration Check (runs when local ONNX assets exist)
# ---------------------------------------------------------------------------


def _find_local_nlp_dir() -> Path | None:
    for cand in (
        Path(__file__).resolve().parents[3] / ".omni-local" / "nlp",
        Path.home() / "omni-main" / ".omni-local" / "nlp",
    ):
        if (cand / "encoder.onnx").is_file() and (cand / "verifier.onnx").is_file():
            return cand
    return None


@pytest.mark.skipif(_find_local_nlp_dir() is None, reason="Local ONNX NLP assets not installed")
def test_real_onnx_ood_chores_abstain_and_crime_and_punishment_not_math(tmp_path: Path) -> None:
    nlp_dir = _find_local_nlp_dir()
    assert nlp_dir is not None
    tree = SoulTreeView.load_default()
    c2f = CoarseToFineGraphClassifier(nlp_dir=nlp_dir, device="cpu", cache_dir=tmp_path / "onnx_idx")
    dual = DualSystemClassifier(system1=c2f)

    # OOD chores must abstain cleanly (never lifted by NLI spikes!)
    for chore in (
        "Clean the kitchen and do laundry",
        "Renew passport before international trip",
        "Buy AA batteries at hardware store",
    ):
        res = dual.classify(chore, tree=tree)
        assert res.method == "needs_context", f"Expected abstain for {chore!r}, got {res.category}/{res.path} ({res.confidence})"

    # Crime and Punishment must NEVER classify as Mathematics!
    cp = dual.classify("Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky", tree=tree)
    assert cp.node_id != "mental/mathematics"
    assert "Mathematics" not in cp.path

    # Clear STEM domain reading must still auto-tag accurately!
    algo = dual.classify("Read a chapter of Introduction to Algorithms on dynamic programming", tree=tree)
    assert algo.node_id.startswith("mental/computer-science/algorithms")
    assert algo.confidence >= 0.78

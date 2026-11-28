"""Deterministic unit tests for memory.py and flat_discriminative.py."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

from utils.classifiers.base import SoulTreeView, TreeNode
from utils.classifiers.flat_discriminative import (
    ModernDiscriminativeClassifier,
    ONNXFlatMultiLabelClassifier,
    build_node_document,
    enforce_hierarchy_coherence,
    select_multilabel_nodes,
)
from utils.classifiers.memory import (
    DynamicKNNMemory,
    FeedbackMemoryStore,
    HashingTextEncoder,
)
from utils.classifiers.training import PrototypeHeadTrainer, TrainingConfig, TrainingExample


def _build_tree() -> SoulTreeView:
    nodes = [
        TreeNode("physical/movement", "Movement", "physical", None, ("Movement",), "General exercise and movement."),
        TreeNode("physical/movement/walking", "Walking", "physical", "physical/movement", ("Movement", "Walking"), "Low-impact walking."),
        TreeNode("physical/movement/hiking", "Hiking", "physical", "physical/movement", ("Movement", "Hiking"), "Mountain trail hiking."),
        TreeNode("mental/cs", "Computer Science", "mental", None, ("Computer Science",), "Software engineering."),
        TreeNode("mental/cs/python", "Python", "mental", "mental/cs", ("Computer Science", "Python"), "Python programming."),
        TreeNode("mental/cs/databases", "Databases", "mental", "mental/cs", ("Computer Science", "Databases"), "SQL and Postgres databases."),
        TreeNode("mental/writing", "Writing", "mental", None, ("Writing",), "Essays and blog writing."),
        TreeNode("financial/investing", "Investing", "financial", None, ("Investing",), "Stocks, ETFs, and portfolio."),
    ]
    return SoulTreeView(name="test-tree", roots=("physical", "mental", "financial"), nodes=nodes)


# ---------------------------------------------------------------------------
# memory.py tests
# ---------------------------------------------------------------------------


def test_feedback_memory_store_jsonl_postgres_and_tree_validation(tmp_path: Path) -> None:
    tree = _build_tree()
    jsonl_path = tmp_path / "feedback.jsonl"
    store = FeedbackMemoryStore(jsonl_path=jsonl_path)
    store.add_correction(
        "Write async FastAPI endpoint",
        node_ids=("mental/cs/python",),
        kind="correction",
    )
    store.add_correction(
        "Deprecated tag item",
        node_ids=("mental/legacy/old-tag",),
        kind="correction",
    )
    store.add_correction(
        "Remappable tag item",
        node_ids=("mental/old-writing",),
        kind="manual",
    )
    assert len(store) == 3

    # Reload from JSONL cleanly
    reloaded = FeedbackMemoryStore(jsonl_path=jsonl_path, tag_remap={"mental/old-writing": "mental/writing"})
    assert len(reloaded) == 3
    valid, stats = reloaded.validated_entries(tree)
    assert stats["kept"] == 2
    assert stats["remapped"] == 1
    assert stats["skipped_deprecated"] == 1
    resolved_ids = [nids for _, nids in valid]
    assert ("mental/cs/python",) in resolved_ids
    assert ("mental/writing",) in resolved_ids

    # Postgres classification_feedback loader (matches 007_classification_feedback.sql schema)
    fake_rows = [
        # Latest feedback row for task 10 should supersede older row for task 10
        {
            "id": 2,
            "task_id": 10,
            "kind": "correction",
            "corrected_category": "mental",
            "corrected_paths": [
                {"category": "mental", "path": ["Computer Science", "Python"]},
                {"category": "mental", "path": ["Computer Science", "Databases"]},
            ],
            "created_at": "2026-11-28T10:00:00Z",
            "title": "Optimize SQLAlchemy Postgres query in Python",
            "description": "",
        },
        {
            "id": 1,
            "task_id": 10,
            "kind": "manual",
            "corrected_category": "mental",
            "corrected_paths": [{"category": "mental", "path": ["Writing"]}],
            "created_at": "2026-11-27T10:00:00Z",
            "title": "Optimize SQLAlchemy Postgres query in Python",
            "description": "",
        },
    ]
    pg_store = FeedbackMemoryStore()
    added = pg_store.load_from_postgres(lambda sql, params: fake_rows, tree=tree)
    assert added == 1
    assert pg_store.entries[0].node_ids == ("mental/cs/python", "mental/cs/databases")


def test_feedback_memory_store_real_postgres_roundtrip(clean_db) -> None:
    """Verify load_from_postgres SQL against the real migrated classification_feedback schema."""
    import json as _json

    tree = SoulTreeView.load_default()
    row = clean_db.query(
        "INSERT INTO public.tasks (title, description, category) "
        "VALUES (%s, %s, 'mental') RETURNING id",
        ("Write async Python Postgres test", "Use pytest and psycopg2"),
    )[0]
    task_id = row["id"]
    clean_db.query(
        "INSERT INTO public.classification_feedback "
        "(task_id, kind, corrected_category, corrected_paths) "
        "VALUES (%s, 'correction', 'mental', %s::jsonb)",
        (
            task_id,
            _json.dumps(
                [
                    {"category": "mental", "path": ["Computer Science", "Python"]},
                    {"category": "mental", "path": ["Computer Science", "Databases"]},
                ]
            ),
        ),
    )

    store = FeedbackMemoryStore()
    added = store.load_from_postgres(clean_db, tree=tree)
    assert added == 1
    assert store.entries[0].title == "Write async Python Postgres test"
    assert set(store.entries[0].node_ids) == {
        "mental/computer-science/python",
        "mental/computer-science/databases",
    }


def test_dynamic_knn_memory_instant_adaptation_and_latency() -> None:
    tree = _build_tree()
    memory = DynamicKNNMemory(encoder=HashingTextEncoder(dim=256), min_similarity=0.30)

    # Empty store returns clean empty result
    empty = memory.query("Deploy Django app to Postgres", tree=tree)
    assert empty.knn_probs == {}
    assert empty.nearest_examples == []

    # Instant user correction with zero weight retraining
    memory.add_correction(
        "Refactor Alembic Postgres migration in Python",
        node_ids=("mental/cs/python", "mental/cs/databases"),
    )
    memory.add_correction(
        "Hike Mount Rainier skyline trail",
        node_ids=("physical/movement/hiking",),
    )

    t0 = time.perf_counter()
    res = memory.query("Refactor Alembic Postgres migration in Python", tree=tree)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0  # fast local matmul
    assert res.top_similarity >= 0.99
    assert res.knn_probs["mental/cs/python"] > 0.85
    assert res.knn_probs["mental/cs/databases"] > 0.85
    assert len(res.nearest_examples) >= 1
    assert res.nearest_examples[0].node_ids == ("mental/cs/python", "mental/cs/databases")


# ---------------------------------------------------------------------------
# flat_discriminative.py tests
# ---------------------------------------------------------------------------


def test_enforce_hierarchy_coherence_c_hmcnn_invariant() -> None:
    tree = _build_tree()
    raw = {
        "physical/movement": 0.20,
        "physical/movement/hiking": 0.91,
        "physical/movement/walking": 0.15,
        "mental/cs": 0.30,
        "mental/cs/python": 0.88,
        "mental/cs/databases": 0.77,
    }
    coh = enforce_hierarchy_coherence(raw, tree)
    assert coh["physical/movement"] == pytest.approx(0.91)
    assert coh["mental/cs"] == pytest.approx(0.88)
    for node in tree.nodes:
        if node.parent is not None:
            assert coh[node.parent] >= coh[node.id]


def test_select_multilabel_nodes_supports_same_root_cross_root_and_internal() -> None:
    tree = _build_tree()

    # 1. Same-root 2-tag (Python + Databases under mental/cs) — no softmax mutex collapse!
    same_root = enforce_hierarchy_coherence(
        {"mental/cs/python": 0.88, "mental/cs/databases": 0.82, "mental/cs": 0.40},
        tree,
    )
    selected_sr = select_multilabel_nodes(same_root, tree, primary_threshold=0.5, secondary_threshold=0.5)
    assert [n.id for n, _ in selected_sr] == ["mental/cs/python", "mental/cs/databases"]

    # 2. Cross-root 2-tag (Writing + Investing)
    cross_root = enforce_hierarchy_coherence(
        {"mental/writing": 0.85, "financial/investing": 0.79},
        tree,
    )
    selected_cr = select_multilabel_nodes(cross_root, tree, primary_threshold=0.5, secondary_threshold=0.5)
    assert [n.id for n, _ in selected_cr] == ["mental/writing", "financial/investing"]

    # 3. Internal parent node selected when parent is strong and all children are weak
    internal_only = enforce_hierarchy_coherence(
        {"physical/movement": 0.84, "physical/movement/walking": 0.12, "physical/movement/hiking": 0.15},
        tree,
    )
    selected_int = select_multilabel_nodes(internal_only, tree, primary_threshold=0.5, secondary_threshold=0.5)
    assert [n.id for n, _ in selected_int] == ["physical/movement"]

    # 4. Regression (#20.1): Above-gate parent (0.85) must NOT be suppressed by a child (0.70)
    #    that exceeds secondary_threshold (0.62) but fails primary_threshold (0.78).
    parent_above_child_below = enforce_hierarchy_coherence(
        {"physical/movement": 0.85, "physical/movement/walking": 0.70},
        tree,
    )
    selected_tier = select_multilabel_nodes(
        parent_above_child_below,
        tree,
        primary_threshold=0.78,
        secondary_threshold=0.62,
    )
    assert [n.id for n, _ in selected_tier] == ["physical/movement"]

    # 5. Regression (#20.1): Multi-level chain gp=0.85 -> p=0.79 -> leaf=0.72 picks p (>=0.78).
    deep_tree = SoulTreeView(
        name="deep-tree",
        roots=("mental",),
        nodes=[
            TreeNode("mental/lang", "Languages", "mental", None, ("Languages",)),
            TreeNode("mental/lang/ja", "Japanese", "mental", "mental/lang", ("Languages", "Japanese")),
            TreeNode("mental/lang/ja/kanji", "Kanji", "mental", "mental/lang/ja", ("Languages", "Japanese", "Kanji")),
        ],
    )
    deep_scores = enforce_hierarchy_coherence(
        {"mental/lang": 0.85, "mental/lang/ja": 0.79, "mental/lang/ja/kanji": 0.72},
        deep_tree,
    )
    selected_deep = select_multilabel_nodes(
        deep_scores,
        deep_tree,
        primary_threshold=0.78,
        secondary_threshold=0.62,
    )
    assert [n.id for n, _ in selected_deep] == ["mental/lang/ja"]

    # 6. secondary_min_ratio suppresses weaker generic secondary tags while preserving real 2-tag splits.
    unbalanced = enforce_hierarchy_coherence(
        {"mental/cs/python": 0.90, "mental/writing": 0.62},
        tree,
    )
    assert [
        n.id
        for n, _ in select_multilabel_nodes(
            unbalanced, tree, primary_threshold=0.50, secondary_threshold=0.50, secondary_min_ratio=0.85
        )
    ] == ["mental/cs/python"]
    balanced = enforce_hierarchy_coherence(
        {"mental/cs/python": 0.90, "mental/cs/databases": 0.82},
        tree,
    )
    assert [
        n.id
        for n, _ in select_multilabel_nodes(
            balanced, tree, primary_threshold=0.50, secondary_threshold=0.50, secondary_min_ratio=0.85
        )
    ] == ["mental/cs/python", "mental/cs/databases"]


def test_postgres_path_only_entry_remaps_renamed_node_via_slugified_id() -> None:
    """Regression (#20.6): Postgres corrected_paths without node_ids remap cleanly on rename."""
    tree = _build_tree()
    store = FeedbackMemoryStore(
        tag_remap={"mental/legacy-coding/python-old": "mental/cs/python"}
    )
    store.load_from_postgres(
        lambda sql, params: [
            {
                "id": 99,
                "task_id": 42,
                "kind": "correction",
                "corrected_category": "mental",
                "corrected_paths": [{"category": "mental", "path": ["Legacy Coding", "Python Old"]}],
                "created_at": "2026-11-28T10:00:00Z",
                "title": "Refactor legacy script",
                "description": "",
            }
        ],
        tree=tree,
    )
    valid, stats = store.validated_entries(tree)
    assert stats["kept"] == 1
    assert stats["remapped"] == 1
    assert valid[0][1] == ("mental/cs/python",)


def test_onnx_flat_multilabel_classifier_with_stub_encoders_and_excludes() -> None:
    tree = _build_tree()

    def stub_cross_encoder(pairs):
        scores = []
        for premise, hyp in pairs:
            p = premise.lower()
            h = hyp.lower()
            if "observe someone else" in h:
                scores.append(0.92 if "watched my cousin" in p else 0.05)
            elif "python" in p and "python" in h:
                scores.append(0.93)
            elif ("sql" in p or "postgres" in p) and ("sql" in h or "databases" in h):
                scores.append(0.89)
            elif "blog" in p and "writing" in h:
                scores.append(0.90)
            elif "etf" in p and "investing" in h:
                scores.append(0.86)
            else:
                scores.append(0.08)
        return np.asarray(scores, dtype=np.float32)

    clf = ONNXFlatMultiLabelClassifier(
        bi_encoder=HashingTextEncoder(dim=256),
        cross_encoder=stub_cross_encoder,
        top_k=8,
        bi_weight=0.35,
        cross_weight=0.65,
        primary_threshold=0.50,
        secondary_threshold=0.50,
        secondary_min_ratio=0.0,
    )

    # Same-root 2-tag prediction (Python + Databases)
    res_same = clf.classify("Write Python script to migrate Postgres SQL schema", tree=tree)
    all_ids = [res_same.node_id, *(s.node_id for s in res_same.secondary)]
    assert set(all_ids) == {"mental/cs/python", "mental/cs/databases"}

    # Cross-root 2-tag prediction (Writing + Investing)
    res_cross = clf.classify("Write a blog post analyzing ETF investing strategies", tree=tree)
    all_cross_ids = [res_cross.node_id, *(s.node_id for s in res_cross.secondary)]
    assert set(all_cross_ids) == {"mental/writing", "financial/investing"}

    # Regex abstention (negation)
    res_neg = clf.classify("Don't study Python tonight", tree=tree)
    assert res_neg.method == "needs_context"
    assert res_neg.abstain_reason == "negated_intent"

    # Cross-encoder observer abstention
    res_obs = clf.classify("Watched my cousin run a marathon", tree=tree)
    assert res_obs.method == "needs_context"

    # Contrastive document builder picks up optional OMNI-39 includes/excludes dynamically
    @dataclass(frozen=True)
    class RubricNode(TreeNode):
        includes: tuple[str, ...] = ()
        excludes: tuple[str, ...] = ()

    rnode = RubricNode(
        id="mental/cs/python",
        name="Python",
        category="mental",
        parent="mental/cs",
        path=("Computer Science", "Python"),
        description="Python programming.",
        includes=("pytest", "fastapi"),
        excludes=("snake pet care",),
    )
    pos_doc, neg_doc = build_node_document(rnode)
    assert "Includes: pytest; fastapi" in pos_doc
    assert "snake pet care" in neg_doc


def test_modern_discriminative_classifier_prototype_head_and_optional_imports(tmp_path: Path) -> None:
    tree = _build_tree()
    enc = HashingTextEncoder(dim=256)
    examples = [
        TrainingExample("Write Python async generator", node_ids=("mental/cs/python",)),
        TrainingExample("Rebalance ETF index portfolio", node_ids=("financial/investing",)),
    ]
    PrototypeHeadTrainer(encoder=enc).train(
        tree,
        examples,
        tmp_path / "proto",
        TrainingConfig(device="cpu", epochs=100, learning_rate=0.4),
    )
    modern_proto = ModernDiscriminativeClassifier(
        mode="prototype_head",
        artifact_dir=tmp_path / "proto",
        encoder=enc,
        device="cpu",
        primary_threshold=0.40,
    )
    res = modern_proto.classify("Write Python async generator", tree=tree)
    assert res.node_id == "mental/cs/python"

    # Optional gliclass / sentence_transformers fail with actionable ImportError only when invoked
    gliclass_clf = ModernDiscriminativeClassifier(mode="gliclass", device="cpu")
    with mock.patch.dict(sys.modules, {"gliclass": None}):
        with pytest.raises(ImportError, match="pip install gliclass"):
            gliclass_clf.classify("Write Python code", tree=tree)

    hf_clf = ModernDiscriminativeClassifier(mode="hf_reranker", device="cpu")
    with mock.patch.dict(sys.modules, {"sentence_transformers": None}):
        with pytest.raises(ImportError, match="pip install sentence-transformers"):
            hf_clf.classify("Write Python code", tree=tree)

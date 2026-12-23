"""Regression tests for OMNI-55 (Card E): LocalHybridScorer lexical fixes,
stop_prob inflation guard, semantic.py CoreML int8 guard, and _onnx_boosts caching.
"""

from __future__ import annotations

import numpy as np
import pytest

import utils.semantic as sem
from utils.classifiers.eval import gold_slots
from utils.classifiers.flat_fusion import FlatFusionClassifier
from utils.classifiers import HierarchicalClassifier, LocalHybridScorer, SoulTreeView
from utils.classifiers.backends import (
    _CONCEPT_SYNONYMS,
    Choice,
    expand_tokens_with_synonyms,
    tokenize,
)
from utils.classifiers.eval import REAL_BENCHMARK_PATH, evaluate, load_benchmark


# ---------------------------------------------------------------------------
# 1. Root-name self-contamination removal from _CONCEPT_SYNONYMS
# ---------------------------------------------------------------------------

def test_concept_synonyms_never_inject_root_names():
    root_names = {"mental", "physical", "financial", "social"}
    offenders = {
        key: [v for v in vals if v.casefold() in root_names]
        for key, vals in _CONCEPT_SYNONYMS.items()
        if any(v.casefold() in root_names for v in vals)
    }
    assert offenders == {}, f"Root names must not appear in _CONCEPT_SYNONYMS values: {offenders}"

    expanded = expand_tokens_with_synonyms(["read", "chapter", "book"])
    assert "mental" not in expanded
    assert "learning" not in expanded


# ---------------------------------------------------------------------------
# 2. Bare numeral filtering & generic action/structure verb discounting
# ---------------------------------------------------------------------------

def test_tokenize_filters_bare_numerals_but_keeps_alphanumeric_terms():
    toks = tokenize("Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky")
    assert "1" not in toks
    assert "chapter" in toks and "dostoevsky" in toks

    eq_toks = tokenize("Solve x - y = 1 and ln(1 + x) = 2")
    assert "1" not in eq_toks and "2" not in eq_toks

    # Domain alphanumeric tokens (401k, 5k, w2) must be preserved.
    alnum_toks = tokenize("Run a 5k and bump 401k and gather w2 forms")
    assert {"5k", "401k", "w2"} <= set(alnum_toks)

    # remove_stopwords=False preserves raw tokens including bare numerals.
    raw_toks = tokenize("Chapter 1", remove_stopwords=False)
    assert "1" in raw_toks


def test_generic_action_bigrams_do_not_hijack_but_domain_bigrams_are_preserved():
    scorer = LocalHybridScorer()
    choices = [
        Choice(
            id="mental/mathematics",
            label="Mathematics",
            description="Quantitative proofs and problem solving.",
            examples=("Read a chapter on mathematical problem-solving heuristics",),
            child_names=("Algebra", "Arithmetic and Number Sense"),
            local_hints=("Mental calculation", "Mental math drills", "Solve x - y = 1"),
        ),
        Choice(
            id="mental/reading-and-research",
            label="Reading and Research",
            description="Reading books, history, philosophy, classics, and deep-dive research.",
            examples=("Read a book", "Finish two chapters of a world history biography"),
            includes=("Reading non-fiction or literary books (history, biography, philosophy, classics)",),
        ),
        Choice(
            id="mental/computer-science",
            label="Computer Science",
            description="Algorithms, software engineering, and systems.",
            examples=("Study dynamic programming algorithms",),
            child_names=("Algorithms",),
            local_hints=("Dynamic programming and graph algorithms",),
        ),
    ]

    # Generic "Read Chapter 1 ..." must NOT be hijacked by Mathematics via ("read", "chapter") + "1" + "mental".
    crime_scores = scorer.score_choices(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        choices,
    )
    assert crime_scores["mental/reading-and-research"] > crime_scores["mental/mathematics"]
    assert crime_scores["mental/mathematics"] < 0.25

    # Domain-specific reading ("dynamic programming", "Algorithms") must still route to CS.
    algo_scores = scorer.score_choices(
        "Read a chapter of Introduction to Algorithms on dynamic programming",
        choices,
    )
    assert algo_scores["mental/computer-science"] > algo_scores["mental/reading-and-research"]
    assert algo_scores["mental/computer-science"] >= 0.65


# ---------------------------------------------------------------------------
# 3. Structural leaf-pillar parity & Crime and Punishment / Algorithms E2E
# ---------------------------------------------------------------------------

def test_single_node_leaf_pillar_is_not_capped_below_multi_child_siblings():
    scorer = LocalHybridScorer()
    leaf_pillar = Choice(
        id="mental/reading-and-research",
        label="Reading and Research",
        description="Reading books, history, philosophy, biographies, classics.",
        examples=("Read a book", "Finish two chapters of a world history biography"),
        includes=("Reading non-fiction or literary books (history, biography, philosophy, classics)",),
    )
    branch_pillar = Choice(
        id="mental/languages",
        label="Languages",
        description="Practicing and acquiring human languages.",
        examples=("Read a short novel chapter in French",),
        child_names=("French", "Spanish"),
        local_hints=("French vocabulary", "Spanish grammar", "Read a short novel chapter in French"),
    )
    scores = scorer.score_choices(
        "Read classic literary biography on ancient philosophy",
        [leaf_pillar, branch_pillar],
    )
    # Leaf pillar had direct_component capped at 0.36 before OMNI-55; now reaches parity.
    assert scores["mental/reading-and-research"] >= 0.60
    assert scores["mental/reading-and-research"] > scores["mental/languages"]


def test_label_idf_not_diluted_by_descendant_hint_dumps():
    """Growing unrelated sibling subtrees with generic verbs in local_hints must not crush a pillar's label match."""
    scorer = LocalHybridScorer()
    target = Choice(
        id="mental/reading-and-research",
        label="Reading and Research",
        description="Reading books, classics, history, and research.",
        examples=("Read a book", "Finish two chapters of a biography"),
        child_names=("Literary Fiction", "History"),
        local_hints=("Literary Fiction Read a classic novel", "History Read historical primary sources"),
    )
    siblings = [target]
    for i in range(16):
        siblings.append(
            Choice(
                id=f"mental/pillar-{i}",
                label=f"Specialty Pillar {i}",
                description=f"Domain {i} fundamentals and practice.",
                examples=(f"Practice specialty {i} technique",),
                child_names=(f"Subtopic {i}",),
                local_hints=(f"Subtopic {i} Read a reference manual and chapter on specialty {i}",),
            )
        )
    scores = scorer.score_choices(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        siblings,
        context={"level": 1, "scope": "mental", "title": "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky"},
    )
    assert scores["mental/reading-and-research"] >= 0.35
    assert scores["mental/reading-and-research"] > max(
        v for k, v in scores.items() if k != "mental/reading-and-research"
    )


def test_crime_and_punishment_never_routes_to_mathematics_and_algorithms_preserved():
    tree = SoulTreeView.load_default()
    clf = HierarchicalClassifier("local", multi_root=True)

    # 1. Title-only: must NOT route to Mathematics (clean abstain or Reading and Research).
    r_title = clf.classify(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        tree=tree,
    )
    assert "Mathematics" not in r_title.path
    assert all("Mathematics" not in s.path for s in r_title.secondary)
    assert r_title.method == "needs_context" or r_title.path[0] == "Reading and Research"

    # 2. Short description "Read book": must NOT route to Mathematics or clear gate wrongly.
    r_short = clf.classify(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        description="Read book",
        tree=tree,
    )
    assert "Mathematics" not in r_short.path
    assert all("Mathematics" not in s.path for s in r_short.secondary)
    assert r_short.method == "needs_context" or r_short.path[0] == "Reading and Research"

    # 3. Literary description: routes cleanly to Reading and Research.
    r_lit = clf.classify(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        description="Start reading Dostoevsky's classic novel",
        tree=tree,
    )
    assert r_lit.category == "mental"
    assert r_lit.path[:1] == ["Reading and Research"]
    assert all("Mathematics" not in s.path for s in r_lit.secondary)

    # 4. Explicit mental hint: routes cleanly to Reading and Research (NOT Mathematics!).
    r_hint = clf.classify(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        hint="mental",
        tree=tree,
    )
    assert r_hint.category == "mental"
    assert r_hint.path[:1] == ["Reading and Research"]

    # 5. Domain-specific reading MUST still route to Computer Science -> Algorithms.
    r_algo = clf.classify(
        "Read a chapter of Introduction to Algorithms on dynamic programming",
        tree=tree,
    )
    assert r_algo.category == "mental"
    assert r_algo.path[:2] == ["Computer Science", "Algorithms"]
    assert r_algo.confidence >= 0.65
    assert r_algo.secondary == ()


# ---------------------------------------------------------------------------
# 4. stop_prob confidence inflation fix & secondary_min_ratio in HierarchicalClassifier
# ---------------------------------------------------------------------------

def test_stop_prob_does_not_inflate_weak_parent_match_past_gate():
    tree = SoulTreeView.from_catalog()

    class WeakParentNoChildScorer:
        name = "stub"

        def score_choices(self, task_text, choices, *, context=None):
            scope = (context or {}).get("scope")
            if scope == "roots":
                return {"mental": 0.53, "physical": 0.05, "financial": 0.05, "social": 0.05}
            if scope == "mental":
                return {c.id: (0.55 if c.id == "mental/computer-science" else 0.05) for c in choices}
            # No child matches at L2 (best_score=0.08 < 0.30).
            # Previously stop_prob = 1.0 - 0.08 = 0.92 inflated confidence above 0.55!
            return {c.id: 0.08 for c in choices}

    weak = HierarchicalClassifier(WeakParentNoChildScorer(), enable_catalog_fastpath=False).classify(
        "Ambiguous technical reading",
        tree=tree,
    )
    assert weak.path == ["Computer Science"]
    assert weak.confidence <= 0.55
    assert weak.confidence < 0.65

    class StrongParentNoChildScorer:
        name = "stub"

        def score_choices(self, task_text, choices, *, context=None):
            scope = (context or {}).get("scope")
            if scope == "roots":
                return {"physical": 0.88, "mental": 0.05, "financial": 0.05, "social": 0.05}
            if scope == "physical":
                return {c.id: (0.85 if c.id == "physical/strength-training" else 0.05) for c in choices}
            return {c.id: 0.05 for c in choices}

    strong = HierarchicalClassifier(StrongParentNoChildScorer(), enable_catalog_fastpath=False).classify(
        "Full body strength workout",
        tree=tree,
    )
    assert strong.path == ["Strength Training"]
    assert strong.confidence >= 0.78
    assert strong.confidence > weak.confidence + 0.25


def test_explicit_abstain_at_child_level_cannot_inflate_weak_parent():
    tree = SoulTreeView.from_catalog()

    class WeakParentExplicitStopScorer:
        name = "stub"

        def score_choices(self, task_text, choices, *, context=None):
            scope = (context or {}).get("scope")
            if scope == "roots":
                return {"physical": 0.50, "mental": 0.10, "abstain": 0.10}
            if scope == "physical":
                return {"physical/strength-training": 0.50, "abstain": 0.10}
            return {"physical/strength-training/deadlifts": 0.02, "abstain": 0.95}

    res = HierarchicalClassifier(WeakParentExplicitStopScorer(), enable_catalog_fastpath=False).classify(
        "Uncertain workout",
        tree=tree,
    )
    assert res.path == ["Strength Training"]
    assert res.confidence <= 0.50


def test_secondary_min_ratio_suppresses_weak_phantom_secondary_tags():
    tree = SoulTreeView.from_catalog()

    class UnbalancedTwoRootScorer:
        name = "stub"

        def score_choices(self, task_text, choices, *, context=None):
            scope = (context or {}).get("scope")
            if scope == "roots":
                return {"physical": 0.86, "mental": 0.55, "financial": 0.05, "social": 0.05}
            if scope == "physical":
                return {c.id: (0.88 if c.id == "physical/strength-training" else 0.05) for c in choices}
            if scope == "physical/strength-training":
                return {c.id: (0.90 if c.id == "physical/strength-training/deadlifts" else 0.05) for c in choices}
            if scope == "mental":
                return {c.id: (0.52 if c.id == "mental/computer-science" else 0.05) for c in choices}
            if scope == "mental/computer-science":
                return {c.id: (0.50 if c.id == "mental/computer-science/python" else 0.05) for c in choices}
            return {c.id: 0.05 for c in choices}

    res = HierarchicalClassifier(
        UnbalancedTwoRootScorer(),
        multi_root=True,
        enable_catalog_fastpath=False,
    ).classify("Heavy deadlifts", tree=tree)
    assert res.category == "physical"
    assert res.path == ["Strength Training", "Deadlifts"]
    assert res.secondary == ()


# ---------------------------------------------------------------------------
# 5. semantic.py CoreML dynamic-int8 guard & LocalHybridScorer _onnx_boosts cache
# ---------------------------------------------------------------------------

def test_semantic_coreml_dynamic_int8_guard(tmp_path, monkeypatch):
    int8_model = tmp_path / "encoder_int8.onnx"
    int8_model.write_bytes(b"\x08\x07headerDynamicQuantizeLinearfooter")
    matmul_int8 = tmp_path / "verifier_int8.onnx"
    matmul_int8.write_bytes(b"prefixMatMulIntegersuffix")
    fp32_model = tmp_path / "encoder_fp32.onnx"
    fp32_model.write_bytes(b"standard_fp32_matmul_graph")

    assert sem._is_dynamic_int8_onnx(int8_model) is True
    assert sem._is_dynamic_int8_onnx(matmul_int8) is True
    assert sem._is_dynamic_int8_onnx(fp32_model) is False
    assert sem._is_dynamic_int8_onnx(tmp_path / "missing.onnx") is False

    monkeypatch.delenv("ATMA_ONNX_PROVIDERS", raising=False)
    avail = ["CoreMLExecutionProvider", "CPUExecutionProvider"]

    # Auto mode strips CoreML on dynamic-int8 ONNX graphs, keeps it on fp32.
    assert sem.resolve_onnx_providers(avail, model_path=int8_model) == ["CPUExecutionProvider"]
    assert sem.resolve_onnx_providers(avail, model_path=matmul_int8) == ["CPUExecutionProvider"]
    assert sem.resolve_onnx_providers(avail, model_path=fp32_model) == [
        "CoreMLExecutionProvider",
        "CPUExecutionProvider",
    ]

    # Explicit ATMA_ONNX_PROVIDERS override is still respected.
    monkeypatch.setenv("ATMA_ONNX_PROVIDERS", "CoreMLExecutionProvider")
    assert sem.resolve_onnx_providers(avail, model_path=int8_model) == ["CoreMLExecutionProvider"]

    # Network.__init__ skips CoreML directly on dynamic-int8 weights without failing first.
    monkeypatch.delenv("ATMA_ONNX_PROVIDERS", raising=False)
    seen_providers: list[list[str]] = []

    class DummyTokenizer:
        def enable_padding(self, **_kw):
            pass

        def enable_truncation(self, **_kw):
            pass

    def fake_session(_path, _options, providers):
        seen_providers.append(list(providers))
        return object()

    monkeypatch.setattr(sem.Tokenizer, "from_file", lambda _p: DummyTokenizer())
    monkeypatch.setattr(sem.ort, "get_available_providers", lambda: avail)
    monkeypatch.setattr(sem.ort, "InferenceSession", fake_session)

    net = sem.Network(tmp_path, "encoder_int8.onnx", "tokenizer.json")
    assert seen_providers == [["CPUExecutionProvider"]]
    assert net.providers == ["CPUExecutionProvider"]


def test_local_hybrid_scorer_caches_onnx_choice_embeddings(tmp_path, monkeypatch):
    encode_calls: list[list[str]] = []

    class RecordingEncoder:
        def __init__(self, _directory):
            pass

        def encode(self, texts):
            encode_calls.append(list(texts))
            # Deterministic normalized vectors per text length/hash.
            vecs = []
            for idx, txt in enumerate(texts):
                v = np.array([1.0, float((len(txt) % 7) + 1), float(idx + 1), 0.5], dtype=np.float32)
                vecs.append(v / np.linalg.norm(v))
            return np.stack(vecs)

    monkeypatch.setattr(sem, "SemanticClassifier", RecordingEncoder)
    (tmp_path / "encoder.onnx").write_bytes(b"stub")

    scorer = LocalHybridScorer(nlp_dir=tmp_path)
    choices = [
        Choice(id="physical", label="physical", description="Exercise and health"),
        Choice(id="mental", label="mental", description="Learning and cognition"),
        Choice(id="financial", label="financial", description="Money and taxes"),
    ]

    # Cold call encodes task + all 3 choices (4 texts).
    scores1 = scorer.score_choices("Lift weights", choices)
    assert len(scores1) == 3
    assert len(encode_calls) == 1
    assert len(encode_calls[0]) == 4

    # Warm call with same choices encodes ONLY the new task_text (1 text)!
    scores2 = scorer.score_choices("File quarterly taxes", choices)
    assert len(scores2) == 3
    assert len(encode_calls) == 2
    assert encode_calls[1] == ["File quarterly taxes"]

    # Modifying one choice's description invalidates only that choice (2 texts: task + updated choice).
    updated_choices = [
        choices[0],
        Choice(id="mental", label="mental", description="Updated description for mental"),
        choices[2],
    ]
    scorer.score_choices("Study calculus", updated_choices)
    assert len(encode_calls) == 3
    assert len(encode_calls[2]) == 2
    assert encode_calls[2][0] == "Study calculus"


# ---------------------------------------------------------------------------
# 6. Holdout auto-tag precision regression gate on benchmark_real.json
# ---------------------------------------------------------------------------

def test_default_backend_holdout_auto_tag_precision_meets_target_without_a_model():
    """What an install with no model links on its own must be right at least 80% of the time.

    A tag under the expected node counts as right: cases written before a node had children name
    the node, and its more specific child is a better answer.
    """
    tree = SoulTreeView.load_default()
    cases = [c for c in load_benchmark(REAL_BENCHMARK_PATH) if c.get("split") == "holdout" and not c.get("expect_abstain")]
    assert len(cases) >= 900
    clf = FlatFusionClassifier()
    gated = []
    for case in cases:
        result = clf.classify(case["title"], case.get("description") or "", tree=tree)
        if result.path and result.confidence >= 0.65:
            gated.append(any(result.category == cat and tuple(result.path[: len(path)]) == tuple(path)
                             for slot in gold_slots(case) for cat, path in slot))
    assert len(gated) >= 0.40 * len(cases), f"Unexpectedly low coverage @ 0.65: {len(gated)}/{len(cases)}"
    precision = sum(gated) / len(gated)
    assert precision >= 0.80, f"auto-tag precision @ 0.65 regressed: {precision:.3f} ({len(gated)} gated)"

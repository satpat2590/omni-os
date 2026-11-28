"""System-1 flat multi-label discriminative classifiers with C-HMCNN hierarchy coherence.

Eliminates softmax root-mutex collapse by scoring candidate Soul Tree nodes independently,
then enforcing the C-HMCNN hierarchical max-constraint (``P(parent) >= max(P(children))``)
and selecting 1 or 2 non-redundant leaf/internal tags across either different roots or the
same root.

Includes:
- ``enforce_hierarchy_coherence`` & ``select_multilabel_nodes``
- ``ONNXFlatMultiLabelClassifier`` (zero-new-deps using pinned MiniLM bi-encoder +
  DeBERTa-v3-xsmall NLI cross-encoder through ``runtime.py``'s hardware-agnostic ONNX EP cascade)
- ``ModernDiscriminativeClassifier`` (pluggable hardware-agnostic wrapper for GLiClass,
  HuggingFace/SentenceTransformers bi-encoder + cross-encoder rerankers, or locally trained
  ``PrototypeHeadTrainer`` artifacts on CUDA / ROCm / MPS / CPU)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .backends import detect_abstention_signal
from .base import (
    ClassificationResult,
    DrillStep,
    SoulTreeView,
    TreeNode,
    register_classifier,
)
from .memory import HashingTextEncoder, TextEncoder, format_input_text
from .runtime import compute_tree_hash, create_onnx_session, detect_compute_device


# ---------------------------------------------------------------------------
# C-HMCNN Hierarchy Coherence & Multi-Label Selection
# ---------------------------------------------------------------------------


def enforce_hierarchy_coherence(
    scores: Mapping[str, float],
    tree: SoulTreeView,
) -> dict[str, float]:
    """Enforce the C-HMCNN max-constraint: ``P(parent) = max(P(parent), max_child P(child))``.

    Evaluates bottom-up from deepest leaves to top-level nodes so parent-child
    inconsistencies (where a child has higher probability than its ancestor) are
    mathematically impossible.
    """
    coherent: dict[str, float] = {
        node.id: max(0.0, min(1.0, float(scores.get(node.id, 0.0))))
        for node in tree.nodes
    }
    # Deepest nodes first guarantees every child is finalized before its parent.
    ordered = sorted(tree.nodes, key=lambda n: len(n.path), reverse=True)
    for node in ordered:
        if node.parent is not None and node.parent in coherent:
            child_score = coherent[node.id]
            if child_score > coherent[node.parent]:
                coherent[node.parent] = child_score
    return coherent


def _is_ancestor(ancestor_id: str, node: TreeNode, tree: SoulTreeView) -> bool:
    cur = node.parent
    while cur is not None:
        if cur == ancestor_id:
            return True
        parent = tree.get_node(cur)
        cur = parent.parent if parent is not None else None
    return False


def select_multilabel_nodes(
    coherent_scores: Mapping[str, float],
    tree: SoulTreeView,
    *,
    primary_threshold: float = 0.45,
    secondary_threshold: float = 0.45,
    max_tags: int = 2,
    specificity_ratio: float = 0.78,
    allow_same_root_multi: bool = True,
) -> list[tuple[TreeNode, float]]:
    """Select up to ``max_tags`` non-redundant Soul Tree nodes from coherent probabilities.

    - Supports 1-tag and 2-tag outputs across BOTH different roots and the same root
      (e.g., two distinct leaves under ``mental``).
    - Never returns both an ancestor and its descendant as separate tags: when a child
      passes the threshold (or reaches ``specificity_ratio * parent_score``), the child
      represents that branch; when a parent is strong but all children are weak, the
      internal parent node is selected cleanly.
    """
    if max_tags <= 0 or not coherent_scores:
        return []

    scored_nodes: list[tuple[TreeNode, float]] = []
    for node in tree.nodes:
        val = float(coherent_scores.get(node.id, 0.0))
        if val > 0.0:
            scored_nodes.append((node, val))
    if not scored_nodes:
        return []

    # Step 1: Identify candidate "frontier" nodes — nodes that are above threshold and do
    # not have a descendant qualifying for the same threshold tier that explains their score.
    min_cut = min(primary_threshold, secondary_threshold)
    hi_cut = max(primary_threshold, secondary_threshold)
    frontier: list[tuple[TreeNode, float]] = []
    for node, score in scored_nodes:
        if score < min_cut:
            continue
        descendants = tree.descendants_of(node.category, node.id)
        if descendants:
            # A node meeting the higher tier (e.g. primary_threshold) may only be suppressed
            # by a descendant that also meets that tier, preventing above-gate parents from
            # being dropped in favor of a below-gate child (or multi-level suppression chains).
            tier_cut = hi_cut if score >= hi_cut else min_cut
            best_desc_score = max(float(coherent_scores.get(d.id, 0.0)) for d in descendants)
            if best_desc_score >= tier_cut and best_desc_score >= score * specificity_ratio:
                continue
        frontier.append((node, score))

    # Rank by highest score, breaking ties by deeper specificity then deterministic id.
    frontier.sort(key=lambda item: (-item[1], -len(item[0].path), item[0].id))

    selected: list[tuple[TreeNode, float]] = []
    for node, score in frontier:
        req_threshold = primary_threshold if not selected else secondary_threshold
        if score < req_threshold:
            continue
        if not allow_same_root_multi and any(s.category == node.category for s, _ in selected):
            continue
        # Ensure no ancestor/descendant duplication in the selected tag set.
        if any(
            _is_ancestor(prev.id, node, tree) or _is_ancestor(node.id, prev, tree)
            for prev, _ in selected
        ):
            continue
        selected.append((node, score))
        if len(selected) >= max_tags:
            break

    return selected


# ---------------------------------------------------------------------------
# Contrastive Node Document Builder (supports OMNI-39 includes/excludes)
# ---------------------------------------------------------------------------


def build_node_document(node: TreeNode, tree: SoulTreeView | None = None) -> tuple[str, str]:
    """Build ``(positive_doc, negative_doc)`` for a Soul Tree node.

    Reads optional ``includes`` and ``excludes`` fields via ``getattr`` so it stays
    100% compatible with current ``TreeNode`` and automatically leverages rubric fields
    when present.
    """
    path_label = " / ".join((node.category, *node.path))
    parts: list[str] = [node.name, path_label]
    if node.description:
        parts.append(node.description)
    if node.outcome:
        parts.append(node.outcome)

    includes = getattr(node, "includes", None) or ()
    if isinstance(includes, str):
        includes = (includes,)
    if includes:
        parts.append("Includes: " + "; ".join(str(x) for x in includes if str(x).strip()))

    if node.examples:
        parts.append("Examples: " + "; ".join(node.examples[:5]))

    excludes = getattr(node, "excludes", None) or ()
    if isinstance(excludes, str):
        excludes = (excludes,)
    neg_parts = [str(x).strip() for x in excludes if str(x).strip()]
    negative_doc = "; ".join(neg_parts)
    return ". ".join(p for p in parts if p), negative_doc


def build_node_hypotheses(node: TreeNode) -> tuple[str, ...]:
    """Construct concise NLI entailment hypotheses for independent multi-label verification."""
    hyps: list[str] = []
    if node.outcome:
        hyps.append(node.outcome)
    if node.description:
        hyps.append(f"This is about {node.name}: {node.description}")
    else:
        hyps.append(f"This is about {node.name} ({node.category}).")
    includes = getattr(node, "includes", None) or ()
    if isinstance(includes, str):
        includes = (includes,)
    if includes:
        hyps.append(f"This involves {'; '.join(str(x) for x in includes[:3])}.")
    elif node.examples:
        hyps.append(f"I intend to {node.examples[0].lower()}.")
    return tuple(dict.fromkeys(hyps))


# ---------------------------------------------------------------------------
# Shared Scoring Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NodeScoringResult:
    """Rich System-1 output carrying coherent probabilities across all tree nodes."""

    raw_scores: dict[str, float]
    coherent_scores: dict[str, float]
    abstain_score: float = 0.0
    abstain_reason: str | None = None
    candidates_evaluated: int = 0
    method: str = "flat"
    diagnostics: dict[str, Any] = field(default_factory=dict)


def result_from_node_scores(
    scoring: NodeScoringResult,
    tree: SoulTreeView,
    *,
    primary_threshold: float = 0.45,
    secondary_threshold: float = 0.45,
    max_tags: int = 2,
    abstain_threshold: float = 0.65,
    specificity_ratio: float = 0.78,
    allow_same_root_multi: bool = True,
    top_k_trace: int = 8,
) -> ClassificationResult:
    """Convert a ``NodeScoringResult`` into a standard ``ClassificationResult``."""
    top_ranked = sorted(
        scoring.coherent_scores.items(),
        key=lambda kv: (-kv[1], kv[0]),
    )[:top_k_trace]
    top_scores_map = {nid: round(float(score), 4) for nid, score in top_ranked}

    if scoring.abstain_score >= abstain_threshold:
        reason = scoring.abstain_reason or "abstain_signal"
        trace = [
            DrillStep(
                level=0,
                scope="flat_multilabel",
                candidates_count=scoring.candidates_evaluated,
                chosen=None,
                score=round(float(scoring.abstain_score), 4),
                scores=top_scores_map,
                reason=f"abstain:{reason}",
            )
        ]
        return ClassificationResult(
            category="unclassified",
            path=[],
            node_id=None,
            confidence=round(float(scoring.abstain_score), 4),
            method="needs_context",
            trace=trace,
            abstain_reason=reason,
            candidates_evaluated=scoring.candidates_evaluated,
            tree_name=tree.name,
        )

    selected = select_multilabel_nodes(
        scoring.coherent_scores,
        tree,
        primary_threshold=primary_threshold,
        secondary_threshold=secondary_threshold,
        max_tags=max_tags,
        specificity_ratio=specificity_ratio,
        allow_same_root_multi=allow_same_root_multi,
    )
    if not selected:
        top_score = top_ranked[0][1] if top_ranked else 0.0
        trace = [
            DrillStep(
                level=0,
                scope="flat_multilabel",
                candidates_count=scoring.candidates_evaluated,
                chosen=None,
                score=round(float(top_score), 4),
                scores=top_scores_map,
                reason="below_threshold",
            )
        ]
        return ClassificationResult(
            category="unclassified",
            path=[],
            node_id=None,
            confidence=round(float(top_score), 4),
            method="needs_context",
            trace=trace,
            abstain_reason=scoring.abstain_reason or "low_confidence",
            candidates_evaluated=scoring.candidates_evaluated,
            tree_name=tree.name,
        )

    primary_node, primary_score = selected[0]
    secondary_results = tuple(
        ClassificationResult(
            category=node.category,
            path=list(node.path),
            node_id=node.id,
            confidence=round(float(score), 4),
            method=scoring.method,
            trace=[],
            candidates_evaluated=scoring.candidates_evaluated,
            tree_name=tree.name,
        )
        for node, score in selected[1:]
    )
    trace = [
        DrillStep(
            level=0,
            scope="flat_multilabel",
            candidates_count=scoring.candidates_evaluated,
            chosen=primary_node.id,
            score=round(float(primary_score), 4),
            scores=top_scores_map,
            reason=f"selected:{len(selected)}",
        )
    ]
    return ClassificationResult(
        category=primary_node.category,
        path=list(primary_node.path),
        node_id=primary_node.id,
        confidence=round(float(primary_score), 4),
        method=scoring.method,
        trace=trace,
        abstain_reason=None,
        candidates_evaluated=scoring.candidates_evaluated,
        tree_name=tree.name,
        secondary=secondary_results,
    )


# ---------------------------------------------------------------------------
# Hardware-Agnostic ONNX Runtime Network Helpers
# ---------------------------------------------------------------------------


def _entailment_prob_from_logits(logits: np.ndarray) -> np.ndarray:
    """Convert 3-class NLI logits [contradiction, entailment, neutral] or 1-logit to prob."""
    arr = np.asarray(logits, dtype=np.float64)
    if arr.ndim == 1:
        # Sigmoid for binary/regression cross-encoders
        return 1.0 / (1.0 + np.exp(-np.clip(arr, -30.0, 30.0)))
    if arr.shape[1] == 1:
        return 1.0 / (1.0 + np.exp(-np.clip(arr[:, 0], -30.0, 30.0)))
    shifted = arr - arr.max(axis=1, keepdims=True)
    weights = np.exp(shifted)
    probs = weights / np.maximum(weights.sum(axis=1, keepdims=True), 1e-12)
    # Cross-encoder nli-deberta-v3-xsmall uses index 1 for entailment (matching semantic.py).
    entail_idx = 1 if probs.shape[1] >= 2 else 0
    return probs[:, entail_idx]


class ONNXTextEncoder:
    """Bi-encoder running ``encoder.onnx`` + ``tokenizer.json`` via hardware-agnostic ONNX EP."""

    def __init__(
        self,
        nlp_dir: str | Path,
        *,
        weights_file: str = "encoder.onnx",
        tokenizer_file: str = "tokenizer.json",
        device: str = "auto",
        max_length: int = 256,
        intra_op_threads: int = 2,
    ) -> None:
        from tokenizers import Tokenizer  # type: ignore[import-not-found]

        directory = Path(nlp_dir)
        self.nlp_dir = directory
        self.device = device
        self.tokenizer = Tokenizer.from_file(str(directory / tokenizer_file))
        self.tokenizer.enable_padding(pad_id=0)
        self.tokenizer.enable_truncation(max_length=max_length)
        self.session = create_onnx_session(
            directory / weights_file,
            device=device,
            intra_op_threads=intra_op_threads,
        )

    def encode(self, texts: Sequence[str], *, batch_size: int = 32) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        chunks: list[np.ndarray] = []
        fields = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        input_nodes = self.session.get_inputs()
        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            encodings = self.tokenizer.encode_batch(batch)
            inputs = {
                node.name: np.asarray(
                    [getattr(enc, fields[node.name]) for enc in encodings],
                    dtype=np.int64,
                )
                for node in input_nodes
            }
            (hidden,) = self.session.run(None, inputs)
            mask = inputs["attention_mask"]
            pooled = (hidden * mask[:, :, None]).sum(axis=1) / np.maximum(
                mask.sum(axis=1)[:, None], 1.0
            )
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            chunks.append((pooled / np.maximum(norms, 1e-12)).astype(np.float32))
        return np.vstack(chunks)


class ONNXCrossEncoder:
    """NLI cross-encoder running ``verifier.onnx`` + ``verifier.json`` via ONNX EP cascade."""

    def __init__(
        self,
        nlp_dir: str | Path,
        *,
        weights_file: str = "verifier.onnx",
        tokenizer_file: str = "verifier.json",
        device: str = "auto",
        max_length: int = 256,
        intra_op_threads: int = 2,
    ) -> None:
        from tokenizers import Tokenizer  # type: ignore[import-not-found]

        directory = Path(nlp_dir)
        self.nlp_dir = directory
        self.device = device
        self.tokenizer = Tokenizer.from_file(str(directory / tokenizer_file))
        self.tokenizer.enable_padding(pad_id=0)
        self.tokenizer.enable_truncation(max_length=max_length)
        self.session = create_onnx_session(
            directory / weights_file,
            device=device,
            intra_op_threads=intra_op_threads,
        )

    def predict_entailment(
        self,
        pairs: Sequence[tuple[str, str]],
        *,
        batch_size: int = 12,
    ) -> np.ndarray:
        if not pairs:
            return np.zeros((0,), dtype=np.float32)
        fields = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        input_nodes = self.session.get_inputs()
        outputs: list[np.ndarray] = []
        for start in range(0, len(pairs), batch_size):
            batch = list(pairs[start : start + batch_size])
            encodings = self.tokenizer.encode_batch(batch)
            inputs = {
                node.name: np.asarray(
                    [getattr(enc, fields[node.name]) for enc in encodings],
                    dtype=np.int64,
                )
                for node in input_nodes
            }
            (logits,) = self.session.run(None, inputs)
            outputs.append(_entailment_prob_from_logits(logits).astype(np.float32))
        return np.concatenate(outputs)


# ---------------------------------------------------------------------------
# System-1 Classifier A: Zero-New-Deps ONNX Flat Multi-Label Classifier
# ---------------------------------------------------------------------------

CrossEncoderFn = Callable[[Sequence[tuple[str, str]]], Sequence[float]]


class ONNXFlatMultiLabelClassifier:
    """Zero-new-deps flat multi-label System-1 classifier using MiniLM + DeBERTa-v3-xsmall.

    1. Bi-encoder retrieves top-K candidate Soul Tree nodes over contrastive node documents
       (``label + description + outcome + includes + examples``, with penalty against ``excludes``).
    2. Cross-encoder scores independent multi-label entailment probabilities for top-K
       candidates + observer-only abstention check.
    3. ``enforce_hierarchy_coherence`` applies the C-HMCNN max-constraint, then selects 1 or 2
       non-redundant tags (cross-root or same-root) without softmax mutex collapse.
    """

    name = "onnx-flat"

    def __init__(
        self,
        nlp_dir: str | Path | None = None,
        *,
        device: str = "auto",
        top_k: int = 12,
        bi_weight: float = 0.35,
        cross_weight: float = 0.65,
        exclude_penalty: float = 0.25,
        primary_threshold: float = 0.48,
        secondary_threshold: float = 0.48,
        abstain_threshold: float = 0.72,
        observer_entailment_threshold: float = 0.80,
        max_tags: int = 2,
        allow_same_root_multi: bool = True,
        bi_encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray] | None = None,
        cross_encoder: Any | CrossEncoderFn | None = None,
        name: str | None = None,
    ) -> None:
        self.nlp_dir = Path(nlp_dir) if nlp_dir else None
        self.device = device
        self.top_k = max(1, int(top_k))
        self.bi_weight = float(bi_weight)
        self.cross_weight = float(cross_weight)
        self.exclude_penalty = float(exclude_penalty)
        self.primary_threshold = float(primary_threshold)
        self.secondary_threshold = float(secondary_threshold)
        self.abstain_threshold = float(abstain_threshold)
        self.observer_entailment_threshold = float(observer_entailment_threshold)
        self.max_tags = max(1, int(max_tags))
        self.allow_same_root_multi = bool(allow_same_root_multi)
        self._bi_encoder = bi_encoder
        self._cross_encoder = cross_encoder
        self._onnx_loaded = False
        self._tree_cache: dict[str, dict[str, Any]] = {}
        if name:
            self.name = name

    def _ensure_models(self) -> None:
        if self._bi_encoder is not None or self._onnx_loaded:
            return
        self._onnx_loaded = True
        if self.nlp_dir is not None and (self.nlp_dir / "encoder.onnx").is_file():
            self._bi_encoder = ONNXTextEncoder(self.nlp_dir, device=self.device)
            if (self.nlp_dir / "verifier.onnx").is_file() and self._cross_encoder is None:
                self._cross_encoder = ONNXCrossEncoder(self.nlp_dir, device=self.device)
        else:
            # Clean deterministic CPU fallback when ONNX model assets are not installed.
            self._bi_encoder = HashingTextEncoder()

    def _encode(self, texts: Sequence[str]) -> np.ndarray:
        self._ensure_models()
        enc = self._bi_encoder
        if hasattr(enc, "encode") and callable(enc.encode):
            vecs = np.asarray(enc.encode(texts), dtype=np.float32)
        else:
            vecs = np.asarray(enc(texts), dtype=np.float32)  # type: ignore[operator]
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.maximum(norms, 1e-12)

    def _predict_entailment(self, pairs: Sequence[tuple[str, str]]) -> np.ndarray:
        self._ensure_models()
        ce = self._cross_encoder
        if ce is None or not pairs:
            return np.zeros((len(pairs),), dtype=np.float32)
        if hasattr(ce, "predict_entailment") and callable(ce.predict_entailment):
            return np.asarray(ce.predict_entailment(pairs), dtype=np.float32)
        if hasattr(ce, "predict") and callable(ce.predict):
            return np.asarray(ce.predict(pairs), dtype=np.float32)
        return np.asarray(ce(pairs), dtype=np.float32)

    def _get_tree_index(self, tree: SoulTreeView) -> dict[str, Any]:
        thash = compute_tree_hash(tree)
        if thash in self._tree_cache:
            return self._tree_cache[thash]
        nodes = list(tree.nodes)
        pos_docs: list[str] = []
        neg_docs: list[str] = []
        has_neg: list[bool] = []
        for node in nodes:
            pos, neg = build_node_document(node, tree)
            pos_docs.append(pos)
            neg_docs.append(neg)
            has_neg.append(bool(neg))

        pos_vecs = self._encode(pos_docs) if pos_docs else np.zeros((0, 1), dtype=np.float32)
        neg_vecs: dict[int, np.ndarray] = {}
        neg_indices = [i for i, flag in enumerate(has_neg) if flag]
        if neg_indices:
            encoded_negs = self._encode([neg_docs[i] for i in neg_indices])
            for idx, vec in zip(neg_indices, encoded_negs):
                neg_vecs[idx] = vec

        entry = {
            "nodes": nodes,
            "pos_vecs": pos_vecs,
            "neg_vecs": neg_vecs,
        }
        self._tree_cache[thash] = entry
        return entry

    def score_nodes(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> NodeScoringResult:
        """Return C-HMCNN coherent multi-label probabilities across the Soul Tree."""
        tree = tree or SoulTreeView.load_default()
        self._ensure_models()

        abstain_signal = detect_abstention_signal(title, description)
        if abstain_signal is not None:
            zero_scores = {node.id: 0.0 for node in tree.nodes}
            return NodeScoringResult(
                raw_scores=zero_scores,
                coherent_scores=zero_scores,
                abstain_score=0.95,
                abstain_reason=abstain_signal,
                candidates_evaluated=0,
                method="flat:onnx",
            )

        query_text = format_input_text(title, description)
        if not query_text:
            zero_scores = {node.id: 0.0 for node in tree.nodes}
            return NodeScoringResult(
                raw_scores=zero_scores,
                coherent_scores=zero_scores,
                abstain_score=0.95,
                abstain_reason="empty_input",
                candidates_evaluated=0,
                method="flat:onnx",
            )

        # Optional cross-encoder observer check (catches observer phrasing missed by regex).
        if self._cross_encoder is not None:
            premise = (description or "").strip() or query_text
            observer_hyp = "I am there to observe someone else's activity."
            obs_score = float(self._predict_entailment([(premise, observer_hyp)])[0])
            if obs_score >= self.observer_entailment_threshold:
                zero_scores = {node.id: 0.0 for node in tree.nodes}
                return NodeScoringResult(
                    raw_scores=zero_scores,
                    coherent_scores=zero_scores,
                    abstain_score=round(obs_score, 4),
                    abstain_reason="observer_entailment",
                    candidates_evaluated=1,
                    method="flat:onnx",
                )

        index = self._get_tree_index(tree)
        nodes: list[TreeNode] = index["nodes"]
        if not nodes:
            return NodeScoringResult(
                raw_scores={},
                coherent_scores={},
                abstain_score=1.0,
                abstain_reason="empty_tree",
                candidates_evaluated=0,
                method="flat:onnx",
            )

        q_vec = self._encode([query_text])[0]
        raw_sims = index["pos_vecs"] @ q_vec  # (M,)
        neg_vecs: dict[int, np.ndarray] = index["neg_vecs"]

        hint_norm = hint.strip().lower() if hint else None
        bi_scores: list[tuple[int, TreeNode, float]] = []
        for idx, node in enumerate(nodes):
            if hint_norm and node.category != hint_norm:
                continue
            sim = max(0.0, min(1.0, float(raw_sims[idx])))
            if idx in neg_vecs:
                neg_sim = max(0.0, float(neg_vecs[idx] @ q_vec))
                sim = max(0.0, sim - self.exclude_penalty * neg_sim)
            bi_scores.append((idx, node, sim))

        bi_scores.sort(key=lambda item: (-item[2], item[1].id))
        shortlist = bi_scores[: self.top_k]

        raw_node_scores: dict[str, float] = {node.id: 0.0 for node in nodes}
        for _, node, sim in bi_scores:
            raw_node_scores[node.id] = round(sim * 0.5, 6)

        candidates_evaluated = len(shortlist)
        if self._cross_encoder is not None and shortlist:
            pairs: list[tuple[str, str]] = []
            spans: list[tuple[TreeNode, float, int, int]] = []
            for _, node, bi_sim in shortlist:
                hyps = build_node_hypotheses(node)
                start = len(pairs)
                for hyp in hyps:
                    pairs.append((query_text, hyp))
                spans.append((node, bi_sim, start, len(pairs)))

            entail_probs = self._predict_entailment(pairs)
            w_sum = max(self.bi_weight + self.cross_weight, 1e-6)
            for node, bi_sim, start, end in spans:
                ce_prob = float(entail_probs[start:end].max()) if end > start else 0.0
                ce_prob = max(0.0, min(1.0, ce_prob))
                combined = (self.bi_weight * bi_sim + self.cross_weight * ce_prob) / w_sum
                raw_node_scores[node.id] = round(max(0.0, min(1.0, combined)), 6)
        else:
            # Bi-encoder-only mode when cross-encoder isn't present.
            for _, node, bi_sim in shortlist:
                raw_node_scores[node.id] = round(bi_sim, 6)

        coherent = enforce_hierarchy_coherence(raw_node_scores, tree)
        return NodeScoringResult(
            raw_scores=raw_node_scores,
            coherent_scores=coherent,
            abstain_score=0.0,
            abstain_reason=None,
            candidates_evaluated=candidates_evaluated,
            method="flat:onnx",
            diagnostics={"shortlist": [n.id for _, n, _ in shortlist]},
        )

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        tree = tree or SoulTreeView.load_default()
        scoring = self.score_nodes(title, description, hint=hint, tree=tree)
        return result_from_node_scores(
            scoring,
            tree,
            primary_threshold=self.primary_threshold,
            secondary_threshold=self.secondary_threshold,
            max_tags=self.max_tags,
            abstain_threshold=self.abstain_threshold,
            allow_same_root_multi=self.allow_same_root_multi,
        )


# ---------------------------------------------------------------------------
# System-1 Classifier B: Hardware-Agnostic Modern Discriminative Wrapper
# ---------------------------------------------------------------------------


class ModernDiscriminativeClassifier:
    """Hardware-agnostic pluggable wrapper for modern discriminative multi-label models.

    Supports three modes across CUDA, AMD ROCm, Apple Silicon MPS, and CPU:
    - ``"gliclass"``: single-pass bidirectional multi-label via GLiClass
      (e.g., ``knowledgator/gliclass-modern-base-v3.0``).
    - ``"hf_reranker"``: HuggingFace / SentenceTransformers bi-encoder retrieval +
      cross-encoder reranking (e.g., ``BAAI/bge-m3``, ``Qwen/Qwen3-Embedding-0.6B`` +
      ``Qwen/Qwen3-Reranker-0.6B``, or ``cross-encoder/nli-deberta-v3-base``).
    - ``"prototype_head"``: locally trained portable ``PrototypeHeadTrainer`` artifact
      (``manifest.json`` + ``prototypes.npz``).

    Optional packages (``gliclass``, ``torch``, ``transformers``, ``sentence_transformers``)
    are imported lazily ONLY when invoked, keeping base CI lightweight.
    """

    name = "modern-discriminative"

    def __init__(
        self,
        *,
        mode: str = "gliclass",
        model_id: str | None = None,
        reranker_model_id: str | None = None,
        artifact_dir: str | Path | None = None,
        device: str = "auto",
        top_k: int = 16,
        primary_threshold: float = 0.50,
        secondary_threshold: float = 0.50,
        abstain_threshold: float = 0.72,
        max_tags: int = 2,
        allow_same_root_multi: bool = True,
        scorer_fn: Callable[[str, Sequence[TreeNode]], Mapping[str, float]] | None = None,
        encoder: TextEncoder | None = None,
        name: str | None = None,
    ) -> None:
        normalized_mode = mode.strip().lower()
        if normalized_mode not in {"gliclass", "hf_reranker", "prototype_head"}:
            raise ValueError(
                f"Unsupported mode {mode!r}. Choose one of: gliclass, hf_reranker, prototype_head."
            )
        self.mode = normalized_mode
        self.model_id = model_id or (
            "knowledgator/gliclass-modern-base-v3.0"
            if normalized_mode == "gliclass"
            else "BAAI/bge-m3"
        )
        self.reranker_model_id = reranker_model_id or "cross-encoder/nli-deberta-v3-base"
        self.artifact_dir = Path(artifact_dir) if artifact_dir else None
        self.device_pref = device
        self.compute_device = detect_compute_device(device)
        self.top_k = max(1, int(top_k))
        self.primary_threshold = float(primary_threshold)
        self.secondary_threshold = float(secondary_threshold)
        self.abstain_threshold = float(abstain_threshold)
        self.max_tags = max(1, int(max_tags))
        self.allow_same_root_multi = bool(allow_same_root_multi)
        self._scorer_fn = scorer_fn
        self._custom_encoder = encoder
        self._loaded_backend: Any = None
        if name:
            self.name = name

    def _load_gliclass(self) -> Any:
        if self._loaded_backend is not None:
            return self._loaded_backend
        try:
            from gliclass import GLiClassModel, ZeroShotClassificationPipeline  # type: ignore[import-not-found]
            from transformers import AutoTokenizer  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "Mode 'gliclass' requires optional packages 'gliclass', 'torch', and 'transformers'. "
                "Install with: pip install gliclass torch transformers "
                "(supports NVIDIA CUDA, AMD ROCm, Apple Silicon MPS, and CPU)."
            ) from exc
        model = GLiClassModel.from_pretrained(self.model_id)
        tokenizer = AutoTokenizer.from_pretrained(self.model_id)
        pipeline = ZeroShotClassificationPipeline(
            model,
            tokenizer,
            classification_type="multi-label",
            device=self.compute_device.torch_device,
        )
        self._loaded_backend = pipeline
        return pipeline

    def _load_hf_reranker(self) -> tuple[Any, Any]:
        if self._loaded_backend is not None:
            return self._loaded_backend
        try:
            from sentence_transformers import CrossEncoder, SentenceTransformer  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "Mode 'hf_reranker' requires optional package 'sentence-transformers' (and 'torch'). "
                "Install with: pip install sentence-transformers torch "
                "(supports NVIDIA CUDA, AMD ROCm, Apple Silicon MPS, and CPU)."
            ) from exc
        torch_dev = self.compute_device.torch_device
        bi = SentenceTransformer(self.model_id, device=torch_dev)
        ce = CrossEncoder(self.reranker_model_id, device=torch_dev)
        self._loaded_backend = (bi, ce)
        return self._loaded_backend

    def _load_prototype_head(self) -> Any:
        if self._loaded_backend is not None:
            return self._loaded_backend
        if self.artifact_dir is None:
            raise ValueError("Mode 'prototype_head' requires 'artifact_dir' pointing to a trained artifact.")
        from .training import PrototypeHeadModel

        self._loaded_backend = PrototypeHeadModel.load(
            self.artifact_dir,
            encoder=self._custom_encoder,
            device=self.device_pref,
        )
        return self._loaded_backend

    def _score_with_backend(
        self,
        query_text: str,
        candidates: Sequence[TreeNode],
        tree: SoulTreeView,
    ) -> dict[str, float]:
        if self._scorer_fn is not None:
            raw = self._scorer_fn(query_text, candidates)
            return {node.id: max(0.0, min(1.0, float(raw.get(node.id, 0.0)))) for node in candidates}

        if self.mode == "prototype_head":
            model = self._load_prototype_head()
            scores = model.predict_scores(query_text, tree=tree)
            allowed = {n.id for n in candidates}
            return {nid: float(val) for nid, val in scores.items() if nid in allowed}

        if self.mode == "gliclass":
            pipeline = self._load_gliclass()
            label_to_id: dict[str, str] = {}
            labels: list[str] = []
            for node in candidates:
                doc, _ = build_node_document(node, tree)
                short_label = f"{node.category} / {' / '.join(node.path)}: {node.description or node.name}"
                label_to_id[short_label] = node.id
                labels.append(short_label)
            results = pipeline(query_text, labels, threshold=0.0)
            items = results[0] if results and isinstance(results[0], list) else results
            out = {node.id: 0.0 for node in candidates}
            for item in items or ():
                lbl = item.get("label")
                if lbl in label_to_id:
                    out[label_to_id[lbl]] = max(0.0, min(1.0, float(item.get("score", 0.0))))
            return out

        # mode == "hf_reranker"
        bi, ce = self._load_hf_reranker()
        docs = [build_node_document(node, tree)[0] for node in candidates]
        q_vec = np.asarray(bi.encode([query_text], normalize_embeddings=True), dtype=np.float32)[0]
        d_vecs = np.asarray(bi.encode(docs, normalize_embeddings=True), dtype=np.float32)
        bi_sims = d_vecs @ q_vec
        top_idx = np.argsort(-bi_sims)[: self.top_k]
        shortlist = [(candidates[int(i)], max(0.0, float(bi_sims[int(i)]))) for i in top_idx]
        pairs = [(query_text, build_node_hypotheses(node)[0]) for node, _ in shortlist]
        ce_raw = np.asarray(ce.predict(pairs), dtype=np.float64)
        ce_probs = _entailment_prob_from_logits(ce_raw)
        out = {node.id: 0.0 for node in candidates}
        for (node, bi_sim), ce_p in zip(shortlist, ce_probs):
            out[node.id] = max(0.0, min(1.0, 0.35 * bi_sim + 0.65 * float(ce_p)))
        return out

    def score_nodes(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> NodeScoringResult:
        tree = tree or SoulTreeView.load_default()
        abstain_signal = detect_abstention_signal(title, description)
        if abstain_signal is not None:
            zeros = {node.id: 0.0 for node in tree.nodes}
            return NodeScoringResult(
                raw_scores=zeros,
                coherent_scores=zeros,
                abstain_score=0.95,
                abstain_reason=abstain_signal,
                candidates_evaluated=0,
                method=f"flat:{self.mode}",
            )

        query_text = format_input_text(title, description)
        if not query_text:
            zeros = {node.id: 0.0 for node in tree.nodes}
            return NodeScoringResult(
                raw_scores=zeros,
                coherent_scores=zeros,
                abstain_score=0.95,
                abstain_reason="empty_input",
                candidates_evaluated=0,
                method=f"flat:{self.mode}",
            )

        hint_norm = hint.strip().lower() if hint else None
        candidates = [
            node for node in tree.nodes if not hint_norm or node.category == hint_norm
        ]
        raw_subset = self._score_with_backend(query_text, candidates, tree)
        raw_scores = {node.id: float(raw_subset.get(node.id, 0.0)) for node in tree.nodes}
        coherent = enforce_hierarchy_coherence(raw_scores, tree)
        return NodeScoringResult(
            raw_scores=raw_scores,
            coherent_scores=coherent,
            abstain_score=0.0,
            abstain_reason=None,
            candidates_evaluated=len(candidates),
            method=f"flat:{self.mode}",
            diagnostics={"device": self.compute_device.to_dict()},
        )

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        tree = tree or SoulTreeView.load_default()
        scoring = self.score_nodes(title, description, hint=hint, tree=tree)
        return result_from_node_scores(
            scoring,
            tree,
            primary_threshold=self.primary_threshold,
            secondary_threshold=self.secondary_threshold,
            max_tags=self.max_tags,
            abstain_threshold=self.abstain_threshold,
            allow_same_root_multi=self.allow_same_root_multi,
        )


register_classifier(
    "onnx-flat",
    lambda **kw: ONNXFlatMultiLabelClassifier(**kw),
    description="Zero-new-deps System-1 flat multi-label ONNX classifier (MiniLM + DeBERTa-v3-xsmall) with C-HMCNN coherence.",
)
register_classifier(
    "modern",
    lambda **kw: ModernDiscriminativeClassifier(**kw),
    description="Hardware-agnostic modern discriminative multi-label classifier (GLiClass / HF reranker / prototype_head).",
)

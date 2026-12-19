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
    # Propagate max upward from positive-scored nodes (exact C-HMCNN max-constraint
    # without O(N log N) sorting on 5,000+ node trees).
    for node in tree.nodes:
        val = coherent[node.id]
        if val <= 0.0:
            continue
        cur_parent = node.parent
        while cur_parent is not None and cur_parent in coherent:
            if val > coherent[cur_parent]:
                coherent[cur_parent] = val
                pnode = tree.get_node(cur_parent)
                cur_parent = pnode.parent if pnode is not None else None
            else:
                break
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
    secondary_min_ratio: float = 0.0,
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
        if selected and secondary_min_ratio > 0.0:
            if score < selected[0][1] * secondary_min_ratio:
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


def build_node_facets(node: TreeNode, tree: SoulTreeView | None = None) -> tuple[list[str], list[str]]:
    """Build multi-facet ``(positive_facets, negative_facets)`` for sharp max-sim retrieval.

    Embedding short individual facets (name/path, description, outcome, includes, examples)
    prevents diluting short task or exam-question queries across one long concatenated paragraph.
    """
    path_label = " / ".join(node.path)
    pos: list[str] = [f"{node.name} ({node.category}: {path_label})"]
    if node.description:
        pos.append(f"{node.name}: {node.description}")
    if node.outcome:
        pos.append(node.outcome)

    includes = getattr(node, "includes", None) or ()
    if isinstance(includes, str):
        includes = (includes,)
    for inc in includes:
        s = str(inc).strip()
        if s:
            pos.append(f"{node.name}: {s}")

    for ex in node.examples[:6]:
        s = str(ex).strip()
        if s:
            pos.append(s)

    excludes = getattr(node, "excludes", None) or ()
    if isinstance(excludes, str):
        excludes = (excludes,)
    neg = [str(x).strip() for x in excludes if str(x).strip()]
    return list(dict.fromkeys(pos)), list(dict.fromkeys(neg))


def build_node_hypotheses(node: TreeNode, nearest_facet: str = "") -> tuple[str, ...]:
    """Construct concise NLI entailment hypotheses for independent multi-label verification."""
    hyps: list[str] = [
        f"This is about {node.name}.",
        f"This is about {' / '.join(node.path)}.",
    ]
    if node.description:
        hyps.append(f"This is about {node.name}: {node.description}")
    if node.outcome:
        hyps.append(node.outcome)
    if nearest_facet and nearest_facet not in hyps:
        hyps.append(f"This involves {nearest_facet}.")
    return tuple(dict.fromkeys(hyps))


def build_concise_node_hypotheses(
    node: TreeNode,
    nearest_facet: str = "",
) -> tuple[tuple[bool, str], ...]:
    """Build at most 2 concise NLI hypotheses for fast conditional reranking.

    Returns ``((use_actor_premise, hypothesis), ...)``:
    1. Actor-intent hypothesis (``node.outcome``) paired with ``"My task is to ..."``
       so first-person intent aligns grammatically with DeBERTa NLI.
    2. Concise topic/facet hypothesis paired with raw ``query_text``.
    """
    out: list[tuple[bool, str]] = []
    outcome = (node.outcome or "").strip()
    if outcome:
        out.append((True, outcome))
    else:
        out.append((True, f"I intend to work on {node.name}."))

    if node.description:
        topic_hyp = f"This is about {node.name}: {node.description}"
    elif nearest_facet:
        topic_hyp = f"This involves {nearest_facet}."
    else:
        topic_hyp = f"This is about {' / '.join(node.path)}."
    if topic_hyp != out[0][1]:
        out.append((False, topic_hyp))
    return tuple(out[:2])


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
    secondary_min_ratio: float = 0.0,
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
        secondary_min_ratio=secondary_min_ratio,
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


def _nli_probs_from_logits(logits: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Convert NLI logits into ``(entail_probs, contra_probs)``.

    For 3-class NLI models like ``cross-encoder/nli-deberta-v3-xsmall``,
    indices are ``[0: contradiction, 1: entailment, 2: neutral]``.
    For 1-logit binary/regression cross-encoders, ``contra_probs`` is ``1 - entail_probs``.
    """
    arr = np.asarray(logits, dtype=np.float64)
    if arr.size == 0:
        empty = np.zeros((0,), dtype=np.float64)
        return empty, empty
    if arr.ndim == 1:
        ent = 1.0 / (1.0 + np.exp(-np.clip(arr, -30.0, 30.0)))
        return ent, 1.0 - ent
    if arr.shape[1] == 1:
        ent = 1.0 / (1.0 + np.exp(-np.clip(arr[:, 0], -30.0, 30.0)))
        return ent, 1.0 - ent
    shifted = arr - arr.max(axis=1, keepdims=True)
    weights = np.exp(shifted)
    probs = weights / np.maximum(weights.sum(axis=1, keepdims=True), 1e-12)
    entail_idx = 1 if probs.shape[1] >= 2 else 0
    contra_idx = 0 if probs.shape[1] >= 2 else 0
    ent = probs[:, entail_idx]
    contra = probs[:, contra_idx] if probs.shape[1] >= 2 else (1.0 - ent)
    return ent, contra


def _entailment_prob_from_logits(logits: np.ndarray) -> np.ndarray:
    """Convert 3-class NLI logits [contradiction, entailment, neutral] or 1-logit to prob."""
    ent, _ = _nli_probs_from_logits(logits)
    return ent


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

    def predict_nli(
        self,
        pairs: Sequence[tuple[str, str]],
        *,
        batch_size: int = 12,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return ``(entail_probs, contra_probs)`` for premise/hypothesis pairs."""
        if not pairs:
            empty = np.zeros((0,), dtype=np.float32)
            return empty, empty
        fields = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        input_nodes = self.session.get_inputs()
        ent_out: list[np.ndarray] = []
        con_out: list[np.ndarray] = []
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
            ent, con = _nli_probs_from_logits(logits)
            ent_out.append(ent.astype(np.float32))
            con_out.append(con.astype(np.float32))
        return np.concatenate(ent_out), np.concatenate(con_out)

    def predict_entailment(
        self,
        pairs: Sequence[tuple[str, str]],
        *,
        batch_size: int = 12,
    ) -> np.ndarray:
        ent, _ = self.predict_nli(pairs, batch_size=batch_size)
        return ent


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
        top_k: int = 8,
        bi_weight: float = 0.75,
        cross_weight: float = 0.25,
        exclude_penalty: float = 0.25,
        primary_threshold: float = 0.36,
        secondary_threshold: float = 0.36,
        secondary_min_ratio: float = 0.84,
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
        self.secondary_min_ratio = float(secondary_min_ratio)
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
        all_pos_texts: list[str] = []
        pos_spans: list[tuple[int, int]] = []
        doc_texts: list[str] = []
        all_neg_texts: list[str] = []
        neg_spans: list[tuple[int, int]] = []

        for node in nodes:
            doc, _ = build_node_document(node, tree)
            doc_texts.append(doc)
            pos_facets, neg_facets = build_node_facets(node, tree)
            p_start = len(all_pos_texts)
            all_pos_texts.extend(pos_facets)
            pos_spans.append((p_start, len(all_pos_texts)))
            n_start = len(all_neg_texts)
            all_neg_texts.extend(neg_facets)
            neg_spans.append((n_start, len(all_neg_texts)))

        doc_vecs = self._encode(doc_texts) if doc_texts else np.zeros((0, 1), dtype=np.float32)
        pos_facet_vecs = (
            self._encode(all_pos_texts) if all_pos_texts else np.zeros((0, 1), dtype=np.float32)
        )
        neg_facet_vecs = (
            self._encode(all_neg_texts) if all_neg_texts else np.zeros((0, 1), dtype=np.float32)
        )

        entry = {
            "nodes": nodes,
            "doc_vecs": doc_vecs,
            "pos_facet_texts": all_pos_texts,
            "pos_facet_vecs": pos_facet_vecs,
            "pos_spans": pos_spans,
            "neg_facet_vecs": neg_facet_vecs,
            "neg_spans": neg_spans,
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
        doc_sims = index["doc_vecs"] @ q_vec
        pos_sims = index["pos_facet_vecs"] @ q_vec if len(index["pos_facet_vecs"]) else np.zeros((0,))
        neg_sims = index["neg_facet_vecs"] @ q_vec if len(index["neg_facet_vecs"]) else np.zeros((0,))

        hint_norm = hint.strip().lower() if hint else None
        bi_scores: list[tuple[int, TreeNode, float, str]] = []
        for idx, node in enumerate(nodes):
            if hint_norm and node.category != hint_norm:
                continue
            p_start, p_end = index["pos_spans"][idx]
            if p_end > p_start:
                slice_p = pos_sims[p_start:p_end]
                best_offset = int(np.argmax(slice_p))
                max_facet_sim = max(0.0, float(slice_p[best_offset]))
                nearest_facet = index["pos_facet_texts"][p_start + best_offset]
            else:
                max_facet_sim = 0.0
                nearest_facet = node.name
            d_sim = max(0.0, float(doc_sims[idx]))
            sim = min(1.0, 0.72 * max_facet_sim + 0.28 * d_sim)

            n_start, n_end = index["neg_spans"][idx]
            if n_end > n_start:
                neg_max = max(0.0, float(neg_sims[n_start:n_end].max()))
                if neg_max > max_facet_sim * 0.90:
                    sim = max(0.0, sim - self.exclude_penalty * neg_max)
            bi_scores.append((idx, node, sim, nearest_facet))

        bi_scores.sort(key=lambda item: (-item[2], item[1].id))
        shortlist = bi_scores[: self.top_k]

        raw_node_scores: dict[str, float] = {node.id: 0.0 for node in nodes}
        for _, node, sim, _ in bi_scores:
            raw_node_scores[node.id] = round(sim * 0.45, 6)

        candidates_evaluated = len(shortlist)
        if self._cross_encoder is not None and shortlist:
            pairs: list[tuple[str, str]] = []
            spans: list[tuple[TreeNode, float, int, int]] = []
            for _, node, bi_sim, nearest_facet in shortlist:
                hyps = build_node_hypotheses(node, nearest_facet=nearest_facet)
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
            for _, node, bi_sim, _ in shortlist:
                raw_node_scores[node.id] = round(bi_sim, 6)

        coherent = enforce_hierarchy_coherence(raw_node_scores, tree)
        return NodeScoringResult(
            raw_scores=raw_node_scores,
            coherent_scores=coherent,
            abstain_score=0.0,
            abstain_reason=None,
            candidates_evaluated=candidates_evaluated,
            method="flat:onnx",
            diagnostics={"shortlist": [n.id for _, n, _, _ in shortlist]},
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
            secondary_min_ratio=self.secondary_min_ratio,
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
        retriever_model_id: str | None = None,
        artifact_dir: str | Path | None = None,
        nlp_dir: str | Path | None = None,
        device: str = "auto",
        top_k: int = 16,
        bi_weight: float = 0.78,
        cross_weight: float = 0.22,
        primary_threshold: float = 0.50,
        secondary_threshold: float = 0.50,
        secondary_min_ratio: float = 0.85,
        abstain_threshold: float = 0.72,
        observer_entailment_threshold: float = 0.80,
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
        self.retriever_model_id = retriever_model_id
        self.artifact_dir = Path(artifact_dir) if artifact_dir else None
        self.nlp_dir = Path(nlp_dir) if nlp_dir else None
        self.device_pref = device
        self.compute_device = detect_compute_device(device)
        self.top_k = max(1, int(top_k))
        self.bi_weight = float(bi_weight)
        self.cross_weight = float(cross_weight)
        self.primary_threshold = float(primary_threshold)
        self.secondary_threshold = float(secondary_threshold)
        self.secondary_min_ratio = float(secondary_min_ratio)
        self.abstain_threshold = float(abstain_threshold)
        self.observer_entailment_threshold = float(observer_entailment_threshold)
        self.max_tags = max(1, int(max_tags))
        self.allow_same_root_multi = bool(allow_same_root_multi)
        self._scorer_fn = scorer_fn
        self._custom_encoder = encoder
        self._loaded_backend: Any = None
        self._loaded_retriever: Any = None
        self._onnx_observer: Any = None
        self._onnx_observer_checked = False
        self._hf_tree_cache: dict[str, dict[str, Any]] = {}
        self.gliclass_chunk_size = 24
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
            nlp_dir=self.nlp_dir,
            device=self.device_pref,
        )
        return self._loaded_backend

    def _retrieve_with_biencoder(
        self,
        bi: Any,
        query_text: str,
        candidates: Sequence[TreeNode],
        tree: SoulTreeView,
    ) -> list[tuple[TreeNode, float, str]]:
        thash = compute_tree_hash(tree)
        cached = self._hf_tree_cache.get(thash)
        if cached is None:
            all_nodes = list(tree.nodes)
            doc_texts: list[str] = []
            pos_texts: list[str] = []
            pos_spans: list[tuple[int, int]] = []
            neg_texts: list[str] = []
            neg_spans: list[tuple[int, int]] = []
            for node in all_nodes:
                doc_texts.append(build_node_document(node, tree)[0])
                p_f, n_f = build_node_facets(node, tree)
                ps = len(pos_texts)
                pos_texts.extend(p_f)
                pos_spans.append((ps, len(pos_texts)))
                ns = len(neg_texts)
                neg_texts.extend(n_f)
                neg_spans.append((ns, len(neg_texts)))
            cached = {
                "id_to_idx": {n.id: i for i, n in enumerate(all_nodes)},
                "doc_vecs": np.asarray(bi.encode(doc_texts, normalize_embeddings=True), dtype=np.float32),
                "pos_texts": pos_texts,
                "pos_vecs": np.asarray(bi.encode(pos_texts, normalize_embeddings=True), dtype=np.float32)
                if pos_texts
                else np.zeros((0, 1), dtype=np.float32),
                "pos_spans": pos_spans,
                "neg_vecs": np.asarray(bi.encode(neg_texts, normalize_embeddings=True), dtype=np.float32)
                if neg_texts
                else np.zeros((0, 1), dtype=np.float32),
                "neg_spans": neg_spans,
            }
            self._hf_tree_cache[thash] = cached

        q_vec = np.asarray(bi.encode([query_text], normalize_embeddings=True), dtype=np.float32)[0]
        doc_sims = cached["doc_vecs"] @ q_vec
        pos_sims = cached["pos_vecs"] @ q_vec if len(cached["pos_vecs"]) else np.zeros((0,))
        neg_sims = cached["neg_vecs"] @ q_vec if len(cached["neg_vecs"]) else np.zeros((0,))

        ranked: list[tuple[TreeNode, float, str]] = []
        id_to_idx = cached["id_to_idx"]
        for node in candidates:
            idx = id_to_idx[node.id]
            ps, pe = cached["pos_spans"][idx]
            if pe > ps:
                sl = pos_sims[ps:pe]
                off = int(np.argmax(sl))
                max_f = max(0.0, float(sl[off]))
                nearest = cached["pos_texts"][ps + off]
            else:
                max_f = 0.0
                nearest = node.name
            sim = min(1.0, 0.72 * max_f + 0.28 * max(0.0, float(doc_sims[idx])))
            ns, ne = cached["neg_spans"][idx]
            if ne > ns:
                neg_max = max(0.0, float(neg_sims[ns:ne].max()))
                if neg_max > max_f * 0.90:
                    sim = max(0.0, sim - 0.25 * neg_max)
            ranked.append((node, sim, nearest))
        ranked.sort(key=lambda item: (-item[1], item[0].id))
        return ranked

    def _check_onnx_observer(self, query_text: str) -> tuple[float, str | None]:
        """Run optional local ONNX NLI observer check when ``nlp_dir`` has ``verifier.onnx``."""
        if not self._onnx_observer_checked:
            self._onnx_observer_checked = True
            if (
                self.nlp_dir is not None
                and (self.nlp_dir / "verifier.onnx").is_file()
                and (self.nlp_dir / "verifier.json").is_file()
            ):
                self._onnx_observer = ONNXCrossEncoder(self.nlp_dir, device=self.device_pref)
        if self._onnx_observer is None:
            return 0.0, None
        obs_prob = float(
            self._onnx_observer.predict_entailment(
                [(query_text, "I am there to observe someone else's activity.")]
            )[0]
        )
        if obs_prob >= self.observer_entailment_threshold:
            return obs_prob, "observer_entailment"
        return 0.0, None

    def _score_with_backend(
        self,
        query_text: str,
        candidates: Sequence[TreeNode],
        tree: SoulTreeView,
    ) -> tuple[dict[str, float], float, str | None]:
        if self._scorer_fn is not None:
            obs_prob, obs_reason = self._check_onnx_observer(query_text)
            if obs_reason is not None:
                return ({node.id: 0.0 for node in candidates}, obs_prob, obs_reason)
            raw = self._scorer_fn(query_text, candidates)
            return (
                {node.id: max(0.0, min(1.0, float(raw.get(node.id, 0.0)))) for node in candidates},
                0.0,
                None,
            )

        if self.mode == "prototype_head":
            obs_prob, obs_reason = self._check_onnx_observer(query_text)
            if obs_reason is not None:
                return ({node.id: 0.0 for node in candidates}, obs_prob, obs_reason)
            model = self._load_prototype_head()
            scores = model.predict_scores(query_text, tree=tree)
            allowed = {n.id for n in candidates}
            return ({nid: float(val) for nid, val in scores.items() if nid in allowed}, 0.0, None)

        if self.mode == "gliclass":
            pipeline = self._load_gliclass()
            out = {node.id: 0.0 for node in candidates}
            bi_lookup: dict[str, float] = {}
            target_nodes: Sequence[TreeNode] = candidates
            if self.retriever_model_id:
                if self._loaded_retriever is None:
                    from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

                    self._loaded_retriever = SentenceTransformer(
                        self.retriever_model_id, device=self.compute_device.torch_device
                    )
                ranked = self._retrieve_with_biencoder(
                    self._loaded_retriever, query_text, candidates, tree
                )
                shortlist = ranked[: self.top_k]
                target_nodes = [n for n, _, _ in shortlist]
                bi_lookup = {n.id: sim for n, sim, _ in shortlist}

            label_to_id: dict[str, str] = {}
            labels: list[str] = []
            for node in target_nodes:
                short_label = (
                    f"{node.path[-2]} - {node.name}" if len(node.path) >= 2 else f"{node.category} - {node.name}"
                )
                label_to_id[short_label] = node.id
                labels.append(short_label)

            chunk_sz = max(1, int(self.gliclass_chunk_size))
            w_sum = max(self.bi_weight + self.cross_weight, 1e-6)
            for start in range(0, len(labels), chunk_sz):
                chunk = labels[start : start + chunk_sz]
                results = pipeline(query_text, chunk, threshold=0.0)
                items = results[0] if results and isinstance(results[0], list) else results
                for item in items or ():
                    lbl = item.get("label")
                    if lbl in label_to_id:
                        nid = label_to_id[lbl]
                        gl_score = max(0.0, min(1.0, float(item.get("score", 0.0))))
                        if nid in bi_lookup:
                            out[nid] = max(
                                0.0,
                                min(1.0, (self.bi_weight * bi_lookup[nid] + self.cross_weight * gl_score) / w_sum),
                            )
                        else:
                            out[nid] = gl_score
            return out, 0.0, None

        # mode == "hf_reranker": cached multi-facet bi-encoder retrieval + NLI CE verification
        bi, ce = self._load_hf_reranker()
        obs_logits = np.asarray(
            ce.predict([(query_text, "I am there to observe someone else's activity.")]),
            dtype=np.float64,
        )
        obs_prob = float(_entailment_prob_from_logits(obs_logits)[0])
        if obs_prob >= self.observer_entailment_threshold:
            return ({node.id: 0.0 for node in candidates}, obs_prob, "observer_entailment")

        ranked = self._retrieve_with_biencoder(bi, query_text, candidates, tree)
        shortlist = ranked[: self.top_k]
        pairs: list[tuple[str, str]] = []
        spans: list[tuple[TreeNode, float, int, int]] = []
        for node, bi_sim, nearest in shortlist:
            hyps = build_node_hypotheses(node, nearest_facet=nearest)
            st = len(pairs)
            for hyp in hyps:
                pairs.append((query_text, hyp))
            spans.append((node, bi_sim, st, len(pairs)))

        ce_raw = np.asarray(ce.predict(pairs), dtype=np.float64)
        ce_probs = _entailment_prob_from_logits(ce_raw)
        w_sum = max(self.bi_weight + self.cross_weight, 1e-6)
        out = {node.id: 0.0 for node in candidates}
        for node, bi_sim, st, en in spans:
            ce_p = float(ce_probs[st:en].max()) if en > st else 0.0
            out[node.id] = max(0.0, min(1.0, (self.bi_weight * bi_sim + self.cross_weight * ce_p) / w_sum))
        return out, 0.0, None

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
        raw_subset, obs_abstain, obs_reason = self._score_with_backend(query_text, candidates, tree)
        if obs_abstain >= self.abstain_threshold:
            zeros = {node.id: 0.0 for node in tree.nodes}
            return NodeScoringResult(
                raw_scores=zeros,
                coherent_scores=zeros,
                abstain_score=round(obs_abstain, 4),
                abstain_reason=obs_reason or "observer_entailment",
                candidates_evaluated=1,
                method=f"flat:{self.mode}",
            )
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
            secondary_min_ratio=self.secondary_min_ratio,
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

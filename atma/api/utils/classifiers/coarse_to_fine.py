"""Graph-theoretic coarse-to-fine Soul Tree classifier for unbounded taxonomies.

Scales cleanly from 100 nodes to 5,000+ nodes across arbitrary human subjects
without capping tree size and without the multiplicative error of greedy top-1 hops:

1. ``GraphSubtreeIndex`` (disk-persisted ``index.npz`` + ``index_meta.json`` with
   incremental node-diff re-embed and precomputed CSLS hubness ``r_K(n)``):
   - Partitions the Soul Tree into contiguous L1 **Pillar Subtrees** carrying diverse
     farthest-first prototypes, positive/negative multi-facet vectors, and per-node
     CSLS hubness baselines.
   - Builds a sub-millisecond BM25+ sparse inverted index with action-verb/numeral
     downweighting for exact entity/proper-noun recall.
2. **Stage 1 — Hybrid Coarse Multi-Subtree Beam Filter + Sparse Recall:**
   - Scores all roots and L1 pillar subtrees in ONE vectorized matrix-vector multiply
     (<0.2ms even on 5,000+ node graphs), pruning 85-99% of irrelevant subtrees.
3. **Stage 2 — Subtree-Scoped Fine Retrieval + CSLS Hubness Norm + Safety-Net Teleport + RRF:**
   - Computes multi-facet cosine similarity + ``excludes`` contrastive penalty +
     CSLS hubness suppression ONLY for surviving beam subtrees and teleported leaves.
   - Fuses dense and content-gated BM25+ sparse rankings via Reciprocal Rank Fusion (RRF).
4. **Stage 3 — Open-Set OOD Floor + Conditional Contradiction-Aware NLI Reranking:**
   - Rejects OOD inputs below ``ood_bi_floor`` BEFORE cross-encoder invocation so NLI
     spikes can never lift unrelated chores/errands above threshold.
   - Triggers DeBERTa NLI ONLY in the ambiguity band (``[nli_bi_floor, nli_bi_clear]``
     or tight top-1/top-2 margin), over <=4 candidates x <=2 concise hypotheses (<=8 pairs),
     scoring contradiction-aware evidence (``p_entail - 0.5 * p_contra``) while preserving
     neutral bi-encoder scores and enforcing C-HMCNN hierarchy coherence.
5. **Selection — dense/sparse agreement (``classify`` only; ``score_nodes`` is unchanged):**
   - Low-band answer: a top-1 between ``low_band_floor`` and ``primary_threshold`` is answered
     (instead of abstaining) only when a content BM25+ hit of at least
     ``sparse_teleport_threshold`` lies on its branch. Such answers carry the method
     ``LOW_BAND_METHOD`` so no Platt calibration fitted on ``coarse_to_fine`` can lift them
     over the auto-tag gate.
   - Cross-branch tie-break: when a candidate on another branch is within ``tie_margin`` of the
     dense top-1, the one the sparse retriever clearly backs (by ``tie_sparse_lead``) wins.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass, replace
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
from .flat_discriminative import (
    CrossEncoderFn,
    NodeScoringResult,
    ONNXCrossEncoder,
    ONNXTextEncoder,
    _entailment_prob_from_logits,
    _is_ancestor,
    _nli_probs_from_logits,
    build_concise_node_hypotheses,
    build_node_document,
    build_node_facets,
    enforce_hierarchy_coherence,
    result_from_node_scores,
    select_multilabel_nodes,
)
from .hybrid_sparse import BM25SparseIndex, SparseHit, reciprocal_rank_fusion
from .memory import HashingTextEncoder, TextEncoder, format_input_text
from .runtime import compute_tree_hash

INDEX_SCHEMA_VERSION = 2

# Method of a low-band answer (below ``primary_threshold``, kept because the sparse retriever
# agrees). Deliberately not ``coarse_to_fine:*`` so ``Calibration.applies_to`` never remaps it:
# a Platt map fitted on the normal selection gate would lift these weak answers to auto-tag.
LOW_BAND_METHOD = "coarse_to_fine+sparse_agree"
# Abstention reasons that only mean "top-1 was below the selection gate" (and so may be
# reconsidered with sparse agreement); every other abstention stands.
_LOW_CONFIDENCE_REASONS = frozenset({"low_confidence", "ood_below_bi_floor"})


def _l2_normalize_rows(matrix: np.ndarray) -> np.ndarray:
    arr = np.asarray(matrix, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    if arr.size == 0:
        return arr
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return (arr / np.maximum(norms, 1e-12)).astype(np.float32)


def _l2_normalize_vec(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    return (arr / max(norm, 1e-12)).astype(np.float32)


def compute_node_content_hash(node: TreeNode) -> str:
    """Deterministic SHA-256 fingerprint of all semantic fields of a single ``TreeNode``."""
    payload = {
        "id": node.id,
        "name": node.name,
        "category": node.category,
        "parent": node.parent,
        "path": list(node.path),
        "description": node.description,
        "outcome": node.outcome,
        "includes": list(getattr(node, "includes", ()) or ()),
        "excludes": list(getattr(node, "excludes", ()) or ()),
        "examples": list(node.examples),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def compute_encoder_id(encoder: Any) -> str:
    """Compute a fast deterministic identifier for an encoder to key disk caches."""
    if encoder is None:
        return "none"
    if isinstance(encoder, ONNXTextEncoder):
        weights = encoder.nlp_dir / "encoder.onnx"
        try:
            st = weights.stat()
            h = hashlib.sha256()
            h.update(str(st.st_size).encode("ascii"))
            with weights.open("rb") as fh:
                h.update(fh.read(65536))
                if st.st_size > 65536:
                    fh.seek(max(0, st.st_size - 65536))
                    h.update(fh.read(65536))
            return f"onnx:{h.hexdigest()[:16]}"
        except OSError:
            return f"onnx:{encoder.nlp_dir}"
    if isinstance(encoder, HashingTextEncoder):
        return f"hashing:d={encoder.dim}:ng={encoder.char_ngram_range[0]}-{encoder.char_ngram_range[1]}"
    mod = getattr(type(encoder), "__module__", "")
    qual = getattr(type(encoder), "__qualname__", type(encoder).__name__)
    return f"custom:{mod}.{qual}"


def _compute_csls_hubness(
    node_centroid_vecs: np.ndarray,
    *,
    csls_k: int = 10,
    block_size: int = 512,
) -> tuple[np.ndarray, float]:
    """Precompute per-node CSLS mean top-K neighbor similarity ``r_K(n)``.

    Uses chunked BLAS matmuls so 5,000 nodes consumes <12MB peak temporary memory
    and finishes in tens of milliseconds with zero query-time neighbor search overhead.
    """
    n = int(len(node_centroid_vecs))
    if n <= 1:
        return np.zeros((n,), dtype=np.float32), 0.0
    k = max(1, min(int(csls_k), n - 1))
    vecs = np.asarray(node_centroid_vecs, dtype=np.float32)
    vecs_t = vecs.T
    hubness = np.zeros((n,), dtype=np.float32)

    for start in range(0, n, block_size):
        end = min(n, start + block_size)
        sims = vecs[start:end] @ vecs_t  # (B, N)
        # Mask self-similarity on diagonal
        row_idx = np.arange(end - start)
        col_idx = np.arange(start, end)
        sims[row_idx, col_idx] = -2.0
        if k < n:
            top_k_vals = np.partition(sims, n - k, axis=1)[:, n - k :]
        else:
            top_k_vals = sims
        hubness[start:end] = np.maximum(0.0, top_k_vals).mean(axis=1).astype(np.float32)

    return hubness, float(hubness.mean()) if n > 0 else 0.0


def _select_diverse_prototypes(
    seed_vec: np.ndarray,
    pool_vecs: np.ndarray,
    max_prototypes: int,
) -> np.ndarray:
    """Deterministic farthest-first prototype selection starting from ``seed_vec``.

    Guarantees that even when a coarse pillar grows to dozens or hundreds of deep
    descendants, its coarse bank stays O(max_prototypes) while covering every distinct
    semantic sub-cluster inside the subtree.
    """
    seed = _l2_normalize_vec(seed_vec).reshape(1, -1)
    if max_prototypes <= 1 or len(pool_vecs) == 0:
        return seed
    if len(pool_vecs) + 1 <= max_prototypes:
        return np.vstack([seed, pool_vecs.astype(np.float32)])

    selected_indices: list[int] = []
    max_sim_to_sel = (pool_vecs @ seed[0]).astype(np.float32)
    budget = max_prototypes - 1
    for _ in range(budget):
        best_idx = int(np.argmin(max_sim_to_sel))
        selected_indices.append(best_idx)
        chosen = pool_vecs[best_idx]
        sims = pool_vecs @ chosen
        max_sim_to_sel = np.maximum(max_sim_to_sel, sims)
        max_sim_to_sel[best_idx] = 2.0

    chosen_vecs = pool_vecs[selected_indices].astype(np.float32)
    return np.vstack([seed, chosen_vecs])


def _resolve_l1_pillar_id(node: TreeNode, tree: SoulTreeView) -> str:
    """Return the L1 ancestor id (direct child of a root) owning ``node``."""
    cur = node
    seen: set[str] = set()
    while cur.parent is not None and cur.id not in seen:
        seen.add(cur.id)
        parent = tree.get_node(cur.parent)
        if parent is None:
            break
        cur = parent
    return cur.id


def _build_root_texts(tree: SoulTreeView) -> list[str]:
    root_texts: list[str] = []
    for root in tree.roots:
        desc, outcome = tree.root_profile(root)
        l1_names = [n.name for n in tree.children_of(root, None)[:12]]
        suffix = f" Subtopics: {', '.join(l1_names)}." if l1_names else ""
        root_texts.append(f"{root}. {desc} {outcome}{suffix}".strip())
    return root_texts


def _group_nodes_by_pillar(tree: SoulTreeView) -> tuple[list[TreeNode], dict[str, list[TreeNode]]]:
    pillar_order: list[TreeNode] = []
    pillar_members: dict[str, list[TreeNode]] = {}
    for root in tree.roots:
        for l1 in tree.children_of(root, None):
            pillar_order.append(l1)
            pillar_members[l1.id] = [l1]

    for node in tree.nodes:
        if node.parent is None:
            if node.id not in pillar_members:
                pillar_order.append(node)
                pillar_members[node.id] = [node]
            continue
        pid = _resolve_l1_pillar_id(node, tree)
        if pid not in pillar_members:
            owner = tree.get_node(pid) or node
            pillar_order.append(owner)
            pillar_members[pid] = [owner]
        if node.id != pid:
            pillar_members[pid].append(node)
    return pillar_order, pillar_members


@dataclass(frozen=True)
class PillarSubtree:
    """Contiguous index metadata for one L1 pillar subtree."""

    pillar_idx: int
    pillar_node: TreeNode
    root: str
    root_idx: int
    node_start: int
    node_end: int
    pos_facet_start: int
    pos_facet_end: int
    neg_facet_start: int
    neg_facet_end: int
    coarse_proto_start: int
    coarse_proto_end: int

    @property
    def node_count(self) -> int:
        return self.node_end - self.node_start

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "pillar_idx": self.pillar_idx,
            "pillar_node_id": self.pillar_node.id,
            "root": self.root,
            "root_idx": self.root_idx,
            "node_start": self.node_start,
            "node_end": self.node_end,
            "pos_facet_start": self.pos_facet_start,
            "pos_facet_end": self.pos_facet_end,
            "neg_facet_start": self.neg_facet_start,
            "neg_facet_end": self.neg_facet_end,
            "coarse_proto_start": self.coarse_proto_start,
            "coarse_proto_end": self.coarse_proto_end,
        }


def _assemble_index_from_node_vectors(
    *,
    tree: SoulTreeView,
    pillar_order: Sequence[TreeNode],
    pillar_members: Mapping[str, list[TreeNode]],
    node_doc_vec_map: Mapping[str, np.ndarray],
    node_pos_texts_map: Mapping[str, list[str]],
    node_pos_vecs_map: Mapping[str, np.ndarray],
    node_neg_vecs_map: Mapping[str, np.ndarray],
    root_vecs: np.ndarray,
    root_texts: Sequence[str],
    max_pillar_prototypes: int,
    csls_k: int,
    encoder_id: str,
    build_stats: dict[str, Any] | None = None,
) -> "GraphSubtreeIndex":
    """Assemble contiguous ``GraphSubtreeIndex`` arrays, Stage-1 matrix, CSLS, and BM25+."""
    thash = compute_tree_hash(tree)
    roots = tuple(tree.roots)
    root_to_idx = {r: i for i, r in enumerate(roots)}

    ordered_nodes: list[TreeNode] = []
    node_hashes: dict[str, str] = {}
    node_pillar_indices: list[int] = []
    doc_vec_list: list[np.ndarray] = []
    pos_facet_texts: list[str] = []
    pos_facet_vec_blocks: list[np.ndarray] = []
    node_pos_spans: list[tuple[int, int]] = []
    neg_facet_vec_blocks: list[np.ndarray] = []
    node_neg_spans: list[tuple[int, int]] = []

    pillar_node_ranges: list[tuple[int, int]] = []
    pillar_pos_ranges: list[tuple[int, int]] = []
    pillar_neg_ranges: list[tuple[int, int]] = []

    pos_cursor = 0
    neg_cursor = 0
    dim = 1
    for v in node_doc_vec_map.values():
        dim = int(len(v))
        break

    for p_idx, pillar_node in enumerate(pillar_order):
        members = pillar_members[pillar_node.id]
        n_start = len(ordered_nodes)
        p_start = pos_cursor
        g_start = neg_cursor
        for node in members:
            ordered_nodes.append(node)
            node_hashes[node.id] = compute_node_content_hash(node)
            node_pillar_indices.append(p_idx)
            doc_vec_list.append(node_doc_vec_map[node.id])

            p_texts = node_pos_texts_map[node.id]
            p_vecs = node_pos_vecs_map[node.id]
            nf_p_start = pos_cursor
            pos_facet_texts.extend(p_texts)
            if len(p_vecs) > 0:
                pos_facet_vec_blocks.append(p_vecs)
                pos_cursor += len(p_vecs)
            node_pos_spans.append((nf_p_start, pos_cursor))

            n_vecs = node_neg_vecs_map[node.id]
            nf_g_start = neg_cursor
            if len(n_vecs) > 0:
                neg_facet_vec_blocks.append(n_vecs)
                neg_cursor += len(n_vecs)
            node_neg_spans.append((nf_g_start, neg_cursor))

        pillar_node_ranges.append((n_start, len(ordered_nodes)))
        pillar_pos_ranges.append((p_start, pos_cursor))
        pillar_neg_ranges.append((g_start, neg_cursor))

    if not ordered_nodes:
        empty_mat = np.zeros((0, 1), dtype=np.float32)
        return GraphSubtreeIndex(
            tree_hash=thash,
            roots=roots,
            pillars=(),
            ordered_nodes=(),
            id_to_idx={},
            node_pillar_idx=np.zeros((0,), dtype=np.int32),
            doc_vecs=empty_mat,
            node_centroid_vecs=empty_mat,
            pos_facet_texts=(),
            pos_facet_vecs=empty_mat,
            node_pos_spans=(),
            neg_facet_vecs=empty_mat,
            node_neg_spans=(),
            stage1_matrix=empty_mat,
            num_coarse_protos=0,
            pillar_proto_starts=np.zeros((0,), dtype=np.int64),
            pillar_root_indices=np.zeros((0,), dtype=np.int64),
            node_hubness=np.zeros((0,), dtype=np.float32),
            global_mean_hubness=0.0,
            csls_k=csls_k,
            encoder_id=encoder_id,
            node_hashes={},
            root_vecs=empty_mat,
            root_texts=tuple(root_texts),
            max_pillar_prototypes=max_pillar_prototypes,
            sparse_index=BM25SparseIndex.build(()),
            build_stats=build_stats or {},
        )

    doc_vecs = np.vstack(doc_vec_list).astype(np.float32)
    dim = int(doc_vecs.shape[1])
    pos_facet_vecs = (
        np.vstack(pos_facet_vec_blocks).astype(np.float32)
        if pos_facet_vec_blocks
        else np.zeros((0, dim), dtype=np.float32)
    )
    neg_facet_vecs = (
        np.vstack(neg_facet_vec_blocks).astype(np.float32)
        if neg_facet_vec_blocks
        else np.zeros((0, dim), dtype=np.float32)
    )

    node_centroid_vecs = np.zeros((len(ordered_nodes), dim), dtype=np.float32)
    for idx, (ps, pe) in enumerate(node_pos_spans):
        if pe > ps:
            mean_f = _l2_normalize_vec(pos_facet_vecs[ps:pe].mean(axis=0))
            node_centroid_vecs[idx] = _l2_normalize_vec(0.60 * mean_f + 0.40 * doc_vecs[idx])
        else:
            node_centroid_vecs[idx] = doc_vecs[idx]

    node_hubness, global_mean_hubness = _compute_csls_hubness(
        node_centroid_vecs, csls_k=csls_k
    )

    coarse_proto_blocks: list[np.ndarray] = []
    pillar_summary_vecs: list[np.ndarray] = []
    pillars: list[PillarSubtree] = []
    pillar_proto_starts: list[int] = []
    pillar_root_indices: list[int] = []
    proto_cursor = 0

    for p_idx, pillar_node in enumerate(pillar_order):
        n_start, n_end = pillar_node_ranges[p_idx]
        p_start, p_end = pillar_pos_ranges[p_idx]
        g_start, g_end = pillar_neg_ranges[p_idx]
        r_idx = root_to_idx.get(pillar_node.category, 0)

        sub_pos_facets = (
            pos_facet_vecs[p_start:p_end]
            if p_end > p_start
            else np.zeros((0, dim), dtype=np.float32)
        )
        if n_end > n_start + 1:
            desc_centroids = node_centroid_vecs[n_start + 1 : n_end]
            desc_mean = _l2_normalize_vec(desc_centroids.mean(axis=0))
            summary_vec = _l2_normalize_vec(
                0.45 * node_centroid_vecs[n_start] + 0.55 * desc_mean
            )
        else:
            desc_centroids = np.zeros((0, dim), dtype=np.float32)
            summary_vec = node_centroid_vecs[n_start]

        budget = max(2, int(max_pillar_prototypes))
        if len(sub_pos_facets) + 1 <= budget:
            protos = _select_diverse_prototypes(
                doc_vecs[n_start], sub_pos_facets, max_prototypes=budget
            )
        else:
            child_budget = min(len(desc_centroids) + 1, max(2, budget // 2))
            child_protos = _select_diverse_prototypes(
                doc_vecs[n_start], desc_centroids, max_prototypes=child_budget
            )
            rem = budget - len(child_protos)
            if rem > 0 and len(sub_pos_facets) > 0:
                max_sim_to_sel = (sub_pos_facets @ child_protos.T).max(axis=1).astype(np.float32)
                extra_indices: list[int] = []
                for _ in range(min(rem, len(sub_pos_facets))):
                    best_i = int(np.argmin(max_sim_to_sel))
                    extra_indices.append(best_i)
                    sims = sub_pos_facets @ sub_pos_facets[best_i]
                    max_sim_to_sel = np.maximum(max_sim_to_sel, sims)
                    max_sim_to_sel[best_i] = 2.0
                protos = np.vstack([child_protos, sub_pos_facets[extra_indices]]).astype(np.float32)
            else:
                protos = child_protos

        c_start = proto_cursor
        proto_cursor += len(protos)
        coarse_proto_blocks.append(protos)
        pillar_summary_vecs.append(summary_vec)
        pillar_proto_starts.append(c_start)
        pillar_root_indices.append(r_idx)

        pillars.append(
            PillarSubtree(
                pillar_idx=p_idx,
                pillar_node=pillar_node,
                root=pillar_node.category,
                root_idx=r_idx,
                node_start=n_start,
                node_end=n_end,
                pos_facet_start=p_start,
                pos_facet_end=p_end,
                neg_facet_start=g_start,
                neg_facet_end=g_end,
                coarse_proto_start=c_start,
                coarse_proto_end=proto_cursor,
            )
        )

    coarse_protos_mat = np.vstack(coarse_proto_blocks).astype(np.float32)
    summary_mat = np.vstack(pillar_summary_vecs).astype(np.float32)
    root_mat = (
        root_vecs.astype(np.float32)
        if len(root_vecs) > 0
        else np.zeros((0, dim), dtype=np.float32)
    )
    stage1_matrix = np.vstack([coarse_protos_mat, summary_mat, root_mat]).astype(np.float32)

    return GraphSubtreeIndex(
        tree_hash=thash,
        roots=roots,
        pillars=tuple(pillars),
        ordered_nodes=tuple(ordered_nodes),
        id_to_idx={node.id: i for i, node in enumerate(ordered_nodes)},
        node_pillar_idx=np.asarray(node_pillar_indices, dtype=np.int32),
        doc_vecs=doc_vecs,
        node_centroid_vecs=node_centroid_vecs,
        pos_facet_texts=tuple(pos_facet_texts),
        pos_facet_vecs=pos_facet_vecs,
        node_pos_spans=tuple(node_pos_spans),
        neg_facet_vecs=neg_facet_vecs,
        node_neg_spans=tuple(node_neg_spans),
        stage1_matrix=stage1_matrix,
        num_coarse_protos=len(coarse_protos_mat),
        pillar_proto_starts=np.asarray(pillar_proto_starts, dtype=np.int64),
        pillar_root_indices=np.asarray(pillar_root_indices, dtype=np.int64),
        node_hubness=node_hubness,
        global_mean_hubness=global_mean_hubness,
        csls_k=csls_k,
        encoder_id=encoder_id,
        node_hashes=node_hashes,
        root_vecs=root_mat,
        root_texts=tuple(root_texts),
        max_pillar_prototypes=max_pillar_prototypes,
        sparse_index=None,
        build_stats=build_stats or {},
    )


class GraphSubtreeIndex:
    """Precomputed coarse-to-fine vector + BM25+ + CSLS index for a ``SoulTreeView``.

    Supports:
    - Disk persistence via ``save(cache_dir)`` / ``load(cache_dir, tree, ...)``
      (``index.npz`` + ``index_meta.json`` keyed by ``tree_hash`` and ``encoder_id``).
    - Incremental node-diff re-embedding via ``update_incremental(prev, new_tree, encode_fn)``
      so editing or adding a few nodes only encodes changed nodes instead of rebuilding all.
    - Precomputed per-node CSLS hubness baselines ``r_K(n)`` with zero query-time overhead.
    """

    def __init__(
        self,
        *,
        tree_hash: str,
        roots: tuple[str, ...],
        pillars: tuple[PillarSubtree, ...],
        ordered_nodes: tuple[TreeNode, ...],
        id_to_idx: dict[str, int],
        node_pillar_idx: np.ndarray,
        doc_vecs: np.ndarray,
        node_centroid_vecs: np.ndarray,
        pos_facet_texts: tuple[str, ...],
        pos_facet_vecs: np.ndarray,
        node_pos_spans: tuple[tuple[int, int], ...],
        neg_facet_vecs: np.ndarray,
        node_neg_spans: tuple[tuple[int, int], ...],
        stage1_matrix: np.ndarray,
        num_coarse_protos: int,
        pillar_proto_starts: np.ndarray,
        pillar_root_indices: np.ndarray,
        node_hubness: np.ndarray | None = None,
        global_mean_hubness: float = 0.0,
        csls_k: int = 10,
        encoder_id: str = "",
        node_hashes: dict[str, str] | None = None,
        root_vecs: np.ndarray | None = None,
        root_texts: tuple[str, ...] = (),
        max_pillar_prototypes: int = 32,
        sparse_index: BM25SparseIndex | None = None,
        build_stats: dict[str, Any] | None = None,
    ) -> None:
        self.tree_hash = tree_hash
        self.roots = roots
        self.pillars = pillars
        self.ordered_nodes = ordered_nodes
        self.id_to_idx = id_to_idx
        self.node_pillar_idx = node_pillar_idx
        self.doc_vecs = doc_vecs
        self.node_centroid_vecs = node_centroid_vecs
        self.pos_facet_texts = pos_facet_texts
        self.pos_facet_vecs = pos_facet_vecs
        self.node_pos_spans = node_pos_spans
        self.neg_facet_vecs = neg_facet_vecs
        self.node_neg_spans = node_neg_spans
        self.stage1_matrix = stage1_matrix
        self.num_coarse_protos = num_coarse_protos
        self.pillar_proto_starts = pillar_proto_starts
        self.pillar_root_indices = pillar_root_indices
        self.node_hubness = (
            node_hubness
            if node_hubness is not None
            else np.zeros((len(ordered_nodes),), dtype=np.float32)
        )
        self.global_mean_hubness = float(global_mean_hubness)
        self.csls_k = int(csls_k)
        self.encoder_id = str(encoder_id)
        self.node_hashes: dict[str, str] = (
            dict(node_hashes)
            if node_hashes is not None
            else {n.id: compute_node_content_hash(n) for n in ordered_nodes}
        )
        self.root_vecs = (
            root_vecs
            if root_vecs is not None
            else np.zeros((0, doc_vecs.shape[1] if doc_vecs.ndim == 2 and doc_vecs.size else 1), dtype=np.float32)
        )
        self.root_texts = tuple(root_texts)
        self.max_pillar_prototypes = int(max_pillar_prototypes)
        self._sparse_index: BM25SparseIndex | None = sparse_index
        self.build_stats: dict[str, Any] = dict(build_stats or {})

    @property
    def sparse_index(self) -> BM25SparseIndex:
        """Lazily build the BM25+ inverted index on first sparse search (keeps disk load <100ms)."""
        if self._sparse_index is None:
            self._sparse_index = BM25SparseIndex.build(self.ordered_nodes)
        return self._sparse_index

    @property
    def num_nodes(self) -> int:
        return len(self.ordered_nodes)

    @property
    def num_pillars(self) -> int:
        return len(self.pillars)

    @classmethod
    def build(
        cls,
        tree: SoulTreeView,
        encode_fn: Callable[[Sequence[str]], np.ndarray],
        *,
        max_pillar_prototypes: int = 32,
        csls_k: int = 10,
        encoder_id: str = "",
    ) -> "GraphSubtreeIndex":
        """Build a contiguous coarse-to-fine index for ``tree`` via ``encode_fn``."""
        t0 = time.perf_counter()
        pillar_order, pillar_members = _group_nodes_by_pillar(tree)
        flat_nodes = [node for p in pillar_order for node in pillar_members[p.id]]

        if not flat_nodes:
            empty = np.zeros((0, 1), dtype=np.float32)
            return _assemble_index_from_node_vectors(
                tree=tree,
                pillar_order=(),
                pillar_members={},
                node_doc_vec_map={},
                node_pos_texts_map={},
                node_pos_vecs_map={},
                node_neg_vecs_map={},
                root_vecs=empty,
                root_texts=(),
                max_pillar_prototypes=max_pillar_prototypes,
                csls_k=csls_k,
                encoder_id=encoder_id,
                build_stats={"mode": "full", "reembedded_nodes": 0, "reused_nodes": 0},
            )

        doc_texts: list[str] = []
        pos_texts_all: list[str] = []
        pos_spans: list[tuple[int, int]] = []
        neg_texts_all: list[str] = []
        neg_spans: list[tuple[int, int]] = []
        node_pos_texts_map: dict[str, list[str]] = {}

        for node in flat_nodes:
            doc_text, _ = build_node_document(node, tree)
            doc_texts.append(doc_text)
            pos_f, neg_f = build_node_facets(node, tree)
            node_pos_texts_map[node.id] = pos_f
            ps = len(pos_texts_all)
            pos_texts_all.extend(pos_f)
            pos_spans.append((ps, len(pos_texts_all)))
            ns = len(neg_texts_all)
            neg_texts_all.extend(neg_f)
            neg_spans.append((ns, len(neg_texts_all)))

        root_texts = _build_root_texts(tree)
        doc_vecs = _l2_normalize_rows(encode_fn(doc_texts))
        dim = int(doc_vecs.shape[1])
        pos_vecs = (
            _l2_normalize_rows(encode_fn(pos_texts_all))
            if pos_texts_all
            else np.zeros((0, dim), dtype=np.float32)
        )
        neg_vecs = (
            _l2_normalize_rows(encode_fn(neg_texts_all))
            if neg_texts_all
            else np.zeros((0, dim), dtype=np.float32)
        )
        root_vecs = (
            _l2_normalize_rows(encode_fn(root_texts))
            if root_texts
            else np.zeros((0, dim), dtype=np.float32)
        )

        node_doc_vec_map: dict[str, np.ndarray] = {}
        node_pos_vecs_map: dict[str, np.ndarray] = {}
        node_neg_vecs_map: dict[str, np.ndarray] = {}
        for idx, node in enumerate(flat_nodes):
            node_doc_vec_map[node.id] = doc_vecs[idx]
            ps, pe = pos_spans[idx]
            node_pos_vecs_map[node.id] = pos_vecs[ps:pe] if pe > ps else np.zeros((0, dim), dtype=np.float32)
            ns, ne = neg_spans[idx]
            node_neg_vecs_map[node.id] = neg_vecs[ns:ne] if ne > ns else np.zeros((0, dim), dtype=np.float32)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return _assemble_index_from_node_vectors(
            tree=tree,
            pillar_order=pillar_order,
            pillar_members=pillar_members,
            node_doc_vec_map=node_doc_vec_map,
            node_pos_texts_map=node_pos_texts_map,
            node_pos_vecs_map=node_pos_vecs_map,
            node_neg_vecs_map=node_neg_vecs_map,
            root_vecs=root_vecs,
            root_texts=root_texts,
            max_pillar_prototypes=max_pillar_prototypes,
            csls_k=csls_k,
            encoder_id=encoder_id,
            build_stats={
                "mode": "full",
                "reembedded_nodes": len(flat_nodes),
                "reused_nodes": 0,
                "removed_nodes": 0,
                "build_ms": round(elapsed_ms, 2),
            },
        )

    @classmethod
    def update_incremental(
        cls,
        prev: "GraphSubtreeIndex",
        new_tree: SoulTreeView,
        encode_fn: Callable[[Sequence[str]], np.ndarray],
        *,
        max_pillar_prototypes: int | None = None,
        csls_k: int | None = None,
        encoder_id: str | None = None,
    ) -> "GraphSubtreeIndex":
        """Incrementally update ``prev`` onto ``new_tree``, encoding ONLY added/modified nodes."""
        t0 = time.perf_counter()
        eff_max_proto = prev.max_pillar_prototypes if max_pillar_prototypes is None else int(max_pillar_prototypes)
        eff_csls_k = prev.csls_k if csls_k is None else int(csls_k)
        eff_enc_id = prev.encoder_id if encoder_id is None else str(encoder_id)

        pillar_order, pillar_members = _group_nodes_by_pillar(new_tree)
        flat_nodes = [node for p in pillar_order for node in pillar_members[p.id]]

        node_doc_vec_map: dict[str, np.ndarray] = {}
        node_pos_texts_map: dict[str, list[str]] = {}
        node_pos_vecs_map: dict[str, np.ndarray] = {}
        node_neg_vecs_map: dict[str, np.ndarray] = {}

        changed_nodes: list[TreeNode] = []
        reused_count = 0
        for node in flat_nodes:
            new_hash = compute_node_content_hash(node)
            old_idx = prev.id_to_idx.get(node.id)
            if old_idx is not None and prev.node_hashes.get(node.id) == new_hash:
                node_doc_vec_map[node.id] = prev.doc_vecs[old_idx]
                ps, pe = prev.node_pos_spans[old_idx]
                node_pos_texts_map[node.id] = list(prev.pos_facet_texts[ps:pe])
                node_pos_vecs_map[node.id] = prev.pos_facet_vecs[ps:pe]
                ns, ne = prev.node_neg_spans[old_idx]
                node_neg_vecs_map[node.id] = prev.neg_facet_vecs[ns:ne]
                reused_count += 1
            else:
                changed_nodes.append(node)

        dim = int(prev.doc_vecs.shape[1]) if prev.doc_vecs.ndim == 2 and prev.doc_vecs.size else 0
        if changed_nodes:
            c_doc_texts: list[str] = []
            c_pos_texts: list[str] = []
            c_pos_spans: list[tuple[int, int]] = []
            c_neg_texts: list[str] = []
            c_neg_spans: list[tuple[int, int]] = []
            for node in changed_nodes:
                doc_text, _ = build_node_document(node, new_tree)
                c_doc_texts.append(doc_text)
                pos_f, neg_f = build_node_facets(node, new_tree)
                node_pos_texts_map[node.id] = pos_f
                ps = len(c_pos_texts)
                c_pos_texts.extend(pos_f)
                c_pos_spans.append((ps, len(c_pos_texts)))
                ns = len(c_neg_texts)
                c_neg_texts.extend(neg_f)
                c_neg_spans.append((ns, len(c_neg_texts)))

            c_doc_vecs = _l2_normalize_rows(encode_fn(c_doc_texts))
            dim = int(c_doc_vecs.shape[1])
            c_pos_vecs = (
                _l2_normalize_rows(encode_fn(c_pos_texts))
                if c_pos_texts
                else np.zeros((0, dim), dtype=np.float32)
            )
            c_neg_vecs = (
                _l2_normalize_rows(encode_fn(c_neg_texts))
                if c_neg_texts
                else np.zeros((0, dim), dtype=np.float32)
            )
            for idx, node in enumerate(changed_nodes):
                node_doc_vec_map[node.id] = c_doc_vecs[idx]
                ps, pe = c_pos_spans[idx]
                node_pos_vecs_map[node.id] = c_pos_vecs[ps:pe] if pe > ps else np.zeros((0, dim), dtype=np.float32)
                ns, ne = c_neg_spans[idx]
                node_neg_vecs_map[node.id] = c_neg_vecs[ns:ne] if ne > ns else np.zeros((0, dim), dtype=np.float32)

        new_root_texts = _build_root_texts(new_tree)
        if tuple(new_root_texts) == prev.root_texts and len(prev.root_vecs) == len(new_root_texts):
            root_vecs = prev.root_vecs
        elif new_root_texts:
            root_vecs = _l2_normalize_rows(encode_fn(new_root_texts))
        else:
            root_vecs = np.zeros((0, max(dim, 1)), dtype=np.float32)

        new_ids = {n.id for n in flat_nodes}
        removed_count = sum(1 for nid in prev.id_to_idx if nid not in new_ids)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return _assemble_index_from_node_vectors(
            tree=new_tree,
            pillar_order=pillar_order,
            pillar_members=pillar_members,
            node_doc_vec_map=node_doc_vec_map,
            node_pos_texts_map=node_pos_texts_map,
            node_pos_vecs_map=node_pos_vecs_map,
            node_neg_vecs_map=node_neg_vecs_map,
            root_vecs=root_vecs,
            root_texts=new_root_texts,
            max_pillar_prototypes=eff_max_proto,
            csls_k=eff_csls_k,
            encoder_id=eff_enc_id,
            build_stats={
                "mode": "incremental",
                "reembedded_nodes": len(changed_nodes),
                "reused_nodes": reused_count,
                "removed_nodes": removed_count,
                "build_ms": round(elapsed_ms, 2),
            },
        )

    def save(self, cache_dir: str | Path) -> Path:
        """Persist index arrays (``index.npz``) and metadata (``index_meta.json``) atomically."""
        dest = Path(cache_dir)
        dest.mkdir(parents=True, exist_ok=True)
        npz_path = dest / "index.npz"
        meta_path = dest / "index_meta.json"

        # Atomic NPZ write (uncompressed for <40ms load even at 5,000 nodes)
        fd_npz, tmp_npz = tempfile.mkstemp(dir=dest, suffix=".npz")
        os.close(fd_npz)
        try:
            np.savez(
                tmp_npz,
                doc_vecs=self.doc_vecs,
                node_centroid_vecs=self.node_centroid_vecs,
                pos_facet_vecs=self.pos_facet_vecs,
                neg_facet_vecs=self.neg_facet_vecs,
                stage1_matrix=self.stage1_matrix,
                node_pillar_idx=self.node_pillar_idx,
                pillar_proto_starts=self.pillar_proto_starts,
                pillar_root_indices=self.pillar_root_indices,
                node_hubness=self.node_hubness,
                root_vecs=self.root_vecs,
            )
            os.replace(tmp_npz, npz_path)
        finally:
            if os.path.exists(tmp_npz):
                os.unlink(tmp_npz)

        meta = {
            "schema_version": INDEX_SCHEMA_VERSION,
            "tree_hash": self.tree_hash,
            "encoder_id": self.encoder_id,
            "roots": list(self.roots),
            "root_texts": list(self.root_texts),
            "max_pillar_prototypes": self.max_pillar_prototypes,
            "csls_k": self.csls_k,
            "num_coarse_protos": self.num_coarse_protos,
            "global_mean_hubness": self.global_mean_hubness,
            "ordered_node_ids": [n.id for n in self.ordered_nodes],
            "node_hashes": self.node_hashes,
            "node_pos_spans": [list(sp) for sp in self.node_pos_spans],
            "node_neg_spans": [list(sp) for sp in self.node_neg_spans],
            "pos_facet_texts": list(self.pos_facet_texts),
            "pillars": [p.to_meta_dict() for p in self.pillars],
        }
        fd_meta, tmp_meta = tempfile.mkstemp(dir=dest, suffix=".json")
        try:
            with os.fdopen(fd_meta, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False)
            os.replace(tmp_meta, meta_path)
        finally:
            if os.path.exists(tmp_meta):
                os.unlink(tmp_meta)
        return dest

    @classmethod
    def load(
        cls,
        cache_dir: str | Path,
        tree: SoulTreeView,
        *,
        encoder_id: str = "",
        encode_fn: Callable[[Sequence[str]], np.ndarray] | None = None,
        allow_incremental: bool = True,
    ) -> "GraphSubtreeIndex | None":
        """Load a persisted ``GraphSubtreeIndex`` from ``cache_dir``.

        Returns:
        - Exact match (``tree_hash`` + ``encoder_id`` + all node content hashes match):
          zero-encode instant load from ``index.npz``.
        - Same ``encoder_id`` with modified/added/removed nodes + ``encode_fn`` provided:
          incremental node-diff re-embed via ``update_incremental``.
        - Missing files, schema mismatch, or encoder mismatch: ``None``.
        """
        t0 = time.perf_counter()
        src = Path(cache_dir)
        npz_path = src / "index.npz"
        meta_path = src / "index_meta.json"
        if not npz_path.is_file() or not meta_path.is_file():
            return None

        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict) or meta.get("schema_version") != INDEX_SCHEMA_VERSION:
            return None
        saved_enc_id = str(meta.get("encoder_id") or "")
        if encoder_id and saved_enc_id and saved_enc_id != encoder_id:
            return None

        try:
            with np.load(npz_path, allow_pickle=False) as data:
                doc_vecs = np.array(data["doc_vecs"], dtype=np.float32)
                node_centroid_vecs = np.array(data["node_centroid_vecs"], dtype=np.float32)
                pos_facet_vecs = np.array(data["pos_facet_vecs"], dtype=np.float32)
                neg_facet_vecs = np.array(data["neg_facet_vecs"], dtype=np.float32)
                stage1_matrix = np.array(data["stage1_matrix"], dtype=np.float32)
                node_pillar_idx = np.array(data["node_pillar_idx"], dtype=np.int32)
                pillar_proto_starts = np.array(data["pillar_proto_starts"], dtype=np.int64)
                pillar_root_indices = np.array(data["pillar_root_indices"], dtype=np.int64)
                node_hubness = np.array(data["node_hubness"], dtype=np.float32)
                root_vecs = np.array(data["root_vecs"], dtype=np.float32)
        except Exception:
            return None

        saved_ids: list[str] = [str(nid) for nid in (meta.get("ordered_node_ids") or ())]
        saved_hashes: dict[str, str] = {
            str(k): str(v) for k, v in (meta.get("node_hashes") or {}).items()
        }
        target_hash = compute_tree_hash(tree)

        # Check exact match first (structure + every node's semantic content hash)
        exact_match = meta.get("tree_hash") == target_hash and len(saved_ids) == tree.total_nodes
        resolved_nodes: list[TreeNode] = []
        if exact_match:
            for nid in saved_ids:
                node = tree.get_node(nid)
                if node is None or saved_hashes.get(nid) != compute_node_content_hash(node):
                    exact_match = False
                    break
                resolved_nodes.append(node)

        if exact_match:
            pillars: list[PillarSubtree] = []
            for pmeta in meta.get("pillars") or ():
                pnode = tree.get_node(str(pmeta["pillar_node_id"]))
                if pnode is None:
                    exact_match = False
                    break
                pillars.append(
                    PillarSubtree(
                        pillar_idx=int(pmeta["pillar_idx"]),
                        pillar_node=pnode,
                        root=str(pmeta["root"]),
                        root_idx=int(pmeta["root_idx"]),
                        node_start=int(pmeta["node_start"]),
                        node_end=int(pmeta["node_end"]),
                        pos_facet_start=int(pmeta["pos_facet_start"]),
                        pos_facet_end=int(pmeta["pos_facet_end"]),
                        neg_facet_start=int(pmeta["neg_facet_start"]),
                        neg_facet_end=int(pmeta["neg_facet_end"]),
                        coarse_proto_start=int(pmeta["coarse_proto_start"]),
                        coarse_proto_end=int(pmeta["coarse_proto_end"]),
                    )
                )

        if exact_match:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return cls(
                tree_hash=target_hash,
                roots=tuple(str(r) for r in (meta.get("roots") or ())),
                pillars=tuple(pillars),
                ordered_nodes=tuple(resolved_nodes),
                id_to_idx={n.id: i for i, n in enumerate(resolved_nodes)},
                node_pillar_idx=node_pillar_idx,
                doc_vecs=doc_vecs,
                node_centroid_vecs=node_centroid_vecs,
                pos_facet_texts=tuple(str(t) for t in (meta.get("pos_facet_texts") or ())),
                pos_facet_vecs=pos_facet_vecs,
                node_pos_spans=tuple((int(a), int(b)) for a, b in (meta.get("node_pos_spans") or ())),
                neg_facet_vecs=neg_facet_vecs,
                node_neg_spans=tuple((int(a), int(b)) for a, b in (meta.get("node_neg_spans") or ())),
                stage1_matrix=stage1_matrix,
                num_coarse_protos=int(meta.get("num_coarse_protos", 0)),
                pillar_proto_starts=pillar_proto_starts,
                pillar_root_indices=pillar_root_indices,
                node_hubness=node_hubness,
                global_mean_hubness=float(meta.get("global_mean_hubness", 0.0)),
                csls_k=int(meta.get("csls_k", 10)),
                encoder_id=saved_enc_id or encoder_id,
                node_hashes=saved_hashes,
                root_vecs=root_vecs,
                root_texts=tuple(str(t) for t in (meta.get("root_texts") or ())),
                max_pillar_prototypes=int(meta.get("max_pillar_prototypes", 32)),
                sparse_index=None,
                build_stats={
                    "mode": "disk_exact",
                    "reembedded_nodes": 0,
                    "reused_nodes": len(resolved_nodes),
                    "removed_nodes": 0,
                    "load_ms": round(elapsed_ms, 2),
                },
            )

        if not allow_incremental or encode_fn is None:
            return None

        # Reconstruct lightweight previous index carrier for incremental node-diff re-embed.
        prev_stub = cls(
            tree_hash=str(meta.get("tree_hash") or ""),
            roots=tuple(str(r) for r in (meta.get("roots") or ())),
            pillars=(),
            ordered_nodes=(),
            id_to_idx={nid: i for i, nid in enumerate(saved_ids)},
            node_pillar_idx=node_pillar_idx,
            doc_vecs=doc_vecs,
            node_centroid_vecs=node_centroid_vecs,
            pos_facet_texts=tuple(str(t) for t in (meta.get("pos_facet_texts") or ())),
            pos_facet_vecs=pos_facet_vecs,
            node_pos_spans=tuple((int(a), int(b)) for a, b in (meta.get("node_pos_spans") or ())),
            neg_facet_vecs=neg_facet_vecs,
            node_neg_spans=tuple((int(a), int(b)) for a, b in (meta.get("node_neg_spans") or ())),
            stage1_matrix=stage1_matrix,
            num_coarse_protos=int(meta.get("num_coarse_protos", 0)),
            pillar_proto_starts=pillar_proto_starts,
            pillar_root_indices=pillar_root_indices,
            node_hubness=node_hubness,
            global_mean_hubness=float(meta.get("global_mean_hubness", 0.0)),
            csls_k=int(meta.get("csls_k", 10)),
            encoder_id=saved_enc_id or encoder_id,
            node_hashes=saved_hashes,
            root_vecs=root_vecs,
            root_texts=tuple(str(t) for t in (meta.get("root_texts") or ())),
            max_pillar_prototypes=int(meta.get("max_pillar_prototypes", 32)),
            sparse_index=BM25SparseIndex.build(()),
        )
        return cls.update_incremental(
            prev_stub,
            tree,
            encode_fn,
            encoder_id=encoder_id or saved_enc_id,
        )


class CoarseToFineGraphClassifier:
    """Graph-theoretic coarse-to-fine Soul Tree classifier for unbounded taxonomies.

    Implements ``SoulTreeClassifier`` and exposes ``score_nodes()`` so it plugs directly
    into ``DualSystemClassifier``, ``bakeoff.py``, and ``router.py`` via ``get_classifier``.
    """

    name = "coarse-to-fine"

    def __init__(
        self,
        nlp_dir: str | Path | None = None,
        *,
        cache_dir: str | Path | None = None,
        device: str = "auto",
        beam_width: int = 4,
        beam_margin: float = 0.08,
        max_beam_pillars: int = 6,
        max_pillar_prototypes: int = 32,
        top_k: int = 8,
        teleport_k: int = 2,
        teleport_threshold: float = 0.58,
        bi_weight: float = 0.75,
        cross_weight: float = 0.25,
        exclude_penalty: float = 0.25,
        enable_sparse: bool = True,
        sparse_weight: float = 0.12,
        sparse_teleport_threshold: float = 0.42,
        rrf_k: int = 60,
        csls_k: int = 10,
        csls_weight: float = 0.22,
        nli_conditional: bool = True,
        nli_top_k: int = 4,
        nli_bi_floor: float | None = None,
        nli_bi_clear: float = 0.68,
        nli_margin_clear: float = 0.10,
        ood_bi_floor: float | None = None,
        primary_threshold: float = 0.37,
        secondary_threshold: float = 0.37,
        secondary_min_ratio: float = 0.84,
        abstain_threshold: float = 0.72,
        observer_entailment_threshold: float = 0.80,
        low_band_floor: float | None = 0.30,
        tie_margin: float = 0.04,
        tie_sparse_lead: float = 0.20,
        max_tags: int = 2,
        allow_same_root_multi: bool = True,
        bi_encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray] | None = None,
        cross_encoder: Any | CrossEncoderFn | None = None,
        name: str | None = None,
    ) -> None:
        self.nlp_dir = Path(nlp_dir) if nlp_dir else None
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.device = device
        self.beam_width = max(1, int(beam_width))
        self.beam_margin = max(0.0, float(beam_margin))
        self.max_beam_pillars = max(self.beam_width, int(max_beam_pillars))
        self.max_pillar_prototypes = max(2, int(max_pillar_prototypes))
        self.top_k = max(1, int(top_k))
        self.teleport_k = max(0, int(teleport_k))
        self.teleport_threshold = float(teleport_threshold)
        self.bi_weight = float(bi_weight)
        self.cross_weight = float(cross_weight)
        self.exclude_penalty = float(exclude_penalty)
        self.enable_sparse = bool(enable_sparse)
        self.sparse_weight = max(0.0, float(sparse_weight))
        self.sparse_teleport_threshold = float(sparse_teleport_threshold)
        self.rrf_k = max(1, int(rrf_k))
        self.csls_k = max(1, int(csls_k))
        self.csls_weight = max(0.0, float(csls_weight))
        self.nli_conditional = bool(nli_conditional)
        self.nli_top_k = max(1, int(nli_top_k))
        self.nli_bi_floor = nli_bi_floor
        self.nli_bi_clear = float(nli_bi_clear)
        self.nli_margin_clear = float(nli_margin_clear)
        self.ood_bi_floor = ood_bi_floor
        self.primary_threshold = float(primary_threshold)
        self.secondary_threshold = float(secondary_threshold)
        self.secondary_min_ratio = float(secondary_min_ratio)
        self.abstain_threshold = float(abstain_threshold)
        self.observer_entailment_threshold = float(observer_entailment_threshold)
        self.low_band_floor = None if low_band_floor is None else float(low_band_floor)
        self.tie_margin = max(0.0, float(tie_margin))
        self.tie_sparse_lead = max(0.0, float(tie_sparse_lead))
        self.max_tags = max(1, int(max_tags))
        self.allow_same_root_multi = bool(allow_same_root_multi)
        self._bi_encoder = bi_encoder
        self._cross_encoder = cross_encoder
        self._onnx_loaded = False
        self._index_cache: dict[str, GraphSubtreeIndex] = {}
        self.last_diagnostics: dict[str, Any] = {}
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
            self._bi_encoder = HashingTextEncoder()

    def _is_neural_bi_encoder(self) -> bool:
        self._ensure_models()
        return isinstance(self._bi_encoder, ONNXTextEncoder)

    def _effective_ood_bi_floor(self) -> float:
        if self.ood_bi_floor is not None:
            return float(self.ood_bi_floor)
        return 0.34 if self._is_neural_bi_encoder() else 0.0

    def _effective_nli_bi_floor(self) -> float:
        if self.nli_bi_floor is not None:
            return float(self.nli_bi_floor)
        return 0.34 if self._is_neural_bi_encoder() else 0.0

    def _encode(self, texts: Sequence[str]) -> np.ndarray:
        self._ensure_models()
        enc = self._bi_encoder
        if hasattr(enc, "encode") and callable(enc.encode):
            vecs = np.asarray(enc.encode(texts), dtype=np.float32)
        else:
            vecs = np.asarray(enc(texts), dtype=np.float32)  # type: ignore[operator]
        return _l2_normalize_rows(vecs)

    def _predict_nli(self, pairs: Sequence[tuple[str, str]]) -> tuple[np.ndarray, np.ndarray]:
        """Return ``(entail_probs, contra_probs)`` for premise/hypothesis pairs."""
        self._ensure_models()
        ce = self._cross_encoder
        if ce is None or not pairs:
            empty = np.zeros((len(pairs),), dtype=np.float32)
            return empty, empty
        if hasattr(ce, "predict_nli") and callable(ce.predict_nli):
            ent, con = ce.predict_nli(pairs)
            return np.asarray(ent, dtype=np.float32), np.asarray(con, dtype=np.float32)
        if hasattr(ce, "predict_entailment") and callable(ce.predict_entailment):
            ent = np.asarray(ce.predict_entailment(pairs), dtype=np.float32)
            return ent, np.zeros_like(ent)
        if hasattr(ce, "predict") and callable(ce.predict):
            raw = np.asarray(ce.predict(pairs), dtype=np.float64)
            if raw.ndim >= 2 or (raw.size > 0 and (float(raw.min()) < 0.0 or float(raw.max()) > 1.0)):
                ent, con = _nli_probs_from_logits(raw)
                return ent.astype(np.float32), con.astype(np.float32)
            ent = np.clip(raw, 0.0, 1.0).astype(np.float32)
            return ent, np.zeros_like(ent)
        ent = np.clip(np.asarray(ce(pairs), dtype=np.float32), 0.0, 1.0)
        return ent, np.zeros_like(ent)

    def _predict_entailment(self, pairs: Sequence[tuple[str, str]]) -> np.ndarray:
        ent, _ = self._predict_nli(pairs)
        return ent

    def get_index(self, tree: SoulTreeView) -> GraphSubtreeIndex:
        """Return (or load from disk / incrementally update / build) the ``GraphSubtreeIndex``."""
        self._ensure_models()
        thash = compute_tree_hash(tree)
        cached = self._index_cache.get(thash)
        if cached is not None:
            return cached

        enc_id = compute_encoder_id(self._bi_encoder)
        if self.cache_dir is not None:
            loaded = GraphSubtreeIndex.load(
                self.cache_dir,
                tree,
                encoder_id=enc_id,
                encode_fn=self._encode,
                allow_incremental=True,
            )
            if loaded is not None:
                if loaded.build_stats.get("mode") == "incremental":
                    loaded.save(self.cache_dir)
                self._index_cache[thash] = loaded
                return loaded

        # If we already have another in-memory index for this encoder, update incrementally.
        prev_mem = next(
            (idx for idx in self._index_cache.values() if idx.encoder_id == enc_id and idx.num_nodes > 0),
            None,
        )
        if prev_mem is not None:
            built = GraphSubtreeIndex.update_incremental(
                prev_mem,
                tree,
                self._encode,
                max_pillar_prototypes=self.max_pillar_prototypes,
                csls_k=self.csls_k,
                encoder_id=enc_id,
            )
        else:
            built = GraphSubtreeIndex.build(
                tree,
                self._encode,
                max_pillar_prototypes=self.max_pillar_prototypes,
                csls_k=self.csls_k,
                encoder_id=enc_id,
            )

        if self.cache_dir is not None:
            built.save(self.cache_dir)
        self._index_cache[thash] = built
        return built

    def _stage1_beam(
        self,
        q_vec: np.ndarray,
        index: GraphSubtreeIndex,
        *,
        hint_norm: str | None = None,
    ) -> tuple[list[tuple[PillarSubtree, float]], int]:
        """Stage 1: Score all coarse L1 pillars in ONE vectorized matmul and return beam."""
        num_pillars = index.num_pillars
        if num_pillars == 0:
            return [], 0

        all_sims = index.stage1_matrix @ q_vec
        n_cp = index.num_coarse_protos
        proto_sims = all_sims[:n_cp]
        summary_sims = np.maximum(0.0, all_sims[n_cp : n_cp + num_pillars])
        root_sims = np.maximum(0.0, all_sims[n_cp + num_pillars :])

        proto_max = np.maximum(0.0, np.maximum.reduceat(proto_sims, index.pillar_proto_starts))
        pillar_root_scores = (
            root_sims[index.pillar_root_indices]
            if len(root_sims)
            else np.zeros((num_pillars,), dtype=np.float32)
        )
        pillar_scores = 0.85 * proto_max + 0.10 * summary_sims + 0.05 * pillar_root_scores

        eligible: list[tuple[PillarSubtree, float]] = []
        for pillar in index.pillars:
            if hint_norm and pillar.root != hint_norm:
                continue
            eligible.append((pillar, float(pillar_scores[pillar.pillar_idx])))

        if not eligible:
            return [], 0

        eligible.sort(key=lambda item: (-item[1], item[0].pillar_node.id))
        top1_score = eligible[0][1]
        margin_floor = top1_score - self.beam_margin

        kept: list[tuple[PillarSubtree, float]] = []
        for rank, item in enumerate(eligible):
            if rank < self.beam_width:
                kept.append(item)
            elif len(kept) < self.max_beam_pillars and item[1] >= margin_floor:
                kept.append(item)
            else:
                break
        return kept, len(eligible)

    def _apply_csls(self, sim: float, node_idx: int, index: GraphSubtreeIndex) -> float:
        """Apply zero-overhead precomputed CSLS hubness penalty to above-average hub nodes."""
        if self.csls_weight <= 0.0 or index.num_nodes < 12:
            return sim
        excess = float(index.node_hubness[node_idx]) - index.global_mean_hubness
        if excess <= 0.0:
            return sim
        return max(0.0, sim - self.csls_weight * excess)

    def _score_single_node_fine(
        self,
        node_idx: int,
        q_vec: np.ndarray,
        index: GraphSubtreeIndex,
    ) -> tuple[TreeNode, float, str]:
        """Compute exact multi-facet + excludes + CSLS fine bi-encoder score for one node."""
        node = index.ordered_nodes[node_idx]
        d_sim = max(0.0, float(index.doc_vecs[node_idx] @ q_vec))
        ps, pe = index.node_pos_spans[node_idx]
        if pe > ps:
            slice_p = index.pos_facet_vecs[ps:pe] @ q_vec
            best_off = int(np.argmax(slice_p))
            max_f = max(0.0, float(slice_p[best_off]))
            nearest = index.pos_facet_texts[ps + best_off]
        else:
            max_f = 0.0
            nearest = node.name

        sim = min(1.0, 0.72 * max_f + 0.28 * d_sim)
        ns, ne = index.node_neg_spans[node_idx]
        if ne > ns:
            neg_max = max(0.0, float((index.neg_facet_vecs[ns:ne] @ q_vec).max()))
            if neg_max > max_f * 0.90:
                sim = max(0.0, sim - self.exclude_penalty * neg_max)
        sim = self._apply_csls(sim, node_idx, index)
        return node, sim, nearest

    def score_nodes(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> NodeScoringResult:
        """Run hybrid coarse-to-fine retrieval, CSLS, OOD gate, and conditional NLI rerank."""
        tree = tree or SoulTreeView.load_default()
        self._ensure_models()

        abstain_signal = detect_abstention_signal(title, description)
        if abstain_signal is not None:
            zeros = {node.id: 0.0 for node in tree.nodes}
            diag = {
                "coarse_pillars_kept": [],
                "nodes_total": tree.total_nodes,
                "nodes_scanned_fine": 0,
                "prune_ratio": 1.0 if tree.total_nodes else 0.0,
                "teleport_hits": [],
                "nli_triggered": False,
                "nli_pairs_evaluated": 0,
                "ood_rejected": False,
            }
            self.last_diagnostics = diag
            return NodeScoringResult(
                raw_scores=zeros,
                coherent_scores=zeros,
                abstain_score=0.95,
                abstain_reason=abstain_signal,
                candidates_evaluated=0,
                method="coarse_to_fine:onnx",
                diagnostics=diag,
            )

        query_text = format_input_text(title, description)
        if not query_text:
            zeros = {node.id: 0.0 for node in tree.nodes}
            diag = {
                "coarse_pillars_kept": [],
                "nodes_total": tree.total_nodes,
                "nodes_scanned_fine": 0,
                "prune_ratio": 1.0 if tree.total_nodes else 0.0,
                "teleport_hits": [],
                "nli_triggered": False,
                "nli_pairs_evaluated": 0,
                "ood_rejected": False,
            }
            self.last_diagnostics = diag
            return NodeScoringResult(
                raw_scores=zeros,
                coherent_scores=zeros,
                abstain_score=0.95,
                abstain_reason="empty_input",
                candidates_evaluated=0,
                method="coarse_to_fine:onnx",
                diagnostics=diag,
            )

        if self._cross_encoder is not None:
            premise = (description or "").strip() or query_text
            observer_hyp = "I am there to observe someone else's activity."
            obs_score = float(self._predict_entailment([(premise, observer_hyp)])[0])
            if obs_score >= self.observer_entailment_threshold:
                zeros = {node.id: 0.0 for node in tree.nodes}
                diag = {
                    "coarse_pillars_kept": [],
                    "nodes_total": tree.total_nodes,
                    "nodes_scanned_fine": 0,
                    "prune_ratio": 1.0 if tree.total_nodes else 0.0,
                    "teleport_hits": [],
                    "nli_triggered": True,
                    "nli_pairs_evaluated": 1,
                    "ood_rejected": False,
                }
                self.last_diagnostics = diag
                return NodeScoringResult(
                    raw_scores=zeros,
                    coherent_scores=zeros,
                    abstain_score=round(obs_score, 4),
                    abstain_reason="observer_entailment",
                    candidates_evaluated=1,
                    method="coarse_to_fine:onnx",
                    diagnostics=diag,
                )

        index = self.get_index(tree)
        if index.num_nodes == 0:
            diag = {
                "coarse_pillars_kept": [],
                "nodes_total": 0,
                "nodes_scanned_fine": 0,
                "prune_ratio": 0.0,
                "teleport_hits": [],
                "nli_triggered": False,
                "nli_pairs_evaluated": 0,
                "ood_rejected": False,
            }
            self.last_diagnostics = diag
            return NodeScoringResult(
                raw_scores={},
                coherent_scores={},
                abstain_score=1.0,
                abstain_reason="empty_tree",
                candidates_evaluated=0,
                method="coarse_to_fine:onnx",
                diagnostics=diag,
            )

        q_vec = self._encode([query_text])[0]
        hint_norm = hint.strip().lower() if hint else None

        # --- Stage 1: Coarse Multi-Subtree Beam Filter + BM25+ Sparse Retrieval ---
        t1 = time.perf_counter()
        kept_beam, eligible_pillar_count = self._stage1_beam(q_vec, index, hint_norm=hint_norm)
        sparse_hits: list[SparseHit] = (
            index.sparse_index.search(query_text, top_k=20, hint_norm=hint_norm)
            if self.enable_sparse
            else []
        )
        sparse_by_id: dict[str, SparseHit] = {h.node_id: h for h in sparse_hits}
        stage1_ms = (time.perf_counter() - t1) * 1000.0

        kept_pillar_indices = {pillar.pillar_idx for pillar, _ in kept_beam}
        kept_pillar_ids = [pillar.pillar_node.id for pillar, _ in kept_beam]
        kept_pillar_scores = {pillar.pillar_node.id: round(score, 4) for pillar, score in kept_beam}

        # --- Stage 2a: Subtree-Scoped Fine Multi-Facet Retrieval + CSLS ---
        t2 = time.perf_counter()
        fine_scored: list[tuple[int, TreeNode, float, str]] = []
        seen_node_indices: set[int] = set()
        nodes_in_beam = 0

        for pillar, _ in kept_beam:
            ns, ne = pillar.node_start, pillar.node_end
            nodes_in_beam += ne - ns
            sub_doc_sims = index.doc_vecs[ns:ne] @ q_vec
            p_base = pillar.pos_facet_start
            p_end = pillar.pos_facet_end
            sub_pos_sims = (
                index.pos_facet_vecs[p_base:p_end] @ q_vec
                if p_end > p_base
                else np.zeros((0,), dtype=np.float32)
            )
            g_base = pillar.neg_facet_start
            g_end = pillar.neg_facet_end
            sub_neg_sims = (
                index.neg_facet_vecs[g_base:g_end] @ q_vec
                if g_end > g_base
                else np.zeros((0,), dtype=np.float32)
            )

            for local_i, global_idx in enumerate(range(ns, ne)):
                node = index.ordered_nodes[global_idx]
                ps, pe = index.node_pos_spans[global_idx]
                if pe > ps:
                    slice_p = sub_pos_sims[ps - p_base : pe - p_base]
                    best_off = int(np.argmax(slice_p))
                    max_f = max(0.0, float(slice_p[best_off]))
                    nearest = index.pos_facet_texts[ps + best_off]
                else:
                    max_f = 0.0
                    nearest = node.name

                d_sim = max(0.0, float(sub_doc_sims[local_i]))
                sim = min(1.0, 0.72 * max_f + 0.28 * d_sim)

                gs, ge = index.node_neg_spans[global_idx]
                if ge > gs:
                    neg_max = max(0.0, float(sub_neg_sims[gs - g_base : ge - g_base].max()))
                    if neg_max > max_f * 0.90:
                        sim = max(0.0, sim - self.exclude_penalty * neg_max)

                sim = self._apply_csls(sim, global_idx, index)
                fine_scored.append((global_idx, node, sim, nearest))
                seen_node_indices.add(global_idx)

        # --- Stage 2b: Global Safety-Net Teleport (Dense + Content-Gated Sparse) ---
        teleport_hits: list[str] = []
        if self.teleport_k > 0 and nodes_in_beam < index.num_nodes:
            global_sims = index.node_centroid_vecs @ q_vec
            for pillar, _ in kept_beam:
                global_sims[pillar.node_start : pillar.node_end] = -2.0
            if hint_norm:
                for pillar in index.pillars:
                    if pillar.root != hint_norm:
                        global_sims[pillar.node_start : pillar.node_end] = -2.0

            above_idx = np.flatnonzero(global_sims >= self.teleport_threshold)
            chosen_teleports: list[int] = []
            if len(above_idx) > 0:
                if len(above_idx) > self.teleport_k:
                    top_local = np.argpartition(
                        global_sims[above_idx], -self.teleport_k
                    )[-self.teleport_k :]
                    chosen_arr = above_idx[top_local]
                else:
                    chosen_arr = above_idx
                chosen_teleports = sorted(
                    [int(i) for i in chosen_arr],
                    key=lambda idx: (-float(global_sims[idx]), index.ordered_nodes[idx].id),
                )

            # Sparse entity/acronym safety-net teleport (ONLY content-matching high-IDF hits)
            if self.enable_sparse and sparse_hits:
                sparse_budget = self.teleport_k
                for sh in sparse_hits:
                    if sparse_budget <= 0:
                        break
                    if not sh.has_content_hit or sh.score < self.sparse_teleport_threshold:
                        continue
                    if sh.node_idx in seen_node_indices or sh.node_idx in chosen_teleports:
                        continue
                    chosen_teleports.append(sh.node_idx)
                    sparse_budget -= 1

            for tidx in chosen_teleports:
                if tidx in seen_node_indices:
                    continue
                t_node, t_sim, t_nearest = self._score_single_node_fine(tidx, q_vec, index)
                fine_scored.append((tidx, t_node, t_sim, t_nearest))
                seen_node_indices.add(tidx)
                teleport_hits.append(t_node.id)

        # --- Stage 2b+: Content-Gated Hybrid Score Lift & RRF Shortlist Assembly ---
        hybrid_scored: list[tuple[int, TreeNode, float, float, str]] = []
        for gidx, node, bi_sim, nearest in fine_scored:
            sh = sparse_by_id.get(node.id)
            if (
                self.enable_sparse
                and self.sparse_weight > 0.0
                and sh is not None
                and sh.has_content_hit
                and bi_sim >= 0.15
            ):
                # Smooth bounded lift: boosts exact domain/entity hits without exceeding 1.0
                # or letting generic action-verb matches hijack unrelated domains.
                h_sim = min(1.0, bi_sim + self.sparse_weight * sh.score * (1.0 - bi_sim))
            else:
                h_sim = bi_sim
            hybrid_scored.append((gidx, node, h_sim, bi_sim, nearest))

        hybrid_scored.sort(key=lambda item: (-item[2], item[1].id))

        # Fuse dense and content-sparse rankings via Reciprocal Rank Fusion (RRF)
        # to guarantee exact-entity hits enter the top-K rerank shortlist.
        if self.enable_sparse and sparse_hits:
            dense_ids = [item[1].id for item in hybrid_scored[: max(self.top_k * 2, 16)]]
            sparse_content_ids = [
                h.node_id for h in sparse_hits if h.has_content_hit and h.node_id in {it[1].id for it in hybrid_scored}
            ]
            if sparse_content_ids:
                rrf_ranked = reciprocal_rank_fusion(
                    dense_ids,
                    sparse_content_ids,
                    k=self.rrf_k,
                    dense_weight=1.0,
                    sparse_weight=0.65,
                )
                by_id = {item[1].id: item for item in hybrid_scored}
                shortlist_ids = [nid for nid, _ in rrf_ranked[: self.top_k] if nid in by_id]
                # Keep top-2 highest hybrid_sim candidates guaranteed in shortlist
                for item in hybrid_scored[:2]:
                    if item[1].id not in shortlist_ids:
                        shortlist_ids.insert(0, item[1].id)
                shortlist = [by_id[nid] for nid in shortlist_ids[: self.top_k]]
                shortlist.sort(key=lambda item: (-item[2], item[1].id))
            else:
                shortlist = hybrid_scored[: self.top_k]
        else:
            shortlist = hybrid_scored[: self.top_k]
        stage2_fine_ms = (time.perf_counter() - t2) * 1000.0

        # --- Stage 3: Open-Set OOD Floor + Conditional Contradiction-Aware NLI Reranking ---
        t3 = time.perf_counter()
        raw_node_scores: dict[str, float] = {node.id: 0.0 for node in tree.nodes}
        for _, node, h_sim, _, _ in hybrid_scored:
            raw_node_scores[node.id] = round(h_sim * 0.45, 6)
        for _, node, h_sim, _, _ in shortlist:
            raw_node_scores[node.id] = round(h_sim, 6)

        ood_floor = self._effective_ood_bi_floor()
        nli_floor = self._effective_nli_bi_floor()
        top1_hybrid = shortlist[0][2] if shortlist else 0.0
        top1_bi = shortlist[0][3] if shortlist else 0.0
        top2_hybrid = shortlist[1][2] if len(shortlist) > 1 else 0.0
        top_margin = top1_hybrid - top2_hybrid

        ood_rejected = bool(ood_floor > 0.0 and top1_hybrid < ood_floor and top1_bi < ood_floor)
        nli_triggered = False
        nli_pairs_evaluated = 0
        candidates_evaluated = len(shortlist)

        if self._cross_encoder is not None and shortlist and not ood_rejected:
            # Determine whether NLI reranking should trigger.
            in_ambiguity_band = (
                (top1_hybrid >= nli_floor or top1_bi >= nli_floor)
                and (
                    not self.nli_conditional
                    or top1_hybrid < self.nli_bi_clear
                    or top_margin < self.nli_margin_clear
                )
            )
            if in_ambiguity_band:
                rerank_pool = [
                    item
                    for item in shortlist[: self.nli_top_k]
                    if item[2] >= nli_floor or item[3] >= nli_floor
                ]
                if rerank_pool:
                    nli_triggered = True
                    actor_premise = f"My task is to {query_text}"
                    pairs: list[tuple[str, str]] = []
                    spans: list[tuple[TreeNode, float, int, int]] = []
                    for _, node, h_sim, _, nearest_facet in rerank_pool:
                        hyps = build_concise_node_hypotheses(node, nearest_facet=nearest_facet)
                        st = len(pairs)
                        for use_actor, hyp in hyps:
                            pairs.append((actor_premise if use_actor else query_text, hyp))
                        spans.append((node, h_sim, st, len(pairs)))

                    nli_pairs_evaluated = len(pairs)
                    ent_probs, con_probs = self._predict_nli(pairs)
                    for node, h_sim, st, en in spans:
                        if en <= st:
                            continue
                        seg_ent = ent_probs[st:en]
                        seg_con = con_probs[st:en]
                        signed = seg_ent - 0.5 * seg_con
                        best_i = int(np.argmax(signed))
                        best_ent = float(seg_ent[best_i])
                        best_con = float(seg_con[best_i])
                        net_pos = max(0.0, best_ent - 0.5 * best_con)
                        net_con = max(0.0, best_con - best_ent)

                        if best_ent >= 0.35 and net_pos > 0.15:
                            adjusted = h_sim + self.cross_weight * 0.38 * net_pos * (1.0 - h_sim)
                        elif net_con >= 0.35:
                            adjusted = h_sim - self.cross_weight * 0.45 * net_con
                        else:
                            # Neutral NLI preserves dense/hybrid score instead of crushing it.
                            adjusted = h_sim
                        raw_node_scores[node.id] = round(max(0.0, min(1.0, adjusted)), 6)

        rerank_ms = (time.perf_counter() - t3) * 1000.0
        coherent = enforce_hierarchy_coherence(raw_node_scores, tree)

        nodes_total = index.num_nodes
        nodes_scanned_fine = len(seen_node_indices)
        prune_ratio = round(
            max(0.0, min(1.0, 1.0 - (nodes_scanned_fine / max(nodes_total, 1)))),
            4,
        )
        diagnostics: dict[str, Any] = {
            "coarse_pillars_kept": kept_pillar_ids,
            "coarse_pillar_scores": kept_pillar_scores,
            "coarse_pillars_total": eligible_pillar_count,
            "nodes_total": nodes_total,
            "nodes_in_beam": nodes_in_beam,
            "nodes_scanned_fine": nodes_scanned_fine,
            "prune_ratio": prune_ratio,
            "teleport_hits": teleport_hits,
            "shortlist": [item[1].id for item in shortlist],
            "sparse_hits": [h.node_id for h in sparse_hits[:5] if h.has_content_hit],
            "sparse_content_scores": {
                h.node_id: round(float(h.score), 4) for h in sparse_hits if h.has_content_hit
            },
            "csls_applied": bool(self.csls_weight > 0.0 and index.num_nodes >= 12),
            "nli_triggered": nli_triggered,
            "nli_pairs_evaluated": nli_pairs_evaluated,
            "ood_rejected": ood_rejected,
            "index_mode": index.build_stats.get("mode", "memory"),
            "stage1_ms": round(stage1_ms, 3),
            "stage2_fine_ms": round(stage2_fine_ms, 3),
            "rerank_ms": round(rerank_ms, 3),
        }
        self.last_diagnostics = diagnostics

        return NodeScoringResult(
            raw_scores=raw_node_scores,
            coherent_scores=coherent,
            abstain_score=0.0,
            abstain_reason="ood_below_bi_floor" if ood_rejected else None,
            candidates_evaluated=candidates_evaluated,
            method="coarse_to_fine:onnx",
            diagnostics=diagnostics,
        )

    # --- Selection refinement: dense/sparse agreement --------------------------------------

    @staticmethod
    def _sparse_support(node_id: str, sparse_scores: Mapping[str, float], tree: SoulTreeView) -> float:
        """Best content BM25+ score on ``node_id``'s branch (itself, an ancestor or a descendant)."""
        node = tree.get_node(node_id)
        if node is None:
            return 0.0
        best = 0.0
        for hit_id, score in sparse_scores.items():
            if score <= best:
                continue
            hit = tree.get_node(hit_id)
            if hit is None:
                continue
            if hit_id == node_id or _is_ancestor(hit_id, node, tree) or _is_ancestor(node_id, hit, tree):
                best = float(score)
        return best

    def _refine_with_sparse_agreement(
        self,
        result: ClassificationResult,
        scoring: NodeScoringResult,
        tree: SoulTreeView,
    ) -> ClassificationResult:
        """Use the sparse retriever as a second opinion where the dense ranking is weakest.

        1. Low band: the dense top-1 fell below ``primary_threshold`` but not below
           ``low_band_floor``. Answer it only when a content BM25+ hit of at least
           ``sparse_teleport_threshold`` sits on its branch (two independent retrievers agree);
           otherwise keep the abstention. Errands and vague tasks rarely have such a hit.
        2. Near tie: a candidate on another branch scores within ``tie_margin`` of the dense
           top-1. Prefer it only when its sparse support reaches ``sparse_teleport_threshold``
           and beats the top-1's by more than ``tie_sparse_lead``.
        """
        diag = scoring.diagnostics or {}
        sparse_scores: Mapping[str, float] = diag.get("sparse_content_scores") or {}
        if not self.enable_sparse or not sparse_scores:
            return result
        trusted = self.sparse_teleport_threshold

        if not result.path:
            return self._low_band_answer(result, scoring, tree, sparse_scores, trusted)
        return self._sparse_tiebreak(result, scoring, tree, sparse_scores, trusted)

    def _low_band_answer(
        self,
        result: ClassificationResult,
        scoring: NodeScoringResult,
        tree: SoulTreeView,
        sparse_scores: Mapping[str, float],
        trusted: float,
    ) -> ClassificationResult:
        floor = self.low_band_floor
        if (
            floor is None
            or floor >= self.primary_threshold
            or scoring.abstain_score >= self.abstain_threshold
            or result.abstain_reason not in _LOW_CONFIDENCE_REASONS
        ):
            return result
        low = result_from_node_scores(
            scoring,
            tree,
            primary_threshold=floor,
            secondary_threshold=floor,
            max_tags=1,
            abstain_threshold=self.abstain_threshold,
            allow_same_root_multi=self.allow_same_root_multi,
        )
        if not low.path or low.node_id is None:
            return result
        support = self._sparse_support(low.node_id, sparse_scores, tree)
        if support < trusted:
            return result
        step = DrillStep(
            level=len(low.trace),
            scope="sparse_agreement",
            candidates_count=len(sparse_scores),
            chosen=low.node_id,
            score=round(float(low.confidence), 4),
            scores={low.node_id: round(support, 4)},
            reason=f"low_band_answer:dense={low.confidence:.4f},sparse={support:.4f}",
        )
        return replace(low, method=LOW_BAND_METHOD, trace=[*low.trace, step])

    def _sparse_tiebreak(
        self,
        result: ClassificationResult,
        scoring: NodeScoringResult,
        tree: SoulTreeView,
        sparse_scores: Mapping[str, float],
        trusted: float,
    ) -> ClassificationResult:
        primary = tree.get_node(result.node_id) if result.node_id else None
        if primary is None or self.tie_margin <= 0.0:
            return result
        top = float(result.confidence)
        frontier = select_multilabel_nodes(
            scoring.coherent_scores,
            tree,
            primary_threshold=0.0,
            secondary_threshold=0.0,
            max_tags=4,
            allow_same_root_multi=True,
        )
        rivals = [
            (node, float(score))
            for node, score in frontier
            if node.id != primary.id
            and not _is_ancestor(node.id, primary, tree)
            and not _is_ancestor(primary.id, node, tree)
            and float(score) >= self.primary_threshold
            and top - float(score) <= self.tie_margin
        ]
        if not rivals:
            return result
        rival, rival_score = max(rivals, key=lambda item: (item[1], item[0].id))
        rival_support = self._sparse_support(rival.id, sparse_scores, tree)
        primary_support = self._sparse_support(primary.id, sparse_scores, tree)
        if rival_support < trusted or rival_support <= primary_support + self.tie_sparse_lead:
            return result

        demoted = replace(result, trace=[], secondary=())
        keep_demoted = (
            self.max_tags > 1
            and top >= self.secondary_threshold
            and (self.allow_same_root_multi or primary.category != rival.category)
        )
        others = [s for s in result.secondary if s.node_id != rival.id]
        secondary = tuple(([demoted] if keep_demoted else []) + others)[: max(0, self.max_tags - 1)]
        step = DrillStep(
            level=len(result.trace),
            scope="sparse_agreement",
            candidates_count=len(rivals) + 1,
            chosen=rival.id,
            score=round(rival_score, 4),
            scores={primary.id: round(primary_support, 4), rival.id: round(rival_support, 4)},
            reason=f"sparse_tiebreak:{primary.id}->{rival.id}",
        )
        return replace(
            result,
            category=rival.category,
            path=list(rival.path),
            node_id=rival.id,
            confidence=round(rival_score, 4),
            trace=[*result.trace, step],
            secondary=secondary,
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
        base_result = result_from_node_scores(
            scoring,
            tree,
            primary_threshold=self.primary_threshold,
            secondary_threshold=self.secondary_threshold,
            secondary_min_ratio=self.secondary_min_ratio,
            max_tags=self.max_tags,
            abstain_threshold=self.abstain_threshold,
            allow_same_root_multi=self.allow_same_root_multi,
        )
        base_result = self._refine_with_sparse_agreement(base_result, scoring, tree)
        diag = scoring.diagnostics or {}
        kept = diag.get("coarse_pillars_kept") or []
        pillar_scores = diag.get("coarse_pillar_scores") or {}
        if kept:
            coarse_step = DrillStep(
                level=0,
                scope="coarse_beam",
                candidates_count=int(diag.get("coarse_pillars_total", len(kept))),
                chosen=kept[0],
                score=float(pillar_scores.get(kept[0], 0.0)),
                scores={k: float(v) for k, v in pillar_scores.items()},
                reason=(
                    f"pillars={len(kept)}/{diag.get('coarse_pillars_total', len(kept))},"
                    f"scanned={diag.get('nodes_scanned_fine', 0)}/{diag.get('nodes_total', 0)},"
                    f"prune={float(diag.get('prune_ratio', 0.0)):.3f},"
                    f"teleport={len(diag.get('teleport_hits') or ())},"
                    f"nli={int(diag.get('nli_pairs_evaluated', 0))}"
                ),
            )
            fine_steps = [
                DrillStep(
                    level=idx + 1,
                    scope="coarse_to_fine_rerank" if step.scope == "flat_multilabel" else step.scope,
                    candidates_count=step.candidates_count,
                    chosen=step.chosen,
                    score=step.score,
                    scores=step.scores,
                    reason=step.reason,
                )
                for idx, step in enumerate(base_result.trace)
            ]
            return ClassificationResult(
                category=base_result.category,
                path=list(base_result.path),
                node_id=base_result.node_id,
                confidence=base_result.confidence,
                method=base_result.method,
                trace=[coarse_step, *fine_steps],
                abstain_reason=base_result.abstain_reason,
                candidates_evaluated=base_result.candidates_evaluated,
                tree_name=base_result.tree_name,
                secondary=base_result.secondary,
            )
        return base_result


register_classifier(
    "coarse_to_fine",
    lambda **kw: CoarseToFineGraphClassifier(**kw),
    description="Graph-theoretic coarse-to-fine multi-subtree beam classifier with persisted index, BM25+ RRF, CSLS hubness norm, conditional NLI, and C-HMCNN coherence.",
)
register_classifier(
    "coarse-to-fine",
    lambda **kw: CoarseToFineGraphClassifier(**kw),
    description="Alias for coarse_to_fine (graph-theoretic coarse-to-fine classifier).",
)
register_classifier(
    "graph_filter",
    lambda **kw: CoarseToFineGraphClassifier(**kw),
    description="Alias for coarse_to_fine (graph-theoretic coarse-to-fine classifier).",
)
register_classifier(
    "graph-filter",
    lambda **kw: CoarseToFineGraphClassifier(**kw),
    description="Alias for coarse_to_fine (graph-theoretic coarse-to-fine classifier).",
)

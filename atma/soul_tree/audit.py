"""Continuous refinement linter and unbounded-scale local hygiene diagnostics for Atma's Soul Tree.

Checks local structural hygiene (no arbitrary global node count cap), example quality,
contrastive rubric coverage, sibling and cross-branch lexical collisions (TF-IDF cosine +
normalized token Jaccard), optional dense semantic embedding collisions & cross-branch
duplicate detection (positive node docs only, keeping `excludes` separate), and root balance.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Optional, Union

from .schema import GRADED_EVIDENCE_MODES, SoulNode, SoulTree, validate_tree

DEFAULT_MAX_DEPTH = 3
MIN_DEPTH_BUDGET = 1
MAX_DEPTH_BUDGET = 5
DEFAULT_MIN_EXAMPLES = 5
DEFAULT_ANN_MIN_NODES = 256
VALID_SEMANTIC_MODES = ("auto", "ann", "exact")
DEFAULT_DUP_JACCARD_THRESHOLD = 0.75
DEFAULT_CROSS_DUP_JACCARD_THRESHOLD = 0.80
DEFAULT_SIBLING_OVERLAP_THRESHOLD = 0.45
DEFAULT_CROSS_BRANCH_OVERLAP_THRESHOLD = 0.45
DEFAULT_SEMANTIC_SIBLING_THRESHOLD = 0.78
DEFAULT_SEMANTIC_CROSS_BRANCH_THRESHOLD = 0.75
DEFAULT_MIN_ROOT_SHARE_PCT = 8.0
DEFAULT_MAX_ROOT_SHARE_PCT = 60.0

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "all",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "before",
        "by",
        "do",
        "doing",
        "for",
        "from",
        "get",
        "go",
        "going",
        "have",
        "how",
        "i",
        "in",
        "intend",
        "into",
        "is",
        "it",
        "learn",
        "make",
        "me",
        "my",
        "new",
        "of",
        "on",
        "or",
        "practice",
        "review",
        "session",
        "study",
        "take",
        "that",
        "the",
        "this",
        "to",
        "today",
        "up",
        "want",
        "week",
        "with",
        "work",
        "your",
    }
)


@dataclass(frozen=True)
class AuditFinding:
    severity: str  # "error" | "warning" | "info" (info is report-only and never fails --strict)
    code: str
    message: str
    node_id: Optional[str] = None
    peer_id: Optional[str] = None
    metric: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if self.node_id is not None:
            payload["node_id"] = self.node_id
        if self.peer_id is not None:
            payload["peer_id"] = self.peer_id
        if self.metric is not None:
            payload["metric"] = round(float(self.metric), 4)
        return payload


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.casefold().split())


def _light_stem(token: str) -> str:
    """Light suffix normalization so inflections like go/going or squat/squats align."""
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith("es") and not token.endswith(("ses", "xes", "zes")):
        return token[:-1]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _example_tokens(text: str) -> set[str]:
    raw = [_light_stem(tok) for tok in _TOKEN_RE.findall(text.casefold())]
    content = {tok for tok in raw if tok not in _STOPWORDS}
    return content or set(raw)


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _node_depth(node: SoulNode) -> int:
    """Depth below root category: top-level node `root/slug` has depth 1."""
    parts = [p for p in node.id.split("/") if p]
    return max(0, len(parts) - 1)


def _is_ancestor(a_id: str, b_id: str) -> bool:
    return b_id.startswith(a_id + "/") or a_id.startswith(b_id + "/")


def node_positive_doc(node: SoulNode) -> str:
    """Build positive-only text for dense semantic embedding (strictly omits contrastive `excludes`)."""
    parts: list[str] = [node.name.strip()]
    if node.description.strip():
        parts.append(node.description.strip())
    if node.outcome.strip():
        parts.append(node.outcome.strip())
    if node.includes:
        parts.append("Includes: " + "; ".join(item.strip() for item in node.includes if item.strip()))
    if node.examples:
        parts.append("Examples: " + "; ".join(ex.strip() for ex in node.examples if ex.strip()))
    return "\n".join(parts)


def _node_semantic_tokens(node: SoulNode) -> list[str]:
    """Positive semantic tokens for overlap checks (excludes contrastive `excludes`)."""
    parts = [node.name, node.description, node.outcome, *node.includes, *node.examples]
    tokens: list[str] = []
    for text in parts:
        for tok in _TOKEN_RE.findall(text.casefold()):
            stemmed = _light_stem(tok)
            if len(stemmed) >= 2 and stemmed not in _STOPWORDS:
                tokens.append(stemmed)
    return tokens


def _has_onnx_encoder_files(directory: Path) -> bool:
    return (directory / "encoder.onnx").is_file() and (directory / "tokenizer.json").is_file()


def _resolve_nlp_dir(nlp_dir: Optional[Union[str, Path]] = None) -> Optional[Path]:
    if nlp_dir is not None:
        cand = Path(nlp_dir).expanduser()
        return cand if _has_onnx_encoder_files(cand) else None

    for env_key in ("ATMA_NLP_DIR", "ATMA_TEST_NLP_DIR"):
        raw = (os.environ.get(env_key) or "").strip()
        if raw:
            cand = Path(raw).expanduser()
            if _has_onnx_encoder_files(cand):
                return cand

    if os.environ.get("ATMA_DISABLE_DEFAULT_NLP_CACHE", "").strip() != "1":
        default_cache = Path.home() / ".cache" / "atma-bakeoff-nlp"
        if _has_onnx_encoder_files(default_cache):
            return default_cache
    return None


def _load_onnx_text_encoder(nlp_dir: Path) -> Any:
    """Lazily load existing ONNXTextEncoder without imposing a hard runtime dependency."""
    api_dir = str(Path(__file__).resolve().parents[1] / "api")
    if api_dir not in sys.path:
        sys.path.insert(0, api_dir)
    from utils.classifiers.flat_discriminative import ONNXTextEncoder  # type: ignore[import-not-found]

    return ONNXTextEncoder(nlp_dir)


def _l2_normalize_rows(matrix: Any) -> list[list[float]]:
    rows: list[list[float]] = []
    for raw_row in matrix:
        vec = [float(x) for x in raw_row]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        rows.append([v / norm for v in vec])
    return rows


def _dense_cosine(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


class SemanticANNIndex:
    """Deterministic multi-table random-hyperplane LSH index for sub-quadratic semantic audit.

    Indexes L2-normalized dense node embeddings using seeded random projections and retrieves
    candidate duplicate pairs with 1-bit Hamming multi-probe before exact cosine verification.
    Requires only NumPy (zero extra native wheels).
    """

    def __init__(
        self,
        vectors: Any,
        *,
        num_tables: int = 16,
        bits_per_table: Optional[int] = None,
        multi_probe: bool = True,
        seed: int = 42,
    ) -> None:
        import numpy as np

        mat = np.asarray(vectors, dtype=np.float32)
        if mat.ndim != 2:
            raise ValueError(f"Expected 2D embedding matrix, got shape {mat.shape}.")
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms == 0.0, 1.0, norms)
        self.matrix = mat / norms
        self.n_items, self.dim = self.matrix.shape
        self.num_tables = int(num_tables)
        if bits_per_table is None:
            auto_bits = int(round(math.log2(max(self.n_items, 2))))
            self.bits_per_table = max(8, min(14, auto_bits))
        else:
            self.bits_per_table = max(4, min(20, int(bits_per_table)))
        self.multi_probe = bool(multi_probe)
        self.seed = int(seed)
        self._tables: list[dict[int, list[int]]] = []
        self._codes: Optional[Any] = None
        self._build()

    def _build(self) -> None:
        import numpy as np

        if self.n_items == 0 or self.dim == 0:
            return
        rng = np.random.default_rng(self.seed)
        planes = rng.standard_normal(
            (self.num_tables, self.bits_per_table, self.dim),
            dtype=np.float32,
        )
        # (T, B, D) @ (D, N) -> (T, B, N)
        projections = np.einsum("tbd,nd->tbn", planes, self.matrix)
        bits = (projections >= 0.0).astype(np.int64)
        weights = (1 << np.arange(self.bits_per_table, dtype=np.int64))[None, :, None]
        codes = np.sum(bits * weights, axis=1)  # (T, N)
        self._codes = codes
        tables: list[dict[int, list[int]]] = []
        for t in range(self.num_tables):
            buckets: dict[int, list[int]] = {}
            row = codes[t].tolist()
            for idx, bucket_id in enumerate(row):
                buckets.setdefault(bucket_id, []).append(idx)
            tables.append(buckets)
        self._tables = tables

    def candidate_pairs(self) -> set[tuple[int, int]]:
        """Return unique ``(i, j)`` candidate pairs with ``i < j`` from LSH collisions."""
        pairs: set[tuple[int, int]] = set()
        if self._codes is None or self.n_items < 2:
            return pairs
        masks = [1 << b for b in range(self.bits_per_table)] if self.multi_probe else []
        for t in range(self.num_tables):
            buckets = self._tables[t]
            # Exact-bucket collisions
            for members in buckets.values():
                m_len = len(members)
                if m_len < 2:
                    continue
                for a_pos in range(m_len):
                    i = members[a_pos]
                    for b_pos in range(a_pos + 1, m_len):
                        j = members[b_pos]
                        pairs.add((i, j) if i < j else (j, i))
            # 1-bit Hamming neighbor collisions (only visit each unordered bucket pair once)
            if masks:
                for bucket_id, members_a in buckets.items():
                    for mask in masks:
                        neighbor_id = bucket_id ^ mask
                        if neighbor_id <= bucket_id:
                            continue
                        members_b = buckets.get(neighbor_id)
                        if not members_b:
                            continue
                        for i in members_a:
                            for j in members_b:
                                pairs.add((i, j) if i < j else (j, i))
        return pairs

    def score_pairs(self, pairs: list[tuple[int, int]]) -> list[float]:
        """Compute exact cosine similarity for each ``(i, j)`` pair in a single vectorized pass."""
        import numpy as np

        if not pairs:
            return []
        idx_a = np.fromiter((p[0] for p in pairs), dtype=np.int64, count=len(pairs))
        idx_b = np.fromiter((p[1] for p in pairs), dtype=np.int64, count=len(pairs))
        sims = np.sum(self.matrix[idx_a] * self.matrix[idx_b], axis=1)
        return sims.astype(float).tolist()


def _run_semantic_audit(
    ordered: list[SoulNode],
    *,
    embed_threshold: float,
    cross_branch_embed_threshold: float,
    nlp_dir: Optional[Union[str, Path]],
    encoder: Any,
    top_overlaps: int,
    semantic_mode: str = "auto",
    ann_min_nodes: int = DEFAULT_ANN_MIN_NODES,
) -> tuple[list[AuditFinding], dict[str, Any]]:
    """Run dense embedding sibling collision and cross-branch duplicate audit with offline fallback."""
    if semantic_mode not in VALID_SEMANTIC_MODES:
        raise ValueError(
            f"Invalid semantic_mode {semantic_mode!r}; expected one of {', '.join(VALID_SEMANTIC_MODES)}."
        )
    resolved_dir: Optional[Path] = None
    active_encoder = encoder
    if active_encoder is None:
        resolved_dir = _resolve_nlp_dir(nlp_dir)
        if resolved_dir is None:
            reason = (
                f"ONNX encoder files (encoder.onnx + tokenizer.json) not found in {nlp_dir}."
                if nlp_dir is not None
                else "No ONNX NLP directory configured (set --nlp-dir, ATMA_NLP_DIR, or ATMA_TEST_NLP_DIR)."
            )
            return [], {
                "enabled": True,
                "available": False,
                "fallback": "lexical_only",
                "reason": reason,
                "embed_threshold": embed_threshold,
                "cross_branch_embed_threshold": cross_branch_embed_threshold,
                "index_mode": semantic_mode,
                "top_sibling_collisions": [],
                "top_cross_branch_duplicates": [],
            }
        try:
            active_encoder = _load_onnx_text_encoder(resolved_dir)
        except Exception as exc:
            return [], {
                "enabled": True,
                "available": False,
                "fallback": "lexical_only",
                "nlp_dir": str(resolved_dir),
                "reason": f"Failed to initialize ONNXTextEncoder ({type(exc).__name__}: {exc}).",
                "embed_threshold": embed_threshold,
                "cross_branch_embed_threshold": cross_branch_embed_threshold,
                "index_mode": semantic_mode,
                "top_sibling_collisions": [],
                "top_cross_branch_duplicates": [],
            }

    if not ordered:
        return [], {
            "enabled": True,
            "available": True,
            "nlp_dir": str(resolved_dir) if resolved_dir is not None else None,
            "embed_threshold": embed_threshold,
            "cross_branch_embed_threshold": cross_branch_embed_threshold,
            "index_mode": "exact",
            "nodes_embedded": 0,
            "candidate_pairs_evaluated": 0,
            "total_possible_pairs": 0,
            "pair_reduction_ratio": 0.0,
            "sibling_collision_count": 0,
            "cross_branch_duplicate_count": 0,
            "top_sibling_collisions": [],
            "top_cross_branch_duplicates": [],
        }

    positive_docs = [node_positive_doc(node) for node in ordered]
    # One at a time: a batch pads its texts to one length, which moves the scores a little, so a node
    # added anywhere could push an unrelated pair over the threshold.
    raw_embeddings = [active_encoder.encode([doc])[0] for doc in positive_docs]
    vectors = _l2_normalize_rows(raw_embeddings)
    n_nodes = len(ordered)
    total_possible_pairs = n_nodes * (n_nodes - 1) // 2

    has_numpy = False
    try:
        import numpy as np

        matrix = np.asarray(vectors, dtype=np.float32)
        has_numpy = matrix.ndim == 2
    except (ImportError, ValueError):
        matrix = None

    use_ann = has_numpy and (
        semantic_mode == "ann" or (semantic_mode == "auto" and n_nodes >= ann_min_nodes)
    )

    semantic_warnings: list[AuditFinding] = []
    sibling_pairs: list[dict[str, Any]] = []
    cross_branch_pairs: list[dict[str, Any]] = []
    sibling_hits = 0
    cross_hits = 0
    evaluated_pairs = 0
    index_mode = "ann" if use_ann else "exact"

    if use_ann:
        ann = SemanticANNIndex(matrix)
        candidate_set = ann.candidate_pairs()
        # Always include exact sibling pairs (siblings share parent, so count is O(N * branching)).
        by_parent: dict[tuple[str, Optional[str]], list[int]] = {}
        for idx, node in enumerate(ordered):
            by_parent.setdefault((node.category, node.parent), []).append(idx)
        for members in by_parent.values():
            if len(members) < 2:
                continue
            for a_pos in range(len(members)):
                i = members[a_pos]
                for b_pos in range(a_pos + 1, len(members)):
                    j = members[b_pos]
                    candidate_set.add((i, j) if i < j else (j, i))
        filtered_pairs = [
            (i, j) for i, j in sorted(candidate_set) if not _is_ancestor(ordered[i].id, ordered[j].id)
        ]
        sims = ann.score_pairs(filtered_pairs)
        evaluated_pairs = len(filtered_pairs)
        pair_iter = zip(filtered_pairs, sims)
    else:
        similarity = (matrix.astype(float) @ matrix.astype(float).T).tolist() if has_numpy and matrix is not None else None
        exact_pairs: list[tuple[int, int]] = []
        exact_sims: list[float] = []
        for i in range(n_nodes):
            a = ordered[i]
            vec_a = vectors[i]
            for j in range(i + 1, n_nodes):
                b = ordered[j]
                if _is_ancestor(a.id, b.id):
                    continue
                sim = similarity[i][j] if similarity is not None else _dense_cosine(vec_a, vectors[j])
                exact_pairs.append((i, j))
                exact_sims.append(sim)
        evaluated_pairs = len(exact_pairs)
        pair_iter = zip(exact_pairs, exact_sims)

    import heapq

    sib_heap: list[tuple[float, str, str]] = []
    cross_heap: list[tuple[float, str, str]] = []
    heap_cap = max(top_overlaps, 0)

    def _record_top(heap: list[tuple[float, str, str]], sim_val: float, id_a: str, id_b: str) -> None:
        if heap_cap == 0:
            return
        item = (sim_val, id_a, id_b)
        if len(heap) < heap_cap:
            heapq.heappush(heap, item)
        elif sim_val > heap[0][0]:
            heapq.heapreplace(heap, item)

    for (i, j), sim in pair_iter:
        a = ordered[i]
        b = ordered[j]
        if a.category == b.category and a.parent == b.parent:
            _record_top(sib_heap, sim, a.id, b.id)
            if sim >= embed_threshold:
                sibling_hits += 1
                semantic_warnings.append(
                    AuditFinding(
                        "warning",
                        "sibling_semantic_collision",
                        f"Dense semantic sibling collision between {a.id!r} and {b.id!r} "
                        f"(embedding_cosine={sim:.3f} >= {embed_threshold:.2f}); "
                        f"sharpen contrastive includes/excludes or merge.",
                        node_id=a.id,
                        peer_id=b.id,
                        metric=sim,
                    )
                )
        else:
            _record_top(cross_heap, sim, a.id, b.id)
            if sim >= cross_branch_embed_threshold:
                cross_hits += 1
                semantic_warnings.append(
                    AuditFinding(
                        "warning",
                        "cross_branch_semantic_duplicate",
                        f"Cross-branch semantic duplicate candidate between {a.id!r} and {b.id!r} "
                        f"(embedding_cosine={sim:.3f} >= {cross_branch_embed_threshold:.2f}); "
                        f"sharpen boundaries, merge, or cross-link via tag_dependencies.",
                        node_id=a.id,
                        peer_id=b.id,
                        metric=sim,
                    )
                )

    sibling_pairs = [
        {"node_a": id_a, "node_b": id_b, "embedding_cosine": round(s_val, 4)}
        for s_val, id_a, id_b in sorted(sib_heap, key=lambda x: (-x[0], x[1], x[2]))
    ]
    cross_branch_pairs = [
        {"node_a": id_a, "node_b": id_b, "embedding_cosine": round(s_val, 4)}
        for s_val, id_a, id_b in sorted(cross_heap, key=lambda x: (-x[0], x[1], x[2]))
    ]
    reduction = (
        round(1.0 - (evaluated_pairs / total_possible_pairs), 4)
        if total_possible_pairs > 0
        else 0.0
    )

    return semantic_warnings, {
        "enabled": True,
        "available": True,
        "nlp_dir": str(resolved_dir) if resolved_dir is not None else None,
        "embed_threshold": embed_threshold,
        "cross_branch_embed_threshold": cross_branch_embed_threshold,
        "index_mode": index_mode,
        "nodes_embedded": n_nodes,
        "candidate_pairs_evaluated": evaluated_pairs,
        "total_possible_pairs": total_possible_pairs,
        "pair_reduction_ratio": reduction,
        "sibling_collision_count": sibling_hits,
        "cross_branch_duplicate_count": cross_hits,
        "top_sibling_collisions": sibling_pairs[:top_overlaps],
        "top_cross_branch_duplicates": cross_branch_pairs[:top_overlaps],
    }


def _build_tfidf_vectors(docs: dict[str, list[str]]) -> dict[str, dict[str, float]]:
    n_docs = len(docs)
    if n_docs == 0:
        return {}
    df: Counter[str] = Counter()
    for tokens in docs.values():
        for tok in set(tokens):
            df[tok] += 1

    vectors: dict[str, dict[str, float]] = {}
    for doc_id, tokens in docs.items():
        if not tokens:
            vectors[doc_id] = {}
            continue
        tf = Counter(tokens)
        vec: dict[str, float] = {}
        norm_sq = 0.0
        for tok, count in tf.items():
            idf = math.log((1.0 + n_docs) / (1.0 + df[tok])) + 1.0
            weight = (1.0 + math.log(count)) * idf
            vec[tok] = weight
            norm_sq += weight * weight
        norm = math.sqrt(norm_sq) or 1.0
        vectors[doc_id] = {tok: w / norm for tok, w in vec.items()}
    return vectors


def _cosine(vec_a: dict[str, float], vec_b: dict[str, float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    if len(vec_a) > len(vec_b):
        vec_a, vec_b = vec_b, vec_a
    return sum(w * vec_b.get(tok, 0.0) for tok, w in vec_a.items())


def _has_root_description(root_descriptions: Mapping[str, Any], root: str) -> bool:
    val = root_descriptions.get(root)
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, Mapping):
        desc = val.get("description")
        return isinstance(desc, str) and bool(desc.strip())
    return False


def _effective_depth_budgets(
    tree: SoulTree,
    *,
    max_depth: int,
    root_max_depths: Optional[Mapping[str, int]] = None,
) -> dict[str, int]:
    """Resolve effective per-root depth budgets: CLI override > tree.depth_budgets > max_depth."""
    if not isinstance(max_depth, int) or isinstance(max_depth, bool) or not MIN_DEPTH_BUDGET <= max_depth <= MAX_DEPTH_BUDGET:
        raise ValueError(
            f"max_depth must be an integer in {MIN_DEPTH_BUDGET}..{MAX_DEPTH_BUDGET}, got {max_depth!r}."
        )
    budgets: dict[str, int] = {root: max_depth for root in tree.roots}
    for root, val in (tree.depth_budgets or {}).items():
        if root in budgets and isinstance(val, int) and not isinstance(val, bool) and MIN_DEPTH_BUDGET <= val <= MAX_DEPTH_BUDGET:
            budgets[root] = val
    if root_max_depths:
        for root, val in root_max_depths.items():
            if root not in budgets:
                raise ValueError(
                    f"root_max_depths entry {root!r} is not in tree roots {tree.roots!r}."
                )
            if not isinstance(val, int) or isinstance(val, bool) or not MIN_DEPTH_BUDGET <= val <= MAX_DEPTH_BUDGET:
                raise ValueError(
                    f"root_max_depths[{root!r}] must be an integer in {MIN_DEPTH_BUDGET}..{MAX_DEPTH_BUDGET}, got {val!r}."
                )
            budgets[root] = val
    return budgets


def audit_tree(
    tree: SoulTree,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    root_max_depths: Optional[Mapping[str, int]] = None,
    min_examples: int = DEFAULT_MIN_EXAMPLES,
    dup_jaccard_threshold: float = DEFAULT_DUP_JACCARD_THRESHOLD,
    cross_dup_jaccard_threshold: float = DEFAULT_CROSS_DUP_JACCARD_THRESHOLD,
    sibling_overlap_threshold: float = DEFAULT_SIBLING_OVERLAP_THRESHOLD,
    cross_branch_overlap_threshold: float = DEFAULT_CROSS_BRANCH_OVERLAP_THRESHOLD,
    semantic: bool = False,
    semantic_mode: str = "auto",
    embed_threshold: float = DEFAULT_SEMANTIC_SIBLING_THRESHOLD,
    cross_branch_embed_threshold: float = DEFAULT_SEMANTIC_CROSS_BRANCH_THRESHOLD,
    nlp_dir: Optional[Union[str, Path]] = None,
    encoder: Any = None,
    min_root_share_pct: float = DEFAULT_MIN_ROOT_SHARE_PCT,
    max_root_share_pct: float = DEFAULT_MAX_ROOT_SHARE_PCT,
    top_overlaps: int = 10,
) -> dict[str, Any]:
    """Audit a SoulTree for local neighborhood hygiene, rubrics, lexical/semantic collisions, and balance.

    Enforces local structural & semantic hygiene with NO artificial global node count cap so the
    Soul Tree can expand across the full universe of skills and subjects.

    Per-root depth budgets default to ``max_depth`` (3) and can be widened per root via
    ``tree.depth_budgets`` or ``root_max_depths`` (1..5). Root balance is report-only: a root
    outside ``[min_root_share_pct, max_root_share_pct]`` is surfaced as an ``info`` note, never
    as a warning, so it cannot fail ``--strict``.
    """
    errors: list[AuditFinding] = []
    warnings: list[AuditFinding] = []
    notes: list[AuditFinding] = []
    depth_budgets = _effective_depth_budgets(tree, max_depth=max_depth, root_max_depths=root_max_depths)

    # 0. Schema invariants
    for schema_err in validate_tree(tree):
        errors.append(AuditFinding("error", "schema_invalid", schema_err))

    ordered = tree.sorted_nodes()
    children_by_parent: dict[str, list[SoulNode]] = {}
    for node in ordered:
        if node.parent is not None:
            children_by_parent.setdefault(node.parent, []).append(node)

    # (a) Per-root max depth & zero 1-child degenerate chains
    depth_dist: Counter[int] = Counter()
    observed_max_depth = 0
    for node in ordered:
        depth = _node_depth(node)
        depth_dist[depth] += 1
        if depth > observed_max_depth:
            observed_max_depth = depth
        root_budget = depth_budgets.get(node.category, max_depth)
        if depth > root_budget:
            errors.append(
                AuditFinding(
                    "error",
                    "max_depth_exceeded",
                    f"Node {node.id!r} has depth {depth} (max allowed for root {node.category!r}: {root_budget}).",
                    node_id=node.id,
                    metric=float(depth),
                )
            )
        kids = children_by_parent.get(node.id, [])
        if len(kids) == 1:
            errors.append(
                AuditFinding(
                    "error",
                    "single_child_chain",
                    f"Node {node.id!r} has a degenerate 1-child chain ({kids[0].id!r}); fold or add >= 2 children.",
                    node_id=node.id,
                    peer_id=kids[0].id,
                    metric=1.0,
                )
            )

    # (b) Example count >= min_examples & duplicate / near-duplicate detection
    global_examples: dict[str, str] = {}
    example_records: list[tuple[str, str, set[str]]] = []
    example_counts: list[int] = []
    for node in ordered:
        ex_count = len(node.examples)
        example_counts.append(ex_count)
        if ex_count < min_examples:
            errors.append(
                AuditFinding(
                    "error",
                    "too_few_examples",
                    f"Node {node.id!r} has {ex_count} example(s); minimum required is {min_examples}.",
                    node_id=node.id,
                    metric=float(ex_count),
                )
            )
        seen_local: dict[str, str] = {}
        local_tokens: list[tuple[str, set[str]]] = []
        for ex in node.examples:
            norm = _normalize_whitespace(ex)
            toks = _example_tokens(ex)
            if norm in seen_local:
                errors.append(
                    AuditFinding(
                        "error",
                        "duplicate_example",
                        f"Node {node.id!r} has duplicate example {ex!r}.",
                        node_id=node.id,
                        metric=1.0,
                    )
                )
            else:
                for prev_ex, prev_toks in local_tokens:
                    sim = _jaccard(toks, prev_toks)
                    if sim >= dup_jaccard_threshold:
                        errors.append(
                            AuditFinding(
                                "error",
                                "near_duplicate_example",
                                f"Node {node.id!r} has near-duplicate examples {prev_ex!r} and {ex!r} (Jaccard={sim:.2f}).",
                                node_id=node.id,
                                metric=sim,
                            )
                        )
                seen_local[norm] = ex
                local_tokens.append((ex, toks))

            if norm in global_examples and global_examples[norm] != node.id:
                errors.append(
                    AuditFinding(
                        "error",
                        "duplicate_example_cross_node",
                        f"Example {ex!r} is duplicated across {global_examples[norm]!r} and {node.id!r}.",
                        node_id=node.id,
                        peer_id=global_examples[norm],
                        metric=1.0,
                    )
                )
            else:
                global_examples[norm] = node.id
            example_records.append((node.id, ex, toks))

    # Cross-node near-duplicate example check. Only pairs that share a word can be near-duplicates,
    # so a word index stands in for comparing every pair (5,000 examples make 12 million pairs).
    records_by_token: dict[str, list[int]] = {}
    for idx, (_, _, toks) in enumerate(example_records):
        if len(toks) >= 2:
            for tok in toks:
                records_by_token.setdefault(tok, []).append(idx)
    for i in range(len(example_records)):
        nid_a, ex_a, toks_a = example_records[i]
        if len(toks_a) < 2:
            continue
        shared = Counter(j for tok in toks_a for j in records_by_token[tok] if j > i)
        for j in range(i + 1, len(example_records)) if cross_dup_jaccard_threshold <= 0 else sorted(shared):
            nid_b, ex_b, toks_b = example_records[j]
            if nid_a == nid_b or len(toks_b) < 2:
                continue
            sim = shared[j] / (len(toks_a) + len(toks_b) - shared[j])
            if sim >= 1.0 and _normalize_whitespace(ex_a) == _normalize_whitespace(ex_b):
                continue  # already reported as exact duplicate
            if sim >= cross_dup_jaccard_threshold:
                warnings.append(
                    AuditFinding(
                        "warning",
                        "near_duplicate_example_cross_node",
                        f"Near-duplicate examples across {nid_a!r} ({ex_a!r}) and {nid_b!r} ({ex_b!r}) (Jaccard={sim:.2f}).",
                        node_id=nid_a,
                        peer_id=nid_b,
                        metric=sim,
                    )
                )

    # (c) Missing root_descriptions, includes, excludes rubrics
    roots_with_desc = 0
    for root in tree.roots:
        if _has_root_description(tree.root_descriptions, root):
            roots_with_desc += 1
        else:
            errors.append(
                AuditFinding(
                    "error",
                    "missing_root_description",
                    f"Root {root!r} is missing a top-level root_descriptions entry.",
                    node_id=root,
                )
            )

    nodes_with_includes = 0
    nodes_with_excludes = 0
    for node in ordered:
        if node.includes:
            nodes_with_includes += 1
        else:
            errors.append(
                AuditFinding(
                    "error",
                    "missing_includes",
                    f"Node {node.id!r} is missing contrastive 'includes' rubric items.",
                    node_id=node.id,
                )
            )
        if node.excludes:
            nodes_with_excludes += 1
        else:
            errors.append(
                AuditFinding(
                    "error",
                    "missing_excludes",
                    f"Node {node.id!r} is missing contrastive 'excludes' rubric items.",
                    node_id=node.id,
                )
            )

    # (d) Sibling & cross-branch lexical overlap warnings (TF-IDF cosine + token Jaccard)
    docs = {node.id: _node_semantic_tokens(node) for node in ordered}
    token_sets = {nid: set(toks) for nid, toks in docs.items()}
    vectors = _build_tfidf_vectors(docs)

    sibling_pairs: list[dict[str, Any]] = []
    cross_branch_pairs: list[dict[str, Any]] = []
    for i in range(len(ordered)):
        a = ordered[i]
        toks_a = token_sets[a.id]
        for j in range(i + 1, len(ordered)):
            b = ordered[j]
            toks_b = token_sets[b.id]
            if toks_a and toks_b and toks_a.isdisjoint(toks_b):
                continue  # no shared token: both overlaps are zero
            if _is_ancestor(a.id, b.id):
                continue
            cos = _cosine(vectors[a.id], vectors[b.id])
            jac = _jaccard(token_sets[a.id], token_sets[b.id])
            if cos == 0.0 and jac == 0.0:
                continue
            pair_info = {
                "node_a": a.id,
                "node_b": b.id,
                "tfidf_cosine": round(cos, 4),
                "token_jaccard": round(jac, 4),
            }
            if a.category == b.category and a.parent == b.parent:
                sibling_pairs.append(pair_info)
                if cos >= sibling_overlap_threshold or jac >= sibling_overlap_threshold:
                    warnings.append(
                        AuditFinding(
                            "warning",
                            "sibling_lexical_overlap",
                            f"High sibling overlap between {a.id!r} and {b.id!r} "
                            f"(cosine={cos:.2f}, jaccard={jac:.2f}).",
                            node_id=a.id,
                            peer_id=b.id,
                            metric=max(cos, jac),
                        )
                    )
            else:
                cross_branch_pairs.append(pair_info)
                if cos >= cross_branch_overlap_threshold or jac >= cross_branch_overlap_threshold:
                    warnings.append(
                        AuditFinding(
                            "warning",
                            "cross_branch_lexical_overlap",
                            f"High cross-branch overlap between {a.id!r} and {b.id!r} "
                            f"(cosine={cos:.2f}, jaccard={jac:.2f}).",
                            node_id=a.id,
                            peer_id=b.id,
                            metric=max(cos, jac),
                        )
                    )

    sibling_pairs.sort(key=lambda p: (-max(p["tfidf_cosine"], p["token_jaccard"]), p["node_a"], p["node_b"]))
    cross_branch_pairs.sort(key=lambda p: (-max(p["tfidf_cosine"], p["token_jaccard"]), p["node_a"], p["node_b"]))

    # (d2) Optional dense semantic embedding collision & cross-branch duplicate audit
    semantic_info: Optional[dict[str, Any]] = None
    if semantic:
        sem_warnings, semantic_info = _run_semantic_audit(
            ordered,
            embed_threshold=embed_threshold,
            cross_branch_embed_threshold=cross_branch_embed_threshold,
            nlp_dir=nlp_dir,
            encoder=encoder,
            top_overlaps=top_overlaps,
            semantic_mode=semantic_mode,
        )
        warnings.extend(sem_warnings)

    # (e) Root balance report & node scale summary
    total_nodes = len(ordered)
    leaf_nodes = sum(1 for n in ordered if n.id not in children_by_parent)
    internal_nodes = total_nodes - leaf_nodes
    root_balance: dict[str, dict[str, Any]] = {}
    for root in tree.roots:
        r_nodes = [n for n in ordered if n.category == root]
        r_count = len(r_nodes)
        r_leaves = sum(1 for n in r_nodes if n.id not in children_by_parent)
        r_depth = max((_node_depth(n) for n in r_nodes), default=0)
        share_pct = round((100.0 * r_count / total_nodes), 2) if total_nodes else 0.0
        root_balance[root] = {
            "nodes": r_count,
            "leaves": r_leaves,
            "internal": r_count - r_leaves,
            "share_pct": share_pct,
            "max_depth": r_depth,
            "depth_budget": depth_budgets.get(root, max_depth),
        }
        if total_nodes > 0 and len(tree.roots) >= 2:
            if share_pct < min_root_share_pct:
                notes.append(
                    AuditFinding(
                        "info",
                        "root_underrepresented",
                        f"Root {root!r} has only {r_count}/{total_nodes} nodes ({share_pct:.1f}% < {min_root_share_pct:.1f}%).",
                        node_id=root,
                        metric=share_pct,
                    )
                )
            elif share_pct > max_root_share_pct:
                notes.append(
                    AuditFinding(
                        "info",
                        "root_overrepresented",
                        f"Root {root!r} has {r_count}/{total_nodes} nodes ({share_pct:.1f}% > {max_root_share_pct:.1f}%).",
                        node_id=root,
                        metric=share_pct,
                    )
                )

    governance_by_mode: Counter[str] = Counter()
    governance_annotated = 0
    governance_prereq_edges = 0
    for node in tree.nodes:
        gov = node.governance
        if not isinstance(gov, dict):
            continue
        governance_annotated += 1
        pmode = str(gov.get("progress_mode") or "")
        if pmode:
            governance_by_mode[pmode] += 1
        prereqs = gov.get("prerequisites")
        if isinstance(prereqs, list):
            governance_prereq_edges += len(prereqs)
        if pmode in ("mastery", "dual"):
            dokim = gov.get("dokim")
            ev_modes = dokim.get("evidence_modes") if isinstance(dokim, dict) else None
            if isinstance(ev_modes, list) and ev_modes:
                if not any(m in GRADED_EVIDENCE_MODES for m in ev_modes):
                    errors.append(
                        AuditFinding(
                            "error",
                            "governance_ungraded_mastery",
                            f"Node {node.id!r} has progress_mode={pmode!r} but dokim.evidence_modes "
                            f"{ev_modes!r} lacks a graded assessment mode ({', '.join(sorted(GRADED_EVIDENCE_MODES))}).",
                            node_id=node.id,
                        )
                    )

    tag_dep_edges = sum(len(n.tag_dependencies) for n in ordered)
    facets_annotated = sum(1 for n in ordered if n.facets)
    facet_counts: Counter[str] = Counter()
    for n in ordered:
        for fk, fv in n.facets.items():
            if fv:
                facet_counts[fk] += 1

    summary = {
        "tree": tree.name,
        "version": tree.version,
        "total_nodes": total_nodes,
        "leaf_nodes": leaf_nodes,
        "internal_nodes": internal_nodes,
        "max_depth": observed_max_depth,
        "depth_distribution": {str(k): v for k, v in sorted(depth_dist.items())},
        "examples_total": sum(example_counts),
        "examples_min": min(example_counts) if example_counts else 0,
        "examples_avg": round(sum(example_counts) / total_nodes, 2) if total_nodes else 0.0,
        "examples_max": max(example_counts) if example_counts else 0,
        "rubric_coverage": {
            "root_descriptions_pct": round(100.0 * roots_with_desc / len(tree.roots), 2) if tree.roots else 0.0,
            "includes_pct": round(100.0 * nodes_with_includes / total_nodes, 2) if total_nodes else 0.0,
            "excludes_pct": round(100.0 * nodes_with_excludes / total_nodes, 2) if total_nodes else 0.0,
        },
        "governance": {
            "annotated_nodes": governance_annotated,
            "by_progress_mode": dict(sorted(governance_by_mode.items())),
            "prerequisite_edges": governance_prereq_edges,
        },
        "search_metadata": {
            "tag_dependency_edges": tag_dep_edges,
            "facets_annotated_nodes": facets_annotated,
            "facet_counts_by_key": dict(sorted(facet_counts.items())),
        },
        "root_balance": root_balance,
    }

    diagnostics: dict[str, Any] = {
        "top_sibling_overlaps": sibling_pairs[:top_overlaps],
        "top_cross_branch_overlaps": cross_branch_pairs[:top_overlaps],
    }
    if semantic_info is not None:
        diagnostics["semantic_audit"] = semantic_info

    return {
        "passed": len(errors) == 0,
        "strict_passed": len(errors) == 0 and len(warnings) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "note_count": len(notes),
        "summary": summary,
        "errors": [f.to_dict() for f in errors],
        "warnings": [f.to_dict() for f in warnings],
        "notes": [f.to_dict() for f in notes],
        "diagnostics": diagnostics,
    }


def render_audit_report(report: Mapping[str, Any], *, strict: bool = False) -> str:
    """Format an audit report for terminal display."""
    s = report["summary"]
    lines: list[str] = []
    ok = report["strict_passed"] if strict else report["passed"]
    status = "PASS" if ok else "FAIL"
    mode = " (strict)" if strict else ""
    lines.append(
        f"Soul Tree Audit [{status}{mode}]: {s['tree']} v{s['version']} "
        f"({s['total_nodes']} nodes: {s['leaf_nodes']} leaves, {s['internal_nodes']} internal; "
        f"max depth={s['max_depth']})"
    )
    depth_str = ", ".join(f"L{k}={v}" for k, v in s["depth_distribution"].items())
    lines.append(
        f"  Depth distribution: {depth_str} | "
        f"Examples: total={s['examples_total']} (min={s['examples_min']}, avg={s['examples_avg']}, max={s['examples_max']})"
    )
    rc = s["rubric_coverage"]
    lines.append(
        f"  Rubric coverage: root_descriptions={rc['root_descriptions_pct']}%, "
        f"includes={rc['includes_pct']}%, excludes={rc['excludes_pct']}%"
    )
    lines.append("  Root balance:")
    for root, info in s["root_balance"].items():
        budget = info.get("depth_budget")
        budget_note = f"/L{budget}" if budget is not None else ""
        lines.append(
            f"    - {root:<10} {info['nodes']:>3} nodes ({info['share_pct']:>5.1f}%), "
            f"{info['leaves']:>2} leaves, max depth L{info['max_depth']}{budget_note}"
        )

    lines.append(
        f"  Findings: {report['error_count']} error(s), {report['warning_count']} warning(s), "
        f"{report.get('note_count', 0)} note(s)"
    )
    for err in report["errors"]:
        lines.append(f"    [ERROR:{err['code']}] {err['message']}")
    for warn in report["warnings"]:
        lines.append(f"    [WARN:{warn['code']}] {warn['message']}")
    for note in report.get("notes", []):
        lines.append(f"    [NOTE:{note['code']}] {note['message']}")

    top_sib = report.get("diagnostics", {}).get("top_sibling_overlaps", [])[:5]
    if top_sib:
        lines.append("  Closest sibling pairs:")
        for p in top_sib:
            lines.append(
                f"    - {p['node_a']} <-> {p['node_b']} "
                f"(cosine={p['tfidf_cosine']:.3f}, jaccard={p['token_jaccard']:.3f})"
            )

    top_cross = report.get("diagnostics", {}).get("top_cross_branch_overlaps", [])[:5]
    if top_cross:
        lines.append("  Closest cross-branch pairs:")
        for p in top_cross:
            lines.append(
                f"    - {p['node_a']} <-> {p['node_b']} "
                f"(cosine={p['tfidf_cosine']:.3f}, jaccard={p['token_jaccard']:.3f})"
            )

    sem = report.get("diagnostics", {}).get("semantic_audit")
    if isinstance(sem, Mapping):
        if sem.get("available"):
            mode_label = sem.get("index_mode", "exact")
            pairs_note = ""
            if sem.get("total_possible_pairs"):
                pairs_note = (
                    f", pairs={sem.get('candidate_pairs_evaluated', 0)}/{sem.get('total_possible_pairs')} "
                    f"({sem.get('pair_reduction_ratio', 0.0):.1%} reduced)"
                )
            lines.append(
                f"  Semantic audit (ONNX positive-only) [{mode_label}]: {sem.get('nodes_embedded', 0)} nodes embedded{pairs_note}, "
                f"{sem.get('sibling_collision_count', 0)} sibling collision(s) (>={sem.get('embed_threshold')}), "
                f"{sem.get('cross_branch_duplicate_count', 0)} cross-branch duplicate candidate(s) "
                f"(>={sem.get('cross_branch_embed_threshold')})"
            )
            for p in sem.get("top_sibling_collisions", [])[:5]:
                lines.append(
                    f"    - [sib] {p['node_a']} <-> {p['node_b']} (embed_cosine={p['embedding_cosine']:.3f})"
                )
            for p in sem.get("top_cross_branch_duplicates", [])[:5]:
                lines.append(
                    f"    - [cross] {p['node_a']} <-> {p['node_b']} (embed_cosine={p['embedding_cosine']:.3f})"
                )
        else:
            lines.append(
                f"  Semantic audit (offline fallback -> lexical_only): {sem.get('reason', 'unavailable')}"
            )

    return "\n".join(lines)

"""Atma Compass: read-only Tier-0 embedding + Soul Tree graph discovery engine (OMNI-421).

Combines frozen local ``all-MiniLM-L6-v2`` embeddings (via ``ONNXTextEncoder`` with a
deterministic zero-dependency NumPy lexical fallback) and Soul Tree graph structure
(``parent``, siblings, ``tag_dependencies``, ``also_in``) to power three open-ended
discovery lenses plus additive goal bridges:

1. ``progression`` — directed ``tag_dependencies`` unlocks and deeper child skills.
2. ``subspace_siblings`` — same-parent siblings, ``also_in`` bridges, and local craft.
3. ``cross_domain_sparks`` — semantic neighbors strictly outside active L1 branches.
4. ``goal_bridges`` — additive stepping stones toward optional Dharma Goal targets.

Atma Compass is strictly read-only: it never classifies tasks, never edits the Soul Tree,
and never writes to Dharma.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping, Optional, Sequence, Union

import numpy as np

from .audit import (
    DEFAULT_ANN_MIN_NODES,
    SemanticANNIndex,
    VALID_SEMANTIC_MODES,
    _load_onnx_text_encoder,
    _resolve_nlp_dir,
    node_positive_doc,
)
from .drift import compute_content_hash
from .schema import SoulNode, SoulTree, load_tree, resolve_tree_path

DEFAULT_COMPASS_BENCHMARK_PATH = (
    Path(__file__).resolve().parent / "benchmarks" / "compass_benchmark.json"
)
DEFAULT_COMPASS_ANN_AUTO_MIN_NODES = 10_000
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


class LexicalHashingEncoder:
    """Deterministic zero-dependency NumPy hashing encoder for offline fallback."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = int(dim)

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        mat = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row_idx, raw in enumerate(texts):
            text = (raw or "").casefold()
            tokens = _TOKEN_RE.findall(text)
            for tok in tokens:
                self._add_feature(mat, row_idx, f"w:{tok}", 1.0)
                if len(tok) >= 3:
                    padded = f"^{tok}$"
                    for n in (3, 4):
                        for i in range(0, len(padded) - n + 1):
                            self._add_feature(mat, row_idx, f"c:{padded[i:i+n]}", 0.35)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms == 0.0, 1.0, norms)
        return (mat / norms).astype(np.float32)

    def _add_feature(self, mat: np.ndarray, row_idx: int, feat: str, weight: float) -> None:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little", signed=False)
        col = h % self.dim
        sign = 1.0 if ((h >> 63) & 1) == 0 else -1.0
        mat[row_idx, col] += sign * weight


def _l2_normalize_matrix(arr: np.ndarray) -> np.ndarray:
    mat = np.nan_to_num(np.asarray(arr, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    if mat.ndim == 1:
        mat = mat.reshape(1, -1)
    if mat.size == 0:
        return mat
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms == 0.0, 1.0, norms)
    return (mat / norms).astype(np.float32)


def _doc_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-")
    return cleaned or "soul-tree"


def _resolve_cache_dir(cache_dir: Optional[Union[str, Path]]) -> Path:
    if cache_dir is not None:
        return Path(cache_dir)
    env_dir = os.environ.get("ATMA_COMPASS_CACHE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    repo_root = Path(__file__).resolve().parents[2]
    local_dir = repo_root / ".omni-local" / "compass"
    try:
        local_dir.mkdir(parents=True, exist_ok=True)
        return local_dir
    except OSError:
        return Path(tempfile.gettempdir()) / "omni-compass"


def _resolve_encoder(
    *,
    encoder: Optional[Any] = None,
    nlp_dir: Optional[Union[str, Path]] = None,
) -> tuple[Any, str, str]:
    """Return ``(encoder_obj, backend_name, encoder_tag)``."""
    if encoder is not None:
        tag = getattr(encoder, "encoder_tag", None) or type(encoder).__name__
        backend = getattr(encoder, "backend", None) or (
            "lexical_fallback" if isinstance(encoder, LexicalHashingEncoder) else "custom"
        )
        return encoder, str(backend), _safe_slug(str(tag))

    resolved_dir = _resolve_nlp_dir(nlp_dir)
    if resolved_dir is not None:
        try:
            onnx_enc = _load_onnx_text_encoder(resolved_dir)
            tag = _safe_slug(f"onnx-{resolved_dir.name}")
            return onnx_enc, "onnx", tag
        except Exception:
            pass
    return LexicalHashingEncoder(), "lexical_fallback", "lexical-hashing-v1"


def _encode_texts(encoder: Any, texts: Sequence[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    if hasattr(encoder, "encode"):
        raw = encoder.encode(list(texts))
    elif callable(encoder):
        raw = encoder(list(texts))
    else:
        raise TypeError(f"Unsupported encoder {type(encoder).__name__}: expected .encode() or callable.")
    return _l2_normalize_matrix(np.asarray(raw, dtype=np.float32))


def _l1_branch(node_id: str) -> str:
    parts = node_id.split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 else node_id


@dataclass
class CompassIndex:
    """Content-hashed node-embedding index for a Soul Tree."""

    tree_id: str
    content_hash: str
    backend: str
    encoder_tag: str
    node_ids: list[str]
    id_to_idx: dict[str, int]
    vectors: np.ndarray
    doc_hashes: list[str]
    cache_path: Optional[Path]
    cache_hit: bool
    encoded_count: int
    index_mode: str
    encoder: Any
    ann_index: Optional[SemanticANNIndex] = None

    @classmethod
    def build_or_load(
        cls,
        tree: SoulTree,
        *,
        encoder: Optional[Any] = None,
        nlp_dir: Optional[Union[str, Path]] = None,
        cache_dir: Optional[Union[str, Path]] = None,
        index_mode: str = "auto",
        ann_min_nodes: int = DEFAULT_ANN_MIN_NODES,
    ) -> "CompassIndex":
        if index_mode not in VALID_SEMANTIC_MODES:
            raise ValueError(
                f"Invalid index_mode {index_mode!r}; expected one of {', '.join(VALID_SEMANTIC_MODES)}."
            )

        enc_obj, backend, encoder_tag = _resolve_encoder(encoder=encoder, nlp_dir=nlp_dir)
        ordered = tree.sorted_nodes()
        node_ids = [n.id for n in ordered]
        docs = [node_positive_doc(n) for n in ordered]
        doc_hashes = [_doc_sha256(doc) for doc in docs]
        tree_id = tree.name or "omni-soul-tree"
        content_hash = compute_content_hash(tree)

        resolved_cache_dir = _resolve_cache_dir(cache_dir)
        safe_tree = _safe_slug(tree_id)
        cache_file = resolved_cache_dir / f"{safe_tree}--{content_hash[:16]}--{encoder_tag}.npz"

        # 1. Exact cache hit for (tree_id, content_hash, encoder_tag)
        if cache_file.exists():
            try:
                loaded = np.load(cache_file, allow_pickle=False)
                cached_ids = [str(x) for x in loaded["node_ids"].tolist()]
                cached_hashes = [str(x) for x in loaded["doc_hashes"].tolist()]
                if cached_ids == node_ids and cached_hashes == doc_hashes:
                    vectors = _l2_normalize_matrix(loaded["vectors"].astype(np.float32))
                    return cls._finalize(
                        tree_id=tree_id,
                        content_hash=content_hash,
                        backend=backend,
                        encoder_tag=encoder_tag,
                        node_ids=node_ids,
                        vectors=vectors,
                        doc_hashes=doc_hashes,
                        cache_path=cache_file,
                        cache_hit=True,
                        encoded_count=0,
                        index_mode=index_mode,
                        ann_min_nodes=ann_min_nodes,
                        encoder=enc_obj,
                    )
            except Exception:
                pass

        # 2. Incremental reuse from prior snapshot for the same (tree_id, encoder_tag)
        reused: dict[str, tuple[str, np.ndarray]] = {}
        prior_files = sorted(
            resolved_cache_dir.glob(f"{safe_tree}--*--{encoder_tag}.npz"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for prior in prior_files:
            if prior == cache_file:
                continue
            try:
                prev = np.load(prior, allow_pickle=False)
                prev_ids = [str(x) for x in prev["node_ids"].tolist()]
                prev_hashes = [str(x) for x in prev["doc_hashes"].tolist()]
                prev_vecs = prev["vectors"].astype(np.float32)
                for nid, dh, vec in zip(prev_ids, prev_hashes, prev_vecs):
                    reused[nid] = (dh, vec)
                break
            except Exception:
                continue

        missing_indices: list[int] = []
        missing_docs: list[str] = []
        expected_dim: Optional[int] = None
        for idx, (nid, dh, doc) in enumerate(zip(node_ids, doc_hashes, docs)):
            entry = reused.get(nid)
            if entry is not None and entry[0] == dh:
                if expected_dim is None:
                    expected_dim = int(entry[1].shape[0])
                elif int(entry[1].shape[0]) != expected_dim:
                    missing_indices.append(idx)
                    missing_docs.append(doc)
                    continue
            else:
                missing_indices.append(idx)
                missing_docs.append(doc)

        encoded_count = len(missing_docs)
        if missing_docs:
            new_vecs = _encode_texts(enc_obj, missing_docs)
            dim = int(new_vecs.shape[1]) if new_vecs.ndim == 2 and new_vecs.size else (expected_dim or 384)
        else:
            new_vecs = np.zeros((0, expected_dim or 384), dtype=np.float32)
            dim = expected_dim or 384

        vectors = np.zeros((len(node_ids), dim), dtype=np.float32)
        new_ptr = 0
        missing_set = set(missing_indices)
        for idx, nid in enumerate(node_ids):
            if idx in missing_set:
                vectors[idx] = new_vecs[new_ptr]
                new_ptr += 1
            else:
                vectors[idx] = reused[nid][1]
        vectors = _l2_normalize_matrix(vectors)

        try:
            resolved_cache_dir.mkdir(parents=True, exist_ok=True)
            np.savez(
                cache_file,
                node_ids=np.asarray(node_ids),
                doc_hashes=np.asarray(doc_hashes),
                vectors=vectors.astype(np.float32),
            )
        except OSError:
            cache_file = None

        return cls._finalize(
            tree_id=tree_id,
            content_hash=content_hash,
            backend=backend,
            encoder_tag=encoder_tag,
            node_ids=node_ids,
            vectors=vectors,
            doc_hashes=doc_hashes,
            cache_path=cache_file,
            cache_hit=False,
            encoded_count=encoded_count,
            index_mode=index_mode,
            ann_min_nodes=ann_min_nodes,
            encoder=enc_obj,
        )

    @classmethod
    def _finalize(
        cls,
        *,
        tree_id: str,
        content_hash: str,
        backend: str,
        encoder_tag: str,
        node_ids: list[str],
        vectors: np.ndarray,
        doc_hashes: list[str],
        cache_path: Optional[Path],
        cache_hit: bool,
        encoded_count: int,
        index_mode: str,
        ann_min_nodes: int,
        encoder: Any,
    ) -> "CompassIndex":
        id_to_idx = {nid: idx for idx, nid in enumerate(node_ids)}
        use_ann = (
            index_mode == "ann" and len(node_ids) >= ann_min_nodes
        ) or (
            index_mode == "auto" and len(node_ids) >= max(ann_min_nodes, DEFAULT_COMPASS_ANN_AUTO_MIN_NODES)
        )
        ann = SemanticANNIndex(vectors) if use_ann and len(node_ids) >= 2 else None
        effective_mode = "ann" if ann is not None else "exact"
        return cls(
            tree_id=tree_id,
            content_hash=content_hash,
            backend=backend,
            encoder_tag=encoder_tag,
            node_ids=node_ids,
            id_to_idx=id_to_idx,
            vectors=vectors,
            doc_hashes=doc_hashes,
            cache_path=cache_path,
            cache_hit=cache_hit,
            encoded_count=encoded_count,
            index_mode=effective_mode,
            encoder=encoder,
            ann_index=ann,
        )

    def encode_query(self, text: str) -> np.ndarray:
        mat = _encode_texts(self.encoder, [text])
        if mat.size == 0:
            dim = int(self.vectors.shape[1]) if self.vectors.ndim == 2 and self.vectors.size else 384
            return np.zeros(dim, dtype=np.float32)
        return mat[0]

    def cosine_scores(self, query_vec: np.ndarray) -> np.ndarray:
        if self.vectors.size == 0:
            return np.zeros(0, dtype=np.float32)
        q64 = np.nan_to_num(query_vec.astype(np.float64), nan=0.0, posinf=0.0, neginf=0.0)
        return (self.vectors.astype(np.float64) @ q64).astype(np.float32)


class CompassEngine:
    """Read-only 3-lens discovery + additive goal-bridge engine over a Soul Tree."""

    def __init__(
        self,
        tree: Optional[SoulTree] = None,
        *,
        tree_path: Optional[Union[str, Path]] = None,
        encoder: Optional[Any] = None,
        nlp_dir: Optional[Union[str, Path]] = None,
        cache_dir: Optional[Union[str, Path]] = None,
        index_mode: str = "auto",
        ann_min_nodes: int = DEFAULT_ANN_MIN_NODES,
    ) -> None:
        self.tree = tree if tree is not None else load_tree(resolve_tree_path(tree_path))
        self.index = CompassIndex.build_or_load(
            self.tree,
            encoder=encoder,
            nlp_dir=nlp_dir,
            cache_dir=cache_dir,
            index_mode=index_mode,
            ann_min_nodes=ann_min_nodes,
        )
        self.node_map: dict[str, SoulNode] = self.tree.node_map()
        self.children_map: dict[str, list[str]] = {nid: [] for nid in self.node_map}
        self.siblings_map: dict[str, list[str]] = {nid: [] for nid in self.node_map}
        self.unlocks_map: dict[str, list[str]] = {nid: [] for nid in self.node_map}
        self.prereqs_map: dict[str, list[str]] = {nid: [] for nid in self.node_map}
        self.also_in_map: dict[str, set[str]] = {nid: set() for nid in self.node_map}

        by_parent: dict[tuple[str, Optional[str]], list[str]] = {}
        for node in self.tree.sorted_nodes():
            by_parent.setdefault((node.category, node.parent), []).append(node.id)
            if node.parent and node.parent in self.children_map:
                self.children_map[node.parent].append(node.id)
            for dep in node.tag_dependencies:
                if dep in self.node_map and dep != node.id:
                    self.prereqs_map[node.id].append(dep)
                    self.unlocks_map[dep].append(node.id)
            for alt in node.also_in:
                if alt in self.node_map and alt != node.id:
                    self.also_in_map[node.id].add(alt)
                    self.also_in_map[alt].add(node.id)
        for group in by_parent.values():
            for nid in group:
                self.siblings_map[nid] = [other for other in group if other != nid]

    def node_path_names(self, node_id: str) -> list[str]:
        names: list[str] = []
        cur: Optional[str] = node_id
        seen: set[str] = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            node = self.node_map.get(cur)
            if node is None:
                break
            names.append(node.name)
            cur = node.parent
        names.reverse()
        return names

    def _format_item(
        self,
        node_id: str,
        *,
        score: float,
        reason: str,
        relation: str,
        via: Sequence[str] = (),
        hops: Optional[int] = None,
    ) -> dict[str, Any]:
        node = self.node_map[node_id]
        payload: dict[str, Any] = {
            "node_id": node.id,
            "name": node.name,
            "category": node.category,
            "path": self.node_path_names(node.id),
            "score": round(float(score), 4),
            "reason": reason,
            "relation": relation,
            "via": list(via),
        }
        if hops is not None:
            payload["hops"] = int(hops)
        return payload

    def _meta(self) -> dict[str, Any]:
        return {
            "tree_id": self.index.tree_id,
            "content_hash": self.index.content_hash,
            "backend": self.index.backend,
            "index_mode": self.index.index_mode,
        }

    def _pair_cosine(self, nid_a: str, nid_b: str) -> float:
        ia = self.index.id_to_idx.get(nid_a)
        ib = self.index.id_to_idx.get(nid_b)
        if ia is None or ib is None:
            return 0.0
        return float(np.dot(self.index.vectors[ia], self.index.vectors[ib]))

    def _max_cosine_to_set(self, candidate_id: str, sources: Sequence[str]) -> tuple[float, Optional[str]]:
        ic = self.index.id_to_idx.get(candidate_id)
        if ic is None or not sources:
            return 0.0, None
        cvec = self.index.vectors[ic]
        best_sim = -1.0
        best_src: Optional[str] = None
        for src in sources:
            isrc = self.index.id_to_idx.get(src)
            if isrc is None:
                continue
            sim = float(np.dot(cvec, self.index.vectors[isrc]))
            if sim > best_sim:
                best_sim = sim
                best_src = src
        if best_src is None:
            return 0.0, None
        return best_sim, best_src

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        category: Optional[str] = None,
    ) -> dict[str, Any]:
        cleaned = (query or "").strip()
        if not cleaned or limit <= 0:
            return {**self._meta(), "query": cleaned, "results": []}
        qvec = self.index.encode_query(cleaned)
        sims = self.index.cosine_scores(qvec)
        order = np.argsort(-sims)
        results: list[dict[str, Any]] = []
        cat_filter = category.strip().casefold() if category else None
        for idx in order:
            nid = self.index.node_ids[int(idx)]
            node = self.node_map[nid]
            if cat_filter and node.category.casefold() != cat_filter:
                continue
            results.append(
                self._format_item(
                    nid,
                    score=float(sims[int(idx)]),
                    reason=f"Semantic match for {cleaned!r}",
                    relation="search_match",
                )
            )
            if len(results) >= limit:
                break
        return {**self._meta(), "query": cleaned, "results": results}

    def similar(
        self,
        node_id: str,
        *,
        limit: int = 10,
        cross_branch_only: bool = False,
    ) -> dict[str, Any]:
        if node_id not in self.node_map:
            raise KeyError(f"Unknown Soul Tree node: {node_id!r}")
        if limit <= 0:
            return {**self._meta(), "node_id": node_id, "cross_branch_only": cross_branch_only, "results": []}

        src_node = self.node_map[node_id]
        src_branch = _l1_branch(node_id)
        src_idx = self.index.id_to_idx[node_id]
        sims = self.index.cosine_scores(self.index.vectors[src_idx])
        order = np.argsort(-sims)

        siblings = set(self.siblings_map.get(node_id, ()))
        unlocks = set(self.unlocks_map.get(node_id, ()))
        prereqs = set(self.prereqs_map.get(node_id, ()))
        also_in = self.also_in_map.get(node_id, set())

        results: list[dict[str, Any]] = []
        for idx in order:
            nid = self.index.node_ids[int(idx)]
            if nid == node_id:
                continue
            if cross_branch_only and _l1_branch(nid) == src_branch:
                continue
            cos = float(sims[int(idx)])
            if nid in unlocks:
                rel = "unlocks"
                reason = f"Unlocked by {src_node.name} (prerequisite link)"
            elif nid in prereqs:
                rel = "prerequisite"
                reason = f"Prerequisite for {src_node.name}"
            elif nid in also_in:
                rel = "also_in"
                reason = f"Cross-linked via also_in with {src_node.name}"
            elif nid in siblings:
                rel = "sibling"
                reason = f"Sibling under {self.node_map[src_node.parent].name if src_node.parent in self.node_map else src_node.category}"
            elif _l1_branch(nid) != src_branch:
                rel = "cross_domain_spark"
                reason = f"Cross-domain similarity to {src_node.name} (cos={cos:.2f})"
            else:
                rel = "same_branch"
                reason = f"Same-branch neighbor of {src_node.name} (cos={cos:.2f})"
            results.append(
                self._format_item(nid, score=cos, reason=reason, relation=rel, via=[node_id])
            )
            if len(results) >= limit:
                break

        return {
            **self._meta(),
            "node_id": node_id,
            "cross_branch_only": cross_branch_only,
            "results": results,
        }

    def explore(
        self,
        completed_node_ids: Sequence[str],
        *,
        goal_node_ids: Sequence[str] = (),
        limit: int = 8,
        exclude_completed: bool = True,
    ) -> dict[str, Any]:
        valid_sources: list[str] = []
        ignored: list[str] = []
        seen_src: set[str] = set()
        for raw in completed_node_ids:
            nid = str(raw).strip()
            if not nid:
                continue
            if nid in self.node_map:
                if nid not in seen_src:
                    seen_src.add(nid)
                    valid_sources.append(nid)
            else:
                ignored.append(nid)

        valid_goals: list[str] = []
        seen_goals: set[str] = set()
        for raw in goal_node_ids:
            nid = str(raw).strip()
            if not nid:
                continue
            if nid in self.node_map:
                if nid not in seen_goals:
                    seen_goals.add(nid)
                    valid_goals.append(nid)
            elif nid not in ignored:
                ignored.append(nid)

        if not valid_sources or limit <= 0:
            goal_bridges = (
                self.bridge(valid_sources, valid_goals, limit=limit)["bridges"]
                if valid_goals and limit > 0
                else []
            )
            return {
                **self._meta(),
                "source_nodes": valid_sources,
                "goal_nodes": valid_goals,
                "ignored_node_ids": ignored,
                "progression": [],
                "subspace_siblings": [],
                "cross_domain_sparks": [],
                "goal_bridges": goal_bridges,
            }

        excluded = set(valid_sources) if exclude_completed else set()
        source_branches = {_l1_branch(nid) for nid in valid_sources}

        # 1. Progression: 1-hop unlocks -> 2-hop unlocks -> deeper children
        prog_candidates: dict[str, tuple[float, str, str, list[str]]] = {}

        def _consider_prog(nid: str, score: float, reason: str, rel: str, via: list[str]) -> None:
            if nid in excluded or nid not in self.node_map:
                return
            cur = prog_candidates.get(nid)
            if cur is None or score > cur[0]:
                prog_candidates[nid] = (score, reason, rel, via)

        # 1-hop tag_dependencies unlocks
        for src in valid_sources:
            for nxt in self.unlocks_map.get(src, ()):
                prereqs = self.prereqs_map.get(nxt, [])
                met = [p for p in prereqs if p in seen_src]
                frac = len(met) / max(len(prereqs), 1)
                cos = self._pair_cosine(src, nxt)
                score = 0.55 * frac + 0.45 * max(0.0, cos) + 0.25
                via_names = ", ".join(self.node_map[p].name for p in met)
                _consider_prog(
                    nxt,
                    score,
                    f"Unlocked by {via_names} ({len(met)}/{len(prereqs)} prerequisites met)",
                    "unlocks",
                    met,
                )

        # 2-hop tag_dependencies unlocks
        for hop1 in list(prog_candidates.keys()):
            for hop2 in self.unlocks_map.get(hop1, ()):
                if hop2 in prog_candidates or hop2 in excluded:
                    continue
                cos, best_src = self._max_cosine_to_set(hop2, valid_sources)
                score = 0.35 + 0.40 * max(0.0, cos)
                _consider_prog(
                    hop2,
                    score,
                    f"Two-step progression via {self.node_map[hop1].name}",
                    "unlocks_2hop",
                    [hop1] + ([best_src] if best_src else []),
                )

        # Unexplored children of active/completed nodes
        for src in valid_sources:
            for child in self.children_map.get(src, ()):
                if child in excluded:
                    continue
                cos = self._pair_cosine(src, child)
                score = 0.40 + 0.40 * max(0.0, cos)
                _consider_prog(
                    child,
                    score,
                    f"Deeper specialization under {self.node_map[src].name}",
                    "deepen",
                    [src],
                )

        progression = [
            self._format_item(nid, score=sc, reason=rsn, relation=rel, via=via)
            for nid, (sc, rsn, rel, via) in sorted(
                prog_candidates.items(), key=lambda kv: (-kv[1][0], kv[0])
            )[:limit]
        ]

        # 2. Subspace & Siblings: same-parent siblings, also_in, same-L1 branch
        sub_candidates: dict[str, tuple[float, str, str, list[str]]] = {}

        def _consider_sub(nid: str, score: float, reason: str, rel: str, via: list[str]) -> None:
            if nid in excluded or nid not in self.node_map:
                return
            cur = sub_candidates.get(nid)
            if cur is None or score > cur[0]:
                sub_candidates[nid] = (score, reason, rel, via)

        for src in valid_sources:
            src_node = self.node_map[src]
            for sib in self.siblings_map.get(src, ()):
                cos = self._pair_cosine(src, sib)
                parent_name = (
                    self.node_map[src_node.parent].name
                    if src_node.parent and src_node.parent in self.node_map
                    else src_node.category
                )
                _consider_sub(
                    sib,
                    0.35 + 0.55 * max(0.0, cos),
                    f"Sibling under {parent_name} (adjacent to {src_node.name})",
                    "sibling",
                    [src],
                )
            for alt in self.also_in_map.get(src, ()):
                cos = self._pair_cosine(src, alt)
                _consider_sub(
                    alt,
                    0.35 + 0.55 * max(0.0, cos),
                    f"Also linked to {src_node.name} across subspace",
                    "also_in",
                    [src],
                )

        # Backfill with same-L1 branch neighbors if siblings + also_in < limit
        if len(sub_candidates) < limit:
            for nid in self.index.node_ids:
                if nid in excluded or nid in sub_candidates:
                    continue
                if _l1_branch(nid) in source_branches:
                    cos, best_src = self._max_cosine_to_set(nid, valid_sources)
                    if best_src is not None:
                        _consider_sub(
                            nid,
                            0.15 + 0.65 * max(0.0, cos),
                            f"Same-branch topic near {self.node_map[best_src].name}",
                            "same_branch",
                            [best_src],
                        )

        subspace_siblings = [
            self._format_item(nid, score=sc, reason=rsn, relation=rel, via=via)
            for nid, (sc, rsn, rel, via) in sorted(
                sub_candidates.items(), key=lambda kv: (-kv[1][0], kv[0])
            )[:limit]
        ]

        # 3. Cross-Domain Sparks: strictly outside all active L1 branches
        src_indices = [self.index.id_to_idx[s] for s in valid_sources if s in self.index.id_to_idx]
        cross_items: list[tuple[float, str, str, str, list[str]]] = []
        if src_indices:
            vecs64 = self.index.vectors.astype(np.float64)
            src_mat = vecs64[src_indices]  # (S, D)
            sim_mat = vecs64 @ src_mat.T   # (N, S)
            best_pos = np.argmax(sim_mat, axis=1)
            best_sims = sim_mat[np.arange(len(self.index.node_ids)), best_pos]
            all_also_in: set[str] = set()
            all_dep_links: set[str] = set()
            for s in valid_sources:
                all_also_in.update(self.also_in_map.get(s, ()))
                all_dep_links.update(self.unlocks_map.get(s, ()))
                all_dep_links.update(self.prereqs_map.get(s, ()))

            for idx, nid in enumerate(self.index.node_ids):
                if nid in excluded or _l1_branch(nid) in source_branches:
                    continue
                cos = float(best_sims[idx])
                best_src = valid_sources[int(best_pos[idx])]
                node = self.node_map[nid]
                src_node = self.node_map[best_src]
                bonus = 0.0
                rel = "cross_domain_spark"
                if nid in all_also_in:
                    bonus += 0.08
                    rel = "also_in_cross_domain"
                elif nid in all_dep_links:
                    bonus += 0.10
                    rel = "cross_domain_dependency"
                if node.category != src_node.category:
                    bonus += 0.03
                score = cos + bonus
                if rel == "also_in_cross_domain":
                    reason = f"Cross-domain link from {src_node.name} (cos={cos:.2f})"
                elif rel == "cross_domain_dependency":
                    reason = f"Cross-domain prerequisite/transfer link with {src_node.name} (cos={cos:.2f})"
                else:
                    reason = f"Cross-domain spark from {src_node.name} (cos={cos:.2f})"
                cross_items.append((score, nid, reason, rel, [best_src]))

        cross_items.sort(key=lambda item: (-item[0], item[1]))
        cross_domain_sparks = [
            self._format_item(nid, score=sc, reason=rsn, relation=rel, via=via)
            for sc, nid, rsn, rel, via in cross_items[:limit]
        ]

        # 4. Additive Goal Bridges (when goals are supplied)
        goal_bridges = (
            self.bridge(valid_sources, valid_goals, limit=limit)["bridges"]
            if valid_goals
            else []
        )

        return {
            **self._meta(),
            "source_nodes": valid_sources,
            "goal_nodes": valid_goals,
            "ignored_node_ids": ignored,
            "progression": progression,
            "subspace_siblings": subspace_siblings,
            "cross_domain_sparks": cross_domain_sparks,
            "goal_bridges": goal_bridges,
        }

    def _shortest_dists(
        self,
        starts: Sequence[str],
        adj: Mapping[str, Sequence[str]],
        *,
        max_hops: int = 4,
    ) -> tuple[dict[str, int], dict[str, Optional[str]]]:
        dist: dict[str, int] = {}
        parent: dict[str, Optional[str]] = {}
        q: deque[str] = deque()
        for s in starts:
            if s in self.node_map and s not in dist:
                dist[s] = 0
                parent[s] = None
                q.append(s)
        while q:
            cur = q.popleft()
            d = dist[cur]
            if d >= max_hops:
                continue
            for nxt in adj.get(cur, ()):
                if nxt not in dist:
                    dist[nxt] = d + 1
                    parent[nxt] = cur
                    q.append(nxt)
        return dist, parent

    def bridge(
        self,
        from_node_ids: Sequence[str],
        to_node_ids: Sequence[str],
        *,
        limit: int = 8,
    ) -> dict[str, Any]:
        valid_from = [nid for nid in dict.fromkeys(str(x).strip() for x in from_node_ids) if nid in self.node_map]
        valid_to = [nid for nid in dict.fromkeys(str(x).strip() for x in to_node_ids) if nid in self.node_map]
        if not valid_to or limit <= 0:
            return {**self._meta(), "from_node_ids": valid_from, "to_node_ids": valid_to, "bridges": []}

        from_set = set(valid_from)
        to_set = set(valid_to)
        endpoints = from_set | to_set

        candidates: dict[str, tuple[float, str, str, list[str], int]] = {}

        def _consider(nid: str, score: float, reason: str, rel: str, via: list[str], hops: int) -> None:
            cur = candidates.get(nid)
            if cur is None or score > cur[0]:
                candidates[nid] = (score, reason, rel, via, hops)

        # (a) Directed prerequisite paths up to 4 hops: from -> ... -> mid -> ... -> to
        if valid_from:
            dist_from, _ = self._shortest_dists(valid_from, self.unlocks_map, max_hops=4)
            dist_to, _ = self._shortest_dists(valid_to, self.prereqs_map, max_hops=4)
            for nid, d_f in dist_from.items():
                if nid in endpoints:
                    continue
                d_t = dist_to.get(nid)
                if d_t is None:
                    continue
                total_hops = d_f + d_t
                if total_hops > 4:
                    continue
                cos_f, best_f = self._max_cosine_to_set(nid, valid_from)
                cos_t, best_t = self._max_cosine_to_set(nid, valid_to)
                score = 1.25 - 0.12 * total_hops + 0.15 * max(0.0, cos_f + cos_t)
                via = [x for x in (best_f, best_t) if x]
                _consider(
                    nid,
                    score,
                    f"Stepping stone on {total_hops}-hop dependency path toward {self.node_map[best_t or valid_to[0]].name}",
                    "dependency_bridge",
                    via,
                    total_hops,
                )

        # (b) Unmet prerequisites of target goal nodes
        dist_prereq, _ = self._shortest_dists(valid_to, self.prereqs_map, max_hops=2)
        for nid, d_t in dist_prereq.items():
            if d_t == 0 or nid in endpoints:
                continue
            cos_f, best_f = self._max_cosine_to_set(nid, valid_from) if valid_from else (0.0, None)
            cos_t, best_t = self._max_cosine_to_set(nid, valid_to)
            score = (0.85 if d_t == 1 else 0.65) + 0.25 * max(0.0, cos_f) + 0.10 * max(0.0, cos_t)
            target_name = self.node_map[best_t or valid_to[0]].name
            via = [x for x in (best_f, best_t) if x]
            _consider(
                nid,
                score,
                f"Prerequisite for goal {target_name}",
                "prerequisite_for_goal",
                via,
                d_t,
            )

        # (c) Semantic geometric-mean bridge (works zero-shot even without tag_dependencies)
        if valid_from and self.index.vectors.size > 0:
            from_idx = [self.index.id_to_idx[s] for s in valid_from if s in self.index.id_to_idx]
            to_idx = [self.index.id_to_idx[t] for t in valid_to if t in self.index.id_to_idx]
            if from_idx and to_idx:
                vecs64 = self.index.vectors.astype(np.float64)
                sim_from_mat = vecs64 @ vecs64[from_idx].T
                sim_to_mat = vecs64 @ vecs64[to_idx].T
                best_f_pos = np.argmax(sim_from_mat, axis=1)
                best_t_pos = np.argmax(sim_to_mat, axis=1)
                sim_f = sim_from_mat[np.arange(len(self.index.node_ids)), best_f_pos]
                sim_t = sim_to_mat[np.arange(len(self.index.node_ids)), best_t_pos]

                for idx, nid in enumerate(self.index.node_ids):
                    if nid in endpoints or nid in candidates:
                        continue
                    sf = float(sim_f[idx])
                    st = float(sim_t[idx])
                    if sf <= 0.12 or st <= 0.12:
                        continue
                    geom = math.sqrt(sf * st)
                    src_id = valid_from[int(best_f_pos[idx])]
                    tgt_id = valid_to[int(best_t_pos[idx])]
                    _consider(
                        nid,
                        geom,
                        f"Semantic bridge between {self.node_map[src_id].name} and {self.node_map[tgt_id].name} (geom={geom:.2f})",
                        "semantic_bridge",
                        [src_id, tgt_id],
                        2,
                    )

        # (d) Direct unmet goal targets as fallback when no/few intermediates exist
        for tgt in valid_to:
            if tgt in from_set or tgt in candidates:
                continue
            cos_f, best_f = self._max_cosine_to_set(tgt, valid_from) if valid_from else (0.0, None)
            _consider(
                tgt,
                0.05 + 0.05 * max(0.0, cos_f),
                f"Direct goal target: {self.node_map[tgt].name}",
                "goal_target",
                [best_f] if best_f else [],
                1,
            )

        ordered = sorted(candidates.items(), key=lambda kv: (-kv[1][0], kv[0]))[:limit]
        bridges = [
            self._format_item(nid, score=sc, reason=rsn, relation=rel, via=via, hops=hops)
            for nid, (sc, rsn, rel, via, hops) in ordered
        ]
        return {
            **self._meta(),
            "from_node_ids": valid_from,
            "to_node_ids": valid_to,
            "bridges": bridges,
        }


def load_compass_benchmark(path: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_COMPASS_BENCHMARK_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Compass benchmark must be a JSON object: {target}")
    return data


def evaluate_compass_benchmark(
    engine: CompassEngine,
    benchmark_data: Mapping[str, Any],
    *,
    default_top_k: int = 10,
) -> dict[str, Any]:
    """Evaluate Compass across ``search``, ``similar``, ``explore``, and ``bridge`` cases."""
    cases = list(benchmark_data.get("cases") or [])
    results: list[dict[str, Any]] = []
    by_kind: dict[str, dict[str, Any]] = {}
    passed_cases = 0
    mrr_sum = 0.0

    for idx, case in enumerate(cases):
        case_id = str(case.get("id") or f"case-{idx}")
        kind = str(case.get("kind") or "search").strip()
        top_k = int(case.get("top_k") or default_top_k)
        expected = [str(x) for x in (case.get("expected_any") or [])]
        expected_set = set(expected)

        ranked_ids: list[str] = []
        if kind == "search":
            res = engine.search(str(case.get("query") or ""), limit=top_k, category=case.get("category"))
            ranked_ids = [item["node_id"] for item in res["results"]]
        elif kind == "similar":
            res = engine.similar(
                str(case["node_id"]),
                limit=top_k,
                cross_branch_only=bool(case.get("cross_branch_only", False)),
            )
            ranked_ids = [item["node_id"] for item in res["results"]]
        elif kind in {"progression", "subspace_siblings", "cross_domain_sparks"}:
            res = engine.explore(
                list(case.get("completed_node_ids") or []),
                goal_node_ids=list(case.get("goal_node_ids") or []),
                limit=top_k,
            )
            ranked_ids = [item["node_id"] for item in res[kind]]
        elif kind == "goal_bridge":
            res = engine.bridge(
                list(case.get("completed_node_ids") or []),
                list(case.get("goal_node_ids") or []),
                limit=top_k,
            )
            ranked_ids = [item["node_id"] for item in res["bridges"]]
        else:
            raise ValueError(f"Unsupported Compass benchmark case kind {kind!r} in {case_id!r}.")

        hit_rank: Optional[int] = None
        for pos, nid in enumerate(ranked_ids, start=1):
            if nid in expected_set:
                hit_rank = pos
                break
        passed = hit_rank is not None
        rr = (1.0 / hit_rank) if hit_rank is not None else 0.0
        if passed:
            passed_cases += 1
        mrr_sum += rr

        bucket = by_kind.setdefault(kind, {"total": 0, "passed": 0, "mrr_sum": 0.0})
        bucket["total"] += 1
        if passed:
            bucket["passed"] += 1
        bucket["mrr_sum"] += rr

        results.append(
            {
                "id": case_id,
                "kind": kind,
                "passed": passed,
                "hit_rank": hit_rank,
                "reciprocal_rank": round(rr, 4),
                "top_results": ranked_ids[:5],
                "expected_any": expected,
            }
        )

    total = len(cases)
    kind_summary = {
        k: {
            "total": v["total"],
            "passed": v["passed"],
            "hit_rate": round(v["passed"] / v["total"], 4) if v["total"] else 0.0,
            "mrr": round(v["mrr_sum"] / v["total"], 4) if v["total"] else 0.0,
        }
        for k, v in sorted(by_kind.items())
    }
    return {
        "tree_id": engine.index.tree_id,
        "content_hash": engine.index.content_hash,
        "backend": engine.index.backend,
        "total_cases": total,
        "passed_cases": passed_cases,
        "failed_cases": total - passed_cases,
        "hit_rate": round(passed_cases / total, 4) if total else 0.0,
        "mrr": round(mrr_sum / total, 4) if total else 0.0,
        "by_kind": kind_summary,
        "results": results,
    }

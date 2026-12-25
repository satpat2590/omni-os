"""Dynamic kNN personal episodic memory for zero-retrain classification adaptation.

Stores owner-verified and corrected task examples (in-memory, JSONL, or loaded from
Postgres ``classification_feedback``), validates and remaps node IDs across Soul Tree
revisions, and computes distance-weighted kNN multi-label probabilities plus nearest
exemplars for System-2 retrieval-augmented in-context learning (RA-ICL).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

import numpy as np

from utils.router import HISTORY_ONLY_KINDS

from .base import SoulTreeView, slugify


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def format_input_text(title: str, description: str = "") -> str:
    """Build canonical input text from arbitrary short text (tasks, exam questions, etc.)."""
    t = (title or "").strip()
    d = (description or "").strip()
    if t and d:
        return f"{t}. {d}"
    return t or d


@runtime_checkable
class TextEncoder(Protocol):
    """Pluggable encoder producing L2-normalized dense embeddings ``(N, D)``."""

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        ...


@lru_cache(maxsize=1 << 16)
def _feature_value(feature: str) -> int:
    return int.from_bytes(hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest(), "little")


class HashingTextEncoder:
    """Zero-dependency deterministic feature-hashing encoder (word + char n-grams).

    Provides fast (<1ms), reproducible L2-normalized embeddings on CPU when no neural
    ONNX/PyTorch encoder is configured, and serves as a deterministic baseline for tests.
    """

    def __init__(self, dim: int = 384, *, char_ngram_range: tuple[int, int] = (3, 5)) -> None:
        if dim < 16:
            raise ValueError("dim must be >= 16")
        self.dim = int(dim)
        self.char_ngram_range = char_ngram_range

    def _hash_feature(self, feature: str) -> tuple[int, float]:
        val = _feature_value(feature)
        idx = val % self.dim
        sign = 1.0 if ((val >> 63) & 1) == 0 else -1.0
        return idx, sign

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        matrix = np.zeros((len(texts), self.dim), dtype=np.float32)
        lo, hi = self.char_ngram_range
        for row_idx, raw in enumerate(texts):
            text = (raw or "").casefold().strip()
            if not text:
                continue
            tokens = re.findall(r"[^\W_]+", text)
            for tok in tokens:
                idx, sign = self._hash_feature(f"w:{tok}")
                matrix[row_idx, idx] += sign * 1.4
            for i in range(len(tokens) - 1):
                idx, sign = self._hash_feature(f"bg:{tokens[i]}_{tokens[i + 1]}")
                matrix[row_idx, idx] += sign * 1.1
            compact = f" {text} "
            for n in range(lo, hi + 1):
                if len(compact) < n:
                    continue
                for i in range(len(compact) - n + 1):
                    idx, sign = self._hash_feature(f"c{n}:{compact[i : i + n]}")
                    matrix[row_idx, idx] += sign * 0.35
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        return matrix / np.maximum(norms, 1e-12)


@dataclass(frozen=True)
class MemoryEntry:
    """One verified or owner-corrected classification example."""

    entry_id: str
    title: str
    description: str = ""
    node_ids: tuple[str, ...] = ()
    paths: tuple[tuple[str, tuple[str, ...]], ...] = ()
    kind: str = "correction"  # correction | confirmation | manual | category
    expect_abstain: bool = False
    created_at: str = field(default_factory=_utc_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return format_input_text(self.title, self.description)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "title": self.title,
            "description": self.description,
            "node_ids": list(self.node_ids),
            "paths": [{"category": c, "path": list(p)} for c, p in self.paths],
            "kind": self.kind,
            "expect_abstain": self.expect_abstain,
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MemoryEntry":
        raw_paths: list[tuple[str, tuple[str, ...]]] = []
        for item in data.get("paths") or []:
            if isinstance(item, Mapping) and item.get("path"):
                cat = str(item.get("category") or "").strip().lower()
                path = tuple(str(seg) for seg in item["path"] if str(seg).strip())
                if cat and path:
                    raw_paths.append((cat, path))
        raw_ids = tuple(str(nid).strip() for nid in (data.get("node_ids") or ()) if str(nid).strip())
        return cls(
            entry_id=str(data.get("entry_id") or ""),
            title=str(data.get("title") or ""),
            description=str(data.get("description") or ""),
            node_ids=raw_ids,
            paths=tuple(raw_paths),
            kind=str(data.get("kind") or "correction"),
            expect_abstain=bool(data.get("expect_abstain", False)),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass(frozen=True)
class MemoryMatch:
    """One retrieved neighbor from Dynamic kNN personal memory."""

    entry: MemoryEntry
    similarity: float
    weight: float
    node_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry.entry_id,
            "title": self.entry.title,
            "description": self.entry.description,
            "node_ids": list(self.node_ids),
            "expect_abstain": self.entry.expect_abstain,
            "kind": self.entry.kind,
            "similarity": round(float(self.similarity), 4),
            "weight": round(float(self.weight), 4),
        }


@dataclass(frozen=True)
class KNNQueryResult:
    """Output of a Dynamic kNN personal memory query."""

    knn_probs: dict[str, float]
    abstain_prob: float
    top_similarity: float
    nearest_examples: list[MemoryMatch]
    total_indexed: int


def resolve_entry_node_ids(
    entry: MemoryEntry,
    tree: SoulTreeView,
    *,
    tag_remap: Mapping[str, str] | None = None,
) -> tuple[tuple[str, ...], int, int]:
    """Validate and remap an entry's node IDs against ``tree``.

    Returns ``(valid_node_ids, remapped_count, dropped_count)``.
    """
    remap = tag_remap or {}
    resolved: list[str] = []
    seen: set[str] = set()
    remapped = 0
    dropped = 0

    for raw_id in entry.node_ids:
        candidate = raw_id
        if candidate in remap:
            candidate = remap[candidate]
            remapped += 1
        if tree.get_node(candidate) is not None:
            if candidate not in seen:
                seen.add(candidate)
                resolved.append(candidate)
        else:
            dropped += 1

    # Also resolve (category, path) pairs (for example rows loaded from Postgres corrected_paths).
    for cat, path in entry.paths:
        node = tree.find_by_path(cat, path)
        if node is None:
            # If a path was renamed in a newer Soul Tree, check tag_remap against the
            # canonical slugified node ID (and raw slash-joined path) before dropping.
            slug_id = "/".join([cat, *(slugify(seg) for seg in path)])
            raw_path_id = "/".join([cat, *path])
            target_id = remap.get(slug_id) or remap.get(raw_path_id)
            if target_id and tree.get_node(target_id) is not None:
                remapped += 1
                if target_id not in seen:
                    seen.add(target_id)
                    resolved.append(target_id)
            else:
                dropped += 1
            continue
        nid = remap.get(node.id, node.id)
        if nid != node.id:
            remapped += 1
        if tree.get_node(nid) is not None and nid not in seen:
            seen.add(nid)
            resolved.append(nid)

    return tuple(resolved), remapped, dropped


class FeedbackMemoryStore:
    """In-memory, JSONL, and Postgres-backed store for owner-verified classification examples."""

    def __init__(
        self,
        entries: Sequence[MemoryEntry] = (),
        *,
        jsonl_path: str | Path | None = None,
        tag_remap: Mapping[str, str] | None = None,
    ) -> None:
        self._entries: list[MemoryEntry] = list(entries)
        self.jsonl_path: Path | None = Path(jsonl_path) if jsonl_path else None
        self.tag_remap: dict[str, str] = dict(tag_remap or {})
        if self.jsonl_path is not None and self.jsonl_path.is_file() and not self._entries:
            self.load_jsonl(self.jsonl_path)

    @property
    def entries(self) -> tuple[MemoryEntry, ...]:
        return tuple(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def add(self, entry: MemoryEntry, *, persist: bool = True) -> MemoryEntry:
        """Append a verified example in memory and optionally append to JSONL."""
        if not entry.entry_id:
            entry = MemoryEntry(
                entry_id=f"mem-{len(self._entries) + 1:05d}",
                title=entry.title,
                description=entry.description,
                node_ids=entry.node_ids,
                paths=entry.paths,
                kind=entry.kind,
                expect_abstain=entry.expect_abstain,
                created_at=entry.created_at,
                metadata=entry.metadata,
            )
        self._entries.append(entry)
        if persist and self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
        return entry

    def add_correction(
        self,
        title: str,
        *,
        description: str = "",
        node_ids: Sequence[str] = (),
        paths: Sequence[tuple[str, Sequence[str]]] = (),
        kind: str = "correction",
        expect_abstain: bool = False,
        entry_id: str = "",
        metadata: Mapping[str, Any] | None = None,
        persist: bool = True,
    ) -> MemoryEntry:
        """Convenience helper to record an owner correction or confirmation."""
        norm_paths = tuple(
            (str(cat).strip().lower(), tuple(str(seg) for seg in path if str(seg).strip()))
            for cat, path in paths
            if path
        )
        entry = MemoryEntry(
            entry_id=entry_id or f"mem-{len(self._entries) + 1:05d}",
            title=str(title),
            description=str(description or ""),
            node_ids=tuple(str(nid).strip() for nid in node_ids if str(nid).strip()),
            paths=norm_paths,
            kind=kind,
            expect_abstain=bool(expect_abstain),
            metadata=dict(metadata or {}),
        )
        return self.add(entry, persist=persist)

    def load_jsonl(self, path: str | Path | None = None) -> int:
        """Load entries from a JSONL file, returning the number of rows added."""
        target = Path(path) if path is not None else self.jsonl_path
        if target is None or not target.is_file():
            return 0
        count = 0
        for line in target.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                self._entries.append(MemoryEntry.from_dict(parsed))
                count += 1
        return count

    def save_jsonl(self, path: str | Path | None = None) -> Path:
        """Write all in-memory entries to a JSONL file."""
        target = Path(path) if path is not None else self.jsonl_path
        if target is None:
            raise ValueError("Provide a path or configure jsonl_path on FeedbackMemoryStore.")
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(e.to_dict(), ensure_ascii=False) for e in self._entries]
        target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return target

    def load_from_postgres(
        self,
        db_or_query: Any,
        *,
        tree: SoulTreeView | None = None,
        limit: int = 2000,
    ) -> int:
        """Load verified feedback rows from Atma's ``classification_feedback`` table.

        ``db_or_query`` may be Atma's ``db`` object (exposing ``.query(sql, params)``) or a
        callable ``(sql, params) -> list[dict]``.
        """
        sql = (
            "SELECT cf.id, cf.task_id, cf.kind, cf.corrected_category, cf.corrected_paths, "
            "cf.created_at, t.title, COALESCE(t.description, '') AS description "
            "FROM public.classification_feedback cf "
            "JOIN public.tasks t ON t.id = cf.task_id "
            "ORDER BY cf.created_at DESC, cf.id DESC "
            "LIMIT %s"
        )
        query_fn: Callable[..., Any] = (
            db_or_query.query if hasattr(db_or_query, "query") else db_or_query
        )
        rows = query_fn(sql, (int(limit),))
        added = 0
        seen_task_ids: set[int] = set()
        for row in rows or ():
            task_id = row.get("task_id")
            # Keep only the latest feedback row per task_id so newer corrections supersede older ones.
            if task_id is not None and task_id in seen_task_ids:
                continue
            if task_id is not None:
                seen_task_ids.add(task_id)
            if row.get("kind") in HISTORY_ONLY_KINDS:
                continue

            title = str(row.get("title") or "").strip()
            if not title:
                continue
            description = str(row.get("description") or "").strip()
            raw_paths = row.get("corrected_paths") or []
            if isinstance(raw_paths, str):
                try:
                    raw_paths = json.loads(raw_paths)
                except json.JSONDecodeError:
                    raw_paths = []

            parsed_paths: list[tuple[str, tuple[str, ...]]] = []
            node_ids: list[str] = []
            default_cat = str(row.get("corrected_category") or "").strip().lower()
            for item in raw_paths:
                if isinstance(item, Mapping):
                    cat = str(item.get("category") or default_cat).strip().lower()
                    path_list = item.get("path") or []
                    if isinstance(path_list, list) and path_list and cat:
                        path_t = tuple(str(seg) for seg in path_list if str(seg).strip())
                        parsed_paths.append((cat, path_t))
                        if tree is not None:
                            node = tree.find_by_path(cat, path_t)
                            if node is not None:
                                node_ids.append(node.id)
                elif isinstance(item, list) and item and default_cat:
                    path_t = tuple(str(seg) for seg in item if str(seg).strip())
                    parsed_paths.append((default_cat, path_t))
                    if tree is not None:
                        node = tree.find_by_path(default_cat, path_t)
                        if node is not None:
                            node_ids.append(node.id)

            created_at = row.get("created_at")
            created_str = (
                created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at or "")
            )
            entry = MemoryEntry(
                entry_id=f"pg-fb-{row.get('id', added + 1)}",
                title=title,
                description=description,
                node_ids=tuple(dict.fromkeys(node_ids)),
                paths=tuple(parsed_paths),
                kind=str(row.get("kind") or "correction"),
                # An errand is "never tag this to the tree", the same as an abstention for routing.
                expect_abstain=(default_cat in ("unclassified", "errand") and not parsed_paths),
                created_at=created_str or _utc_now_iso(),
                metadata={"task_id": task_id, "source": "postgres"},
            )
            self._entries.append(entry)
            added += 1
        return added

    def validated_entries(
        self,
        tree: SoulTreeView,
        *,
        tag_remap: Mapping[str, str] | None = None,
    ) -> tuple[list[tuple[MemoryEntry, tuple[str, ...]]], dict[str, int]]:
        """Filter and remap stored entries against ``tree``, skipping deprecated tags cleanly."""
        merged_remap = dict(self.tag_remap)
        if tag_remap:
            merged_remap.update(tag_remap)

        valid: list[tuple[MemoryEntry, tuple[str, ...]]] = []
        stats = {"kept": 0, "remapped": 0, "skipped_deprecated": 0}
        for entry in self._entries:
            if entry.expect_abstain:
                valid.append((entry, ()))
                stats["kept"] += 1
                continue
            resolved_ids, remapped, dropped = resolve_entry_node_ids(
                entry, tree, tag_remap=merged_remap
            )
            stats["remapped"] += remapped
            if resolved_ids:
                valid.append((entry, resolved_ids))
                stats["kept"] += 1
            elif dropped > 0 or not entry.expect_abstain:
                stats["skipped_deprecated"] += 1
        return valid, stats


class DynamicKNNMemory:
    """Fast (<5ms) cosine-similarity kNN episodic memory over verified user examples.

    Supports instant updates without model weight retraining and returns both calibrated
    multi-label neighbor probabilities and nearest verified exemplars for System-2 RA-ICL.
    """

    def __init__(
        self,
        store: FeedbackMemoryStore | None = None,
        *,
        encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray] | None = None,
        k: int = 5,
        temperature: float = 0.08,
        min_similarity: float = 0.35,
    ) -> None:
        self.store = store if store is not None else FeedbackMemoryStore()
        self._encoder = encoder if encoder is not None else HashingTextEncoder()
        self.k = max(1, int(k))
        self.temperature = max(1e-4, float(temperature))
        self.min_similarity = float(min_similarity)
        self._vector_cache: dict[str, np.ndarray] = {}

    def _encode_texts(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        if hasattr(self._encoder, "encode") and callable(self._encoder.encode):
            vecs = np.asarray(self._encoder.encode(texts), dtype=np.float32)
        else:
            vecs = np.asarray(self._encoder(texts), dtype=np.float32)  # type: ignore[operator]
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.maximum(norms, 1e-12)

    def _ensure_cached(self, texts: Sequence[str]) -> np.ndarray:
        missing = [t for t in dict.fromkeys(texts) if t not in self._vector_cache]
        if missing:
            encoded = self._encode_texts(missing)
            for text, vec in zip(missing, encoded):
                self._vector_cache[text] = vec
        return np.stack([self._vector_cache[t] for t in texts], axis=0)

    def add_correction(
        self,
        title: str,
        *,
        description: str = "",
        node_ids: Sequence[str] = (),
        paths: Sequence[tuple[str, Sequence[str]]] = (),
        kind: str = "correction",
        expect_abstain: bool = False,
        persist: bool = True,
    ) -> MemoryEntry:
        """Immediately record and embed a new user correction with zero weight retraining."""
        entry = self.store.add_correction(
            title=title,
            description=description,
            node_ids=node_ids,
            paths=paths,
            kind=kind,
            expect_abstain=expect_abstain,
            persist=persist,
        )
        if entry.text:
            self._ensure_cached([entry.text])
        return entry

    def query(
        self,
        title: str,
        description: str = "",
        *,
        tree: SoulTreeView | None = None,
        k: int | None = None,
        temperature: float | None = None,
        min_similarity: float | None = None,
        tag_remap: Mapping[str, str] | None = None,
    ) -> KNNQueryResult:
        """Query verified memory for distance-weighted multi-label probabilities and exemplars."""
        query_text = format_input_text(title, description)
        if not query_text or len(self.store) == 0:
            return KNNQueryResult(
                knn_probs={},
                abstain_prob=0.0,
                top_similarity=0.0,
                nearest_examples=[],
                total_indexed=0,
            )

        if tree is not None:
            valid_items, _ = self.store.validated_entries(tree, tag_remap=tag_remap)
        else:
            valid_items = [(e, e.node_ids) for e in self.store.entries if e.node_ids or e.expect_abstain]

        valid_items = [(e, nids) for e, nids in valid_items if e.text]
        if not valid_items:
            return KNNQueryResult(
                knn_probs={},
                abstain_prob=0.0,
                top_similarity=0.0,
                nearest_examples=[],
                total_indexed=0,
            )

        texts = [e.text for e, _ in valid_items]
        matrix = self._ensure_cached(texts)
        q_vec = self._encode_texts([query_text])[0]
        sims = matrix @ q_vec  # (N,) cosine similarities in [-1, 1]

        top_k = max(1, int(k if k is not None else self.k))
        temp = max(1e-4, float(temperature if temperature is not None else self.temperature))
        min_sim = float(min_similarity if min_similarity is not None else self.min_similarity)

        order = np.argsort(-sims)
        top_similarity = float(max(0.0, sims[order[0]])) if len(order) else 0.0

        selected_indices = [int(i) for i in order[:top_k] if float(sims[i]) >= min_sim]
        if not selected_indices:
            return KNNQueryResult(
                knn_probs={},
                abstain_prob=0.0,
                top_similarity=top_similarity,
                nearest_examples=[],
                total_indexed=len(valid_items),
            )

        sel_sims = np.asarray([float(sims[i]) for i in selected_indices], dtype=np.float64)
        # Numerically stable temperature-scaled softmax over top-k neighbor similarities.
        scaled = (sel_sims - sel_sims.max()) / temp
        exp_w = np.exp(scaled)
        weights = exp_w / np.maximum(exp_w.sum(), 1e-12)

        # Also dampen probabilities smoothly by neighbor similarity so a weak 0.36 match
        # never produces a 1.0 probability just because it was the lone neighbor above threshold.
        knn_probs: dict[str, float] = {}
        abstain_prob = 0.0
        matches: list[MemoryMatch] = []
        for idx, sim, w in zip(selected_indices, sel_sims, weights):
            entry, nids = valid_items[idx]
            sim_clamped = max(0.0, min(1.0, float(sim)))
            contribution = float(w) * sim_clamped
            if entry.expect_abstain:
                abstain_prob += contribution
            else:
                for nid in nids:
                    knn_probs[nid] = knn_probs.get(nid, 0.0) + contribution
            matches.append(
                MemoryMatch(
                    entry=entry,
                    similarity=sim_clamped,
                    weight=float(w),
                    node_ids=nids,
                )
            )

        # Clamp all probabilities to [0, 1].
        knn_probs = {nid: round(max(0.0, min(1.0, p)), 6) for nid, p in knn_probs.items()}
        abstain_prob = round(max(0.0, min(1.0, abstain_prob)), 6)
        return KNNQueryResult(
            knn_probs=knn_probs,
            abstain_prob=abstain_prob,
            top_similarity=round(top_similarity, 6),
            nearest_examples=matches,
            total_indexed=len(valid_items),
        )

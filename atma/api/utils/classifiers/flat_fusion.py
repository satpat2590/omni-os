"""Flat fusion: score every Soul Tree node at once, and ask a decision model only about close calls.

A staged search keeps the best few top-level areas and ranks inside them. With
about 60 areas and 1,000 nodes the right area is often not among them, and nothing later can bring it
back. Scoring 1,000 nodes is one small matrix product, so this backend prunes nothing. A node's score adds:

* how close the task is to the node's description, and to its closest examples or includes
  (70% the closest, 30% the next, so one stray example counts for less);
* a light keyword score (BM25), for names an encoder does not know.

The confidence is a logistic fit on the ``dev_cal`` benchmark split; refit it with
``scripts/fit_flat_fusion.py`` after a large tree change.

A decision model (``decider.py``) is optional. Measured on ``dev_cal``, a small local model settles close
calls better than the scores do and gets clear cases wrong more often, so it is asked only when the two best
unrelated nodes are nearly tied. If it is not configured, slow or down, the scores decide.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np

from .backends import detect_abstention_signal, is_quitting_goal, quitting_object
from .base import ClassificationResult, DrillStep, SoulTreeView, TreeNode, register_classifier
from .flat_discriminative import ONNXTextEncoder
from .memory import HashingTextEncoder

METHOD = "flat_fusion"
INDEX_VERSION = 1
_WORD_RE = re.compile(r"[a-z0-9]+")
# Said by a node that is itself about ending or cutting down on something.
_ABOUT_QUITTING_RE = re.compile(r"\b(?:quit|quitting|stop(?![\s-]motion)|stopping|sober|sobriety|cut(?:ting)? (?:back|down|out))\b", re.I)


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
            h.update((encoder.nlp_dir / "tokenizer.json").read_bytes())  # it changes the vectors too
            return f"onnx:{h.hexdigest()[:16]}"
        except OSError:
            return f"onnx:{encoder.nlp_dir}"
    if isinstance(encoder, HashingTextEncoder):
        return f"hashing:d={encoder.dim}:ng={encoder.char_ngram_range[0]}-{encoder.char_ngram_range[1]}"
    mod = getattr(type(encoder), "__module__", "")
    qual = getattr(type(encoder), "__qualname__", type(encoder).__name__)
    return f"custom:{mod}.{qual}"


def _prune_vector_cache(cache_dir: Path, name: str, keep: Path, max_entries: int) -> None:
    """Remove stale ``{name}-<24 hex>.npy`` files beyond ``max_entries`` most recently used.

    POSIX unlinks keep open file descriptors valid for concurrent readers, and any reader
    that misses an unlinked file re-encodes it.
    """
    if max_entries < 1:
        return
    pattern = re.compile(rf"^{re.escape(name)}-[0-9a-f]{{24}}\.npy$")
    others: list[tuple[int, str, Path]] = []
    try:
        entries = list(cache_dir.iterdir())
    except OSError:
        return
    for candidate in entries:
        if candidate == keep or not pattern.match(candidate.name):
            continue
        try:
            st = candidate.stat()
        except OSError:
            continue
        others.append((st.st_mtime_ns, candidate.name, candidate))
    others.sort(reverse=True)
    for _, _, stale in others[max(0, max_entries - 1):]:
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            pass


def cached_vectors(name: str, texts: Sequence[str], encoder: Any, cache_dir: str | Path | None,
                   normalize: Callable[[Any], np.ndarray], *, max_entries: int = 4) -> np.ndarray:
    """``normalize(encoder.encode(texts))``, kept in ``cache_dir`` for the next process.

    The file is keyed by the encoder and the exact texts, so a changed tree or model is encoded again.
    Stale files for the same prefix beyond ``max_entries`` are pruned after a write.
    """
    path = None
    if cache_dir:
        digest = hashlib.sha256("\x00".join([str(INDEX_VERSION), compute_encoder_id(encoder), *texts]).encode())
        path = Path(cache_dir) / f"{name}-{digest.hexdigest()[:24]}.npy"
        try:
            cached = np.load(path, allow_pickle=False)
            if cached.shape[0] == len(texts):
                try:
                    os.utime(path, None)
                except OSError:
                    pass
                return cached
        except (OSError, ValueError, EOFError, zipfile.BadZipFile):  # missing or damaged: encode again and replace it
            pass
    vectors = normalize(encoder.encode(list(texts)))
    if path is not None:
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "wb") as handle:
                np.save(handle, vectors)
            os.replace(tmp, path)
            _prune_vector_cache(path.parent, name, path, max_entries)
        except OSError:  # a read-only or full cache only costs time
            if tmp:
                Path(tmp).unlink(missing_ok=True)
    return vectors


@dataclass(frozen=True)
class FusionPolicy:
    keyword_weight: float = 0.2
    # Logistic confidence: bias + score * top + gap * (top - best unrelated node).
    bias: float = -3.258
    score: float = 5.432
    gap: float = 9.204
    # Below this the result is a suggestion, not an answer.
    answer_threshold: float = 0.5
    # Ask the decision model when the gap is under this.
    close_gap: float = 0.05
    decider_candidates: int = 8
    # Confidence of an answer the decision model picked, by whether the scores ranked it first.
    decider_agrees: float = 0.85
    decider_differs: float = 0.56
    memory_min_similarity: float = 0.9


# Fitted by scripts/fit_flat_fusion.py: with the neural encoder, and with none installed
# (hashed words, which carry less meaning, so keywords count for more).
DEFAULT_POLICY = FusionPolicy()
HASHING_POLICY = FusionPolicy(keyword_weight=1.0, bias=-4.865, score=4.62, gap=3.553)


def _words(text: str) -> list[str]:
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in _WORD_RE.findall(text.lower())]


def _unit(rows: Any) -> np.ndarray:
    matrix = np.asarray(rows, dtype=np.float32)
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)


def related(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _find_phrase_span(title_words: str, phrase: str) -> tuple[int, int] | None:
    if len(phrase) < 4:
        return None
    match = re.search(rf"\b{re.escape(phrase)}\b", title_words)
    return match.span() if match else None


def _disjoint_spans(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[1] <= b[0] or b[1] <= a[0]


def about_quitting(node: TreeNode) -> bool:
    return bool(_ABOUT_QUITTING_RE.search(" . ".join((node.name, node.description, *node.includes))))


def _has_encoder(nlp_dir: str | Path | None) -> bool:
    return bool(nlp_dir) and all((Path(nlp_dir) / name).is_file() for name in ("encoder.onnx", "tokenizer.json"))


class FlatIndex:
    """Vectors and keyword weights for every node of one tree."""

    def __init__(self, tree: SoulTreeView, encoder: Any, cache_dir: str | Path | None = None) -> None:
        self.nodes: list[TreeNode] = sorted(tree.nodes, key=lambda n: n.id)
        docs = [f"{' > '.join(n.path)}: {n.description} {n.outcome}" for n in self.nodes]
        lines = [(i, text) for i, n in enumerate(self.nodes) for text in (*n.examples, *n.includes)]
        texts = docs + [text for _, text in lines]
        vectors = cached_vectors("flat", texts, encoder, cache_dir, _unit)
        self.docs, self.lines = vectors[: len(docs)], vectors[len(docs):]
        # Lines are grouped by node, so each node's lines are one slice.
        counts = Counter(i for i, _ in lines)
        self.width = max(counts.values(), default=1)
        self.slot = np.full((len(self.nodes), self.width), -1, dtype=np.int64)
        filled: Counter[int] = Counter()
        for row, (i, _) in enumerate(lines):
            self.slot[i, filled[i]] = row
            filled[i] += 1
        self._keywords()
        self.children: dict[str, list[TreeNode]] = {}
        self.leaf_phrase: dict[str, str] = {}
        for node in self.nodes:
            self.leaf_phrase[node.id] = " ".join(_words(node.name))
            if node.parent:
                self.children.setdefault(node.parent, []).append(node)

    def _keywords(self) -> None:
        bags = [Counter(_words(" ".join((*n.path, n.description, *n.includes, *n.examples)))) for n in self.nodes]
        lengths = np.array([sum(b.values()) for b in bags], dtype=np.float32)
        mean = float(lengths.mean()) if len(lengths) else 1.0
        found: dict[str, list[tuple[int, int]]] = {}
        for i, bag in enumerate(bags):
            for word, count in bag.items():
                found.setdefault(word, []).append((i, count))
        self.postings: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for word, hits in found.items():
            rows = np.array([i for i, _ in hits])
            tf = np.array([c for _, c in hits], dtype=np.float32)
            idf = math.log(1 + (len(bags) - len(hits) + 0.5) / (len(hits) + 0.5))
            self.postings[word] = (rows, idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * lengths[rows] / mean)))

    def scores(self, vector: np.ndarray, text: str, keyword_weight: float) -> np.ndarray:
        by_line = np.append(self.lines @ vector, -np.inf)  # slot -1 reads the padding
        best = -np.sort(-by_line[self.slot], axis=1)[:, :2]
        second = np.where(np.isfinite(best[:, -1]), best[:, -1], best[:, 0])
        closest = np.where(np.isfinite(best[:, 0]), 0.7 * best[:, 0] + 0.3 * second, 0.0)
        keywords = np.zeros(len(self.nodes), dtype=np.float32)
        for word in set(_words(text)):
            if word in self.postings:
                rows, weights = self.postings[word]
                keywords[rows] += weights
        return 0.5 * (self.docs @ vector) + 0.5 * closest + keyword_weight * keywords / (keywords.max() + 4.0)


class FlatFusionClassifier:
    name = METHOD

    def __init__(
        self,
        *,
        nlp_dir: str | Path | None = None,
        cache_dir: str | Path | None = None,
        encoder: Any = None,
        policy: FusionPolicy | None = None,
        memory: Any = None,
        decider: Any = None,
    ) -> None:
        self.encoder = encoder or (ONNXTextEncoder(nlp_dir) if _has_encoder(nlp_dir) else HashingTextEncoder())
        self.cache_dir = cache_dir
        self.policy = policy or (HASHING_POLICY if isinstance(self.encoder, HashingTextEncoder) else DEFAULT_POLICY)
        self.memory = memory
        self.decider = decider
        self._index: tuple[SoulTreeView, FlatIndex] | None = None

    def index(self, tree: SoulTreeView) -> FlatIndex:
        if self._index is None or self._index[0] is not tree:
            self._index = (tree, FlatIndex(tree, self.encoder, self.cache_dir))
        return self._index[1]

    def confidence(self, top: float, gap: float) -> float:
        p = self.policy
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, p.bias + p.score * top + p.gap * gap))))

    def rank(self, title: str, description: str, tree: SoulTreeView, hint: str | None = None,
             ) -> tuple[list[tuple[TreeNode, float]], float]:
        """The best 20 nodes with their scores, and the lead of the first over the best unrelated one."""
        index = self.index(tree)
        text = f"{title}. {description}" if description else title
        scores = index.scores(_unit(self.encoder.encode([text]))[0], text, self.policy.keyword_weight)
        order = [i for i in np.argsort(-scores, kind="stable") if hint is None or index.nodes[i].category == hint]
        ranked = [(index.nodes[i], float(scores[i])) for i in order[:20]]
        if not ranked:
            return [], 0.0
        top = ranked[0]
        rival = next((s for n, s in ranked[1:] if not related(n.id, top[0].id)), None)
        return ranked, top[1] - (rival if rival is not None else ranked[-1][1])

    def _sibling_parent_backoff(
        self,
        title: str,
        ranked: list[tuple[TreeNode, float]],
        tree: SoulTreeView,
        index: FlatIndex,
    ) -> tuple[TreeNode, float, float] | None:
        """Back off to a shared parent when a task spans two competing siblings."""
        best, top = ranked[0]
        if not best.parent or top <= 0:
            return None
        parent = tree.get_node(best.parent)
        if parent is None:
            return None
        scores = {n.id: s for n, s in ranked}
        partner_score: float | None = None

        # Case 1: Title explicitly names two disjoint sibling leaf phrases (e.g. "hiragana and katakana",
        # "combinatorics and graph theory") while ignoring substring compounds ("linear algebra" vs "algebra").
        title_words = " ".join(_words(title))
        best_span = _find_phrase_span(title_words, index.leaf_phrase.get(best.id, ""))
        if best_span is not None:
            for sib in index.children.get(parent.id, ()):
                if sib.id == best.id:
                    continue
                sib_span = _find_phrase_span(title_words, index.leaf_phrase.get(sib.id, ""))
                if sib_span is not None and _disjoint_spans(best_span, sib_span):
                    sib_score = scores.get(sib.id, 0.0)
                    if sib_score >= 0.72 * top:
                        partner_score = sib_score
                        break

        # Case 2: Two siblings of the same parent are essentially tied at the top and the parent
        # itself scores right behind them.
        if partner_score is None:
            top_sibling = next(((n, s) for n, s in ranked[1:] if n.parent == parent.id and n.id != best.id), None)
            parent_score = scores.get(parent.id)
            if (top_sibling is not None and parent_score is not None
                    and (top - top_sibling[1]) <= 0.015
                    and parent_score >= top - 0.04):
                partner_score = top_sibling[1]

        if partner_score is None:
            return None
        rival_outside = next((s for n, s in ranked if not related(n.id, parent.id)), ranked[-1][1])
        p_score = max(scores.get(parent.id, 0.0), 0.5 * (top + partner_score))
        p_gap = max(0.0, p_score - rival_outside)
        return parent, p_score, p_gap

    def classify(self, title: str, description: str = "", hint: str | None = None,
                 tree: SoulTreeView | None = None, **_: Any) -> ClassificationResult:
        tree = tree or SoulTreeView.load_default()
        title, description = (title or "").strip(), (description or "").strip()
        reason = "empty_title" if not title else detect_abstention_signal(title, description, allow_quitting=True)
        if reason:
            return self._result(tree, None, 0.0, "needs_context", {}, reason)

        remembered = self._remembered(title, description, tree, hint)
        if remembered is not None:
            return remembered
        exact = tree.exact_activity_match(title, hint)
        if exact is not None:
            return self._result(tree, exact, 0.98, f"{METHOD}:example", {exact.id: 0.98}, None)

        ranked, gap = self.rank(title, description, tree, hint)
        if not ranked:
            return self._result(tree, None, 0.0, "needs_context", {}, "no_candidates")
        best, top = ranked[0]
        if self.confidence(top, gap) >= self.policy.answer_threshold:
            backed = self._sibling_parent_backoff(title, ranked, tree, self.index(tree))
            if backed is not None:
                best, top, gap = backed
        # The trace carries confidences, not raw scores: suggestions are filtered on them.
        confidence = self.confidence(top, gap)
        shown = {n.id: round(self.confidence(s, gap if n.id == best.id else 0.0), 4) for n, s in ranked[:12]}
        shown[best.id] = round(confidence, 4)
        # "Quit piano" matches piano well and must not count as doing it: only ever a suggestion.
        # The node must be about ending this very thing: "quit my job" also resembles "quit smoking".
        quitting = is_quitting_goal(title)
        ends = {n.id for n, _ in self.rank(quitting_object(title), "", tree, hint)[0][:5]
                if about_quitting(n)} if quitting else set()
        if quitting:
            shown = {i: v if i in ends else min(v, 0.49) for i, v in shown.items()}

        if self.decider is not None and gap < self.policy.close_gap:
            options = [n for n, _ in ranked[: self.policy.decider_candidates]]
            choice = self.decider.choose(title, description, options)
            if choice == 0:
                return self._result(tree, None, min(confidence, 0.49), "needs_context", shown, "decider_none", len(ranked))
            if choice is not None:
                picked = options[choice - 1]
                value = self.policy.decider_agrees if picked is best else self.policy.decider_differs
                if quitting and picked.id not in ends:
                    return self._result(tree, None, min(value, 0.49), "needs_context", shown, "low_confidence",
                                        len(ranked))
                return self._result(tree, picked, value, f"{METHOD}:decider", {**shown, picked.id: value}, None,
                                    len(ranked))
        if quitting and best.id not in ends:
            confidence = min(confidence, 0.49)
        if confidence < self.policy.answer_threshold:
            return self._result(tree, None, confidence, "needs_context", shown, "low_confidence", len(ranked))
        return self._result(tree, best, confidence, METHOD, shown, None, len(ranked))

    def _remembered(self, title: str, description: str, tree: SoulTreeView, hint: str | None,
                    ) -> ClassificationResult | None:
        """The owner's own correction for a task worded almost the same."""
        if self.memory is None:
            return None
        found = self.memory.query(title, description, tree=tree, k=1, min_similarity=self.policy.memory_min_similarity)
        if not found.nearest_examples:
            return None
        match = found.nearest_examples[0]
        if is_quitting_goal(title) != is_quitting_goal(match.entry.title):
            return None  # "piano lessons" says nothing about "quit piano lessons"
        if match.entry.expect_abstain:
            return self._result(tree, None, 0.0, "needs_context", {}, "remembered_abstain")
        nodes = [n for n in (tree.get_node(i) for i in match.node_ids) if n is not None]
        if not nodes or (hint and nodes[0].category != hint):
            return None
        value = round(min(0.98, match.similarity), 4)
        return self._result(tree, nodes[0], value, f"{METHOD}:memory", {n.id: value for n in nodes}, None,
                            extra=nodes[1:2])

    @staticmethod
    def _result(tree: SoulTreeView, node: TreeNode | None, confidence: float, method: str, scores: dict[str, float],
                reason: str | None, evaluated: int = 0, extra: Sequence[TreeNode] = ()) -> ClassificationResult:
        def tag(n: TreeNode, steps: list[DrillStep]) -> ClassificationResult:
            return ClassificationResult(category=n.category, path=list(n.path), node_id=n.id,
                                        confidence=round(confidence, 4), method=method, trace=steps,
                                        candidates_evaluated=evaluated, tree_name=tree.name)

        trace = [DrillStep(level=0, scope="flat_multilabel", candidates_count=len(tree.nodes),
                           chosen=node.id if node else None, score=round(confidence, 4), scores=scores,
                           reason=reason or method)]
        if node is None:
            return ClassificationResult(category="unclassified", path=[], node_id=None, confidence=round(confidence, 4),
                                        method=method, trace=trace, abstain_reason=reason,
                                        candidates_evaluated=evaluated, tree_name=tree.name)
        return replace(tag(node, trace), secondary=tuple(tag(n, []) for n in extra))


register_classifier(METHOD, FlatFusionClassifier,
                    description="Scores every node at once; an optional local model settles close calls.")

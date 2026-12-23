"""BM25+ sparse lexical retrieval with action-verb/numeral downweighting and RRF fusion.

Designed for unbounded Soul Trees (100 -> 5,000+ nodes) with O(|query| * avg_posting)
sub-millisecond query latency and zero external dependencies beyond NumPy.

Key design properties:
1. Filters pure numeric tokens (``1``, ``2``, ``2026``) so ``Chapter 1`` or ``Act 3``
   never collide with math equations while keeping alphanumeric domain tokens
   (``5k``, ``401k``, ``1099``, ``w2``, ``es6``, ``http2``).
2. Downweights generic action verbs & structural nouns (``read``, ``chapter``, ``study``,
   ``practice``, ``write``, ``book``, ``complete``) to ``0.22x`` in queries so they never
   hijack domain-specific branches when high-IDF entities are absent.
3. Indexes ONLY positive node fields (label 2.5x, description 1.2x, includes 1.0x,
   examples 0.9x) — never ``excludes``.
4. Provides scale-invariant Reciprocal Rank Fusion (RRF, ``k=60``) to combine dense
   bi-encoder rankings with sparse BM25+ rankings cleanly without fragile score scaling.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

from .base import TreeNode

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_BARE_NUMERAL_RE = re.compile(r"^\d+$")

# Pure function/filler stopwords removed completely from sparse indexing and querying.
_SPARSE_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "about", "after", "all", "an", "and", "are", "around", "as", "at",
        "be", "been", "before", "being", "by", "can", "could", "daily", "did",
        "do", "does", "doing", "done", "for", "from", "get", "getting", "go",
        "going", "got", "had", "has", "have", "having", "her", "here", "him",
        "his", "hour", "hours", "how", "i", "if", "in", "intend", "into", "is",
        "it", "its", "just", "me", "min", "mins", "minute", "minutes", "more",
        "most", "my", "need", "new", "next", "of", "off", "on", "one", "or",
        "our", "out", "over", "really", "should", "so", "some", "something",
        "stuff", "take", "taking", "task", "that", "the", "their", "them",
        "then", "there", "these", "they", "thing", "things", "this", "those",
        "through", "time", "to", "today", "tomorrow", "tonight", "try", "trying",
        "under", "up", "us", "very", "want", "was", "we", "week", "weekly",
        "were", "what", "when", "where", "which", "while", "who", "will", "with",
        "would", "yesterday", "you", "your",
    }
)

# Generic action verbs & structural nouns that appear across many unrelated domains.
# Kept at low weight (ACTION_VERB_WEIGHT) rather than dropped outright so bare tasks
# like "Read a book" still retrieve Reading & Research when no specific domain competes,
# while preventing "Read Chapter 1 of Crime and Punishment" from hijacking Mathematics.
_GENERIC_ACTION_TERMS: frozenset[str] = frozenset(
    {
        "analys", "analyze", "analysis", "basic", "basics", "begin", "book",
        "build", "chapter", "check", "class", "complete", "concept", "course",
        "create", "develop", "draft", "drill", "exercise", "finish", "focus",
        "general", "improve", "learn", "lesson", "make", "mental", "method",
        "mixed", "module", "note", "overview", "page", "part", "plan",
        "practic", "practice", "prepar", "prepare", "problem", "project",
        "read", "reading", "research", "review", "routine", "schedule",
        "section", "session", "set", "skill", "solv", "solve", "start",
        "study", "subject", "summary", "system", "technique", "test", "topic",
        "train", "training", "unit", "update", "work", "write", "writing",
    }
)

DEFAULT_ACTION_VERB_WEIGHT = 0.22


def _stem(token: str) -> str:
    """Lightweight deterministic English stemmer preserving Unicode/CJK tokens."""
    t = token.casefold()
    if len(t) <= 3 or not t.isascii():
        return t
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("ing") and len(t) > 5:
        base = t[:-3]
        if len(base) >= 3 and base[-1] == base[-2]:
            base = base[:-1]
        return base
    if t.endswith("ed") and len(t) > 4:
        base = t[:-2]
        if len(base) >= 3 and base[-1] == base[-2]:
            base = base[:-1]
        return base
    if t.endswith("es") and len(t) > 4 and t.endswith(("ches", "shes", "xes", "zes", "ses")):
        return t[:-2]
    if t.endswith("s") and not t.endswith("ss") and len(t) > 3:
        return t[:-1]
    return t


def sparse_tokenize(text: str) -> list[str]:
    """Tokenize text for BM25+, stripping stopwords and bare numeric tokens."""
    if not text:
        return []
    out: list[str] = []
    for raw in _TOKEN_RE.findall(text.casefold()):
        if raw in _SPARSE_STOPWORDS:
            continue
        if _BARE_NUMERAL_RE.match(raw):
            continue
        st = _stem(raw)
        if st and st not in _SPARSE_STOPWORDS and not _BARE_NUMERAL_RE.match(st):
            out.append(st)
    return out


def is_generic_action_token(token: str) -> bool:
    """Return True if stemmed token is a cross-domain generic action verb or structural noun."""
    return token in _GENERIC_ACTION_TERMS


@dataclass(frozen=True)
class SparseHit:
    """One BM25+ retrieval hit with normalized score and content-token diagnostic."""

    node_idx: int
    node_id: str
    raw_bm25: float
    score: float
    has_content_hit: bool
    matched_tokens: tuple[str, ...]


class BM25SparseIndex:
    """Inverted-index BM25+ sparse retriever over Soul Tree nodes.

    Stores per-node weighted term frequencies (label > description > includes > examples)
    and supports sub-millisecond queries at 5,000+ nodes.
    """

    def __init__(
        self,
        *,
        node_ids: tuple[str, ...],
        node_categories: tuple[str, ...],
        node_labels_norm: tuple[str, ...],
        node_label_tokens: tuple[frozenset[str], ...],
        doc_lengths: tuple[float, ...],
        avg_doc_len: float,
        postings: dict[str, list[tuple[int, float]]],
        idf: dict[str, float],
        k1: float = 1.2,
        b: float = 0.75,
        delta: float = 0.5,
        action_verb_weight: float = DEFAULT_ACTION_VERB_WEIGHT,
    ) -> None:
        self.node_ids = node_ids
        self.node_categories = node_categories
        self.node_labels_norm = node_labels_norm
        self.node_label_tokens = node_label_tokens
        self.doc_lengths = doc_lengths
        self.avg_doc_len = max(float(avg_doc_len), 1.0)
        self.postings = postings
        self.idf = idf
        self.k1 = float(k1)
        self.b = float(b)
        self.delta = float(delta)
        self.action_verb_weight = float(action_verb_weight)

    @property
    def num_nodes(self) -> int:
        return len(self.node_ids)

    @classmethod
    def build(
        cls,
        nodes: Sequence[TreeNode],
        *,
        k1: float = 1.2,
        b: float = 0.75,
        delta: float = 0.5,
        action_verb_weight: float = DEFAULT_ACTION_VERB_WEIGHT,
    ) -> "BM25SparseIndex":
        """Build an inverted BM25+ index over ``nodes`` (positive fields only)."""
        node_ids: list[str] = []
        node_categories: list[str] = []
        node_labels_norm: list[str] = []
        node_label_tokens: list[frozenset[str]] = []
        doc_lengths: list[float] = []
        postings: dict[str, list[tuple[int, float]]] = {}

        for idx, node in enumerate(nodes):
            node_ids.append(node.id)
            node_categories.append(node.category)
            node_labels_norm.append(node.name.casefold().strip())

            tf: Counter[str] = Counter()
            lbl_toks = sparse_tokenize(node.name)
            node_label_tokens.append(frozenset(lbl_toks))
            for tok in lbl_toks:
                tf[tok] += 2.5
            # Include parent path segments lightly so sub-nodes inherit domain vocabulary
            for seg in node.path[:-1]:
                for tok in sparse_tokenize(seg):
                    tf[tok] += 0.9
            if node.description:
                for tok in sparse_tokenize(node.description):
                    tf[tok] += 1.2
            if node.outcome:
                for tok in sparse_tokenize(node.outcome):
                    tf[tok] += 0.8
            includes = getattr(node, "includes", None) or ()
            if isinstance(includes, str):
                includes = (includes,)
            for inc in includes:
                for tok in sparse_tokenize(str(inc)):
                    tf[tok] += 1.0
            for ex in node.examples[:6]:
                for tok in sparse_tokenize(str(ex)):
                    tf[tok] += 0.9

            doc_len = float(sum(tf.values()))
            doc_lengths.append(max(doc_len, 1.0))
            for tok, weight in tf.items():
                postings.setdefault(tok, []).append((idx, float(weight)))

        n_docs = len(node_ids)
        avg_dl = (sum(doc_lengths) / n_docs) if n_docs else 1.0
        idf: dict[str, float] = {}
        for tok, plist in postings.items():
            df = len(plist)
            # Standard BM25+ non-negative IDF: log((N + 1) / df)
            idf[tok] = math.log((n_docs + 1.0) / max(df, 1)) if n_docs else 0.0

        return cls(
            node_ids=tuple(node_ids),
            node_categories=tuple(node_categories),
            node_labels_norm=tuple(node_labels_norm),
            node_label_tokens=tuple(node_label_tokens),
            doc_lengths=tuple(doc_lengths),
            avg_doc_len=avg_dl,
            postings=postings,
            idf=idf,
            k1=k1,
            b=b,
            delta=delta,
            action_verb_weight=action_verb_weight,
        )

    def search(
        self,
        query_text: str,
        *,
        top_k: int = 20,
        hint_norm: str | None = None,
    ) -> list[SparseHit]:
        """Score matching nodes via BM25+ with action-verb downweighting and entity gating."""
        if not query_text or self.num_nodes == 0 or top_k <= 0:
            return []

        q_tokens = sparse_tokenize(query_text)
        if not q_tokens:
            return []

        q_counts = Counter(q_tokens)
        q_content_tokens = [tok for tok in q_counts if not is_generic_action_token(tok)]
        has_any_content_in_query = bool(q_content_tokens)
        q_norm = query_text.casefold()

        raw_scores: dict[int, float] = {}
        content_hits: dict[int, int] = {}
        matched_map: dict[int, list[str]] = {}

        k1 = self.k1
        b = self.b
        delta = self.delta
        avg_dl = self.avg_doc_len
        doc_lens = self.doc_lengths
        cats = self.node_categories
        lbl_tok_sets = self.node_label_tokens
        av_weight = self.action_verb_weight

        for tok, qtf in q_counts.items():
            plist = self.postings.get(tok)
            if not plist:
                continue
            tok_idf = self.idf[tok]
            if tok_idf <= 0.0:
                continue
            is_action = is_generic_action_token(tok)
            q_mult = 1.0 + 0.25 * math.log1p(qtf - 1) if qtf > 1 else 1.0

            for doc_idx, tf in plist:
                if hint_norm and cats[doc_idx] != hint_norm:
                    continue
                # If a generic action word (e.g. "read", "write") is part of the node's own
                # display label AND the query has no competing content hits, allow moderate
                # weight; otherwise discount heavily so action verbs cannot hijack branches.
                if is_action:
                    if tok in lbl_tok_sets[doc_idx] and not has_any_content_in_query:
                        w_tok = 0.65
                    elif tok in lbl_tok_sets[doc_idx]:
                        w_tok = min(0.40, av_weight * 1.6)
                    else:
                        w_tok = av_weight
                else:
                    w_tok = 1.0
                    content_hits[doc_idx] = content_hits.get(doc_idx, 0) + 1

                dl_norm = 1.0 - b + b * (doc_lens[doc_idx] / avg_dl)
                bm25_term = tok_idf * (((tf * (k1 + 1.0)) / (tf + k1 * dl_norm)) + delta)
                raw_scores[doc_idx] = raw_scores.get(doc_idx, 0.0) + w_tok * q_mult * bm25_term
                matched_map.setdefault(doc_idx, []).append(tok)

        if not raw_scores:
            return []

        # Compute query-normalized saturation scale so a single high-IDF domain match
        # yields a calibrated [0, 1] sparse score, while action-only hits stay capped low.
        # Scale against log(N + 1) relative to the baseline tree scale so BM25+ scores stay
        # invariant as the Soul Tree grows from ~167 to 5,000+ nodes.
        hits: list[SparseHit] = []
        n_q_content = max(len(q_content_tokens), 1)
        idf_scale = max(1.0, math.log(self.num_nodes + 1.0) / math.log(168.0))
        for doc_idx, bm25_val in raw_scores.items():
            c_hits = content_hits.get(doc_idx, 0)
            has_content = c_hits > 0

            # Exact multi-character label phrase match bonus (entity/domain name in query)
            lbl_norm = self.node_labels_norm[doc_idx]
            if len(lbl_norm) >= 4 and lbl_norm in q_norm:
                if re.search(rf"(?<!\w){re.escape(lbl_norm)}(?!\w)", q_norm):
                    bm25_val *= 1.30

            # Smooth saturation into [0, 1]
            norm_score = 1.0 - math.exp(-0.14 * (bm25_val / idf_scale))
            if has_any_content_in_query and not has_content:
                # Query contained real content/entity tokens (e.g. "Crime", "Punishment",
                # "Dostoevsky") yet this candidate ONLY matched generic action words
                # ("read", "chapter") -> cap strictly so it can never hijack or teleport.
                norm_score = min(norm_score * 0.35, 0.18)
            elif has_content:
                # Scale gently by fraction of query content tokens covered so a 1-of-5
                # incidental word match does not saturate to 1.0.
                coverage = c_hits / n_q_content
                norm_score *= 0.65 + 0.35 * min(1.0, coverage)

            hits.append(
                SparseHit(
                    node_idx=doc_idx,
                    node_id=self.node_ids[doc_idx],
                    raw_bm25=round(bm25_val, 4),
                    score=round(max(0.0, min(1.0, norm_score)), 4),
                    has_content_hit=has_content,
                    matched_tokens=tuple(dict.fromkeys(matched_map.get(doc_idx, ()))),
                )
            )

        hits.sort(key=lambda h: (-h.score, -h.raw_bm25, h.node_id))
        return hits[:top_k]


def reciprocal_rank_fusion(
    dense_ids: Sequence[str],
    sparse_ids: Sequence[str],
    *,
    k: int = 60,
    dense_weight: float = 1.0,
    sparse_weight: float = 0.65,
) -> list[tuple[str, float]]:
    """Fuse dense and sparse ranked candidate ID lists using Reciprocal Rank Fusion (RRF).

    Returns ``[(node_id, rrf_score), ...]`` sorted descending by fused rank score
    (with deterministic tie-breaking by ``node_id``).
    """
    k_val = max(1, int(k))
    fused: dict[str, float] = {}
    for rank, nid in enumerate(dense_ids, 1):
        fused[nid] = fused.get(nid, 0.0) + dense_weight / (k_val + rank)
    for rank, nid in enumerate(sparse_ids, 1):
        fused[nid] = fused.get(nid, 0.0) + sparse_weight / (k_val + rank)
    return sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))

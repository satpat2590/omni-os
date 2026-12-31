"""Tell errands apart from growth for Dharma.

An errand keeps life running without growing the person: "wash the dishes", "return this outfit
at the store", "renew the car registration". Dharma still tracks it, but Atma never links it to
the Soul Tree or awards points for it.

The detector compares a task with two anchor sets in one embedding space: the errand prototypes
in ``errands.yaml`` (plus any the owner taught at runtime) and the growth examples of whatever
Soul Tree is loaded. It reports the mean similarity to each set's nearest neighbours and the
margin between them. Because the growth side comes from the tree, a swapped or extended tree
moves the boundary with it: once the owner adds a node for something, its examples pull those
tasks back to growth.

The router only asks this question when the Soul Tree classifier did not tag the task with
confidence (see ``router.route``), plus one strict override for confident routes. That keeps
growth tagging exactly as it was for everything the classifier already gets right.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

ERRANDS_PATH = Path(__file__).with_name("errands.yaml")

# Abstentions that mean "the owner hasn't said what they intend yet". The task waits for context;
# it is never filed as an errand.
NOT_ERRANDABLE = frozenset(
    {
        "question",
        "negated_intent",
        "vague_task",
        "empty_input",
        "no_content_tokens",
        "backend_unavailable",
        "empty_tree",
    }
)
# Abstentions about someone else's activity: an errand only with a strong margin
# ("pick up the kids from school"), otherwise they wait for context ("watch the game").
OBSERVER_REASONS = frozenset({"observer_only", "observer_entailment"})

# A title whose only content words are these says what to do but not to what.
_GENERIC_VERBS = frozenset(
    {
        "sort", "check", "handle", "deal", "follow", "finish", "figure", "prepare", "remember",
        "later", "fix", "do", "get", "go", "make", "take", "start", "work", "look", "think",
        "wrap", "stuff", "thing", "things", "it", "that", "this", "out", "up",
    }
)


@dataclass(frozen=True)
class Thresholds:
    """Decision boundaries for one encoder family (similarities differ between encoders)."""

    floor: float  # minimum mean similarity to the errand prototypes
    margin: float  # errand similarity minus growth similarity, for abstained routes
    observer_margin: float  # the same, for observer-style abstentions
    override_margin: float  # the same, to override a confident Soul Tree route


# Fitted on benchmark growth cases (real, curated, synthetic) against held-out errands.
# Neural: confidently routed growth cases peak at -0.07 and abstained ones at +0.03.
# Hashing (the offline fallback without ONNX assets) shares character n-grams on filler words
# ("the new ..."), so it only files close paraphrases of known errands: growth peaks at +0.11.
NEURAL = Thresholds(floor=0.36, margin=0.06, observer_margin=0.15, override_margin=0.15)
HASHING = Thresholds(floor=0.40, margin=0.15, observer_margin=0.25, override_margin=0.30)


@dataclass(frozen=True)
class ErrandScore:
    errand_similarity: float
    growth_similarity: float
    nearest_errand: str
    nearest_growth: str
    encoder: str

    @property
    def margin(self) -> float:
        return self.errand_similarity - self.growth_similarity

    def snapshot(self) -> dict[str, Any]:
        return {
            "errand_similarity": round(self.errand_similarity, 4),
            "growth_similarity": round(self.growth_similarity, 4),
            "margin": round(self.margin, 4),
            "nearest_errand": self.nearest_errand,
            "nearest_growth": self.nearest_growth,
            "encoder": self.encoder,
        }


def load_prototypes(path: str | Path | None = None) -> list[str]:
    """Errand prototype phrasings from ``errands.yaml`` (groups flattened, order kept)."""
    import yaml

    data = yaml.safe_load(Path(path or ERRANDS_PATH).read_text(encoding="utf-8")) or {}
    out: list[str] = []
    for items in (data.get("groups") or {}).values():
        for item in items or ():
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
    return out


def growth_anchors(tree: Any) -> list[str]:
    """Growth phrasings from a Soul Tree view: every node's name and examples."""
    out: list[str] = []
    for node in getattr(tree, "nodes", ()) or ():
        for text in (getattr(node, "name", ""), *(getattr(node, "examples", ()) or ())):
            text = str(text or "").strip()
            if text:
                out.append(text)
    return out


def is_underspecified(title: str, description: str = "") -> bool:
    """True when the task names an action but no object ("sort it out", "deal with it later")."""
    if (description or "").strip():
        return False
    from .backends import tokenize  # the classifier's own tokenizer and stopwords

    return all(w in _GENERIC_VERBS for w in tokenize(title or ""))


def task_text(title: str, description: str = "") -> str:
    title = (title or "").strip()
    description = (description or "").strip()
    return f"{title}. {description}" if description else title


def _normalize(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.ndim == 1:
        matrix = matrix[None, :]
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


class ErrandDetector:
    """kNN contrast between errand prototypes and Soul Tree growth anchors."""

    def __init__(
        self,
        encoder: Any,
        *,
        prototypes: Sequence[str] | None = None,
        growth: Sequence[str] = (),
        k: int = 3,
        cache_dir: str | Path | None = None,
    ) -> None:
        self.encoder = encoder
        self.k = max(1, int(k))
        self._lock = threading.Lock()
        self.prototypes = list(prototypes if prototypes is not None else load_prototypes())
        self.growth = list(dict.fromkeys(growth))
        # Only the two banks are cached: never a title being scored or an owner's correction.
        self._errand_vecs = self._encode(self.prototypes, cache_dir)
        self._growth_vecs = self._encode(self.growth, cache_dir)
        name = type(encoder).__name__
        self.encoder_name = name
        self.thresholds = HASHING if name == "HashingTextEncoder" else NEURAL

    def _encode(self, texts: Sequence[str], cache_dir: str | Path | None = None) -> np.ndarray:
        if not texts:
            return np.zeros((0, 1), dtype=np.float32)
        if cache_dir:
            from .flat_fusion import cached_vectors

            return cached_vectors("errand", texts, self.encoder, cache_dir, _normalize)
        return _normalize(self.encoder.encode(list(texts)))

    def add_prototypes(self, texts: Iterable[str]) -> int:
        """Teach the detector owner-confirmed errands (kept in memory, not written to disk)."""
        fresh = [t.strip() for t in texts if t and t.strip() and t.strip() not in self.prototypes]
        if not fresh:
            return 0
        vecs = self._encode(fresh)
        with self._lock:
            self.prototypes.extend(fresh)
            self._errand_vecs = np.vstack([self._errand_vecs, vecs]) if len(self._errand_vecs) else vecs
        return len(fresh)

    def _knn(self, vec: np.ndarray, bank: np.ndarray, texts: Sequence[str]) -> tuple[float, str]:
        if not len(bank) or bank.shape[1] != vec.shape[-1]:
            return 0.0, ""
        sims = bank @ vec
        top = np.argsort(sims)[-self.k:]
        return float(sims[top].mean()), texts[int(top[-1])]

    def score(self, title: str, description: str = "") -> ErrandScore:
        vec = self._encode([task_text(title, description)])[0]
        with self._lock:
            errand, near_errand = self._knn(vec, self._errand_vecs, self.prototypes)
        growth, near_growth = self._knn(vec, self._growth_vecs, self.growth)
        return ErrandScore(errand, growth, near_errand, near_growth, self.encoder_name)

    def is_errand(self, score: ErrandScore, *, abstain_reason: str | None, confident: bool) -> bool:
        """Whether a task with this score and routing outcome is an errand."""
        t = self.thresholds
        if score.errand_similarity < t.floor:
            return False
        if confident:
            return score.margin >= t.override_margin
        if abstain_reason in NOT_ERRANDABLE:
            return False
        if abstain_reason in OBSERVER_REASONS:
            return score.margin >= t.observer_margin
        return score.margin >= t.margin


_CLAUSE_SPLIT = re.compile(r"\s*(?:,|;|&|\+|\band\s+then\b|\bthen\b|\bafter\s+that\b)\s*", re.IGNORECASE)
_AND = re.compile(r"\s+and\s+", re.IGNORECASE)
# A bare "and" joins two activities only when an action follows it ("clean the kitchen and do
# laundry"), not inside a name or object ("rock and roll", "salt and pepper").
_ACTION_VERBS = frozenset(
    """add apply ask assemble bake book bring buy call cancel change check clean cook cut do drink
    drive drop eat email file finish fix fold get give go grab hang have help hike lift learn listen
    load mail make meditate meet mop move order organize pack paint pay pick plan play practice
    prep prepare print put read rent reply return review ride run schedule see send set ship
    shop sign sing sit sort start stretch study swim take talk teach text train try unload vacuum
    visit walk wash watch water work write""".split()
)


def _split_and(part: str) -> list[str]:
    pieces = _AND.split(part)
    out = [pieces[0]]
    for piece in pieces[1:]:
        first = (piece.split() or [""])[0].casefold()
        if first in _ACTION_VERBS:
            out.append(piece)
        else:
            out[-1] = f"{out[-1]} and {piece}"
    return out


def clauses(title: str) -> list[str]:
    """The separate activities in a compound title ("get groceries and then cook dinner").

    Returns [] for a single activity. Each clause keeps at least two words, so "read and
    summarize a paper" stays one activity.
    """
    parts = [p.strip(" .") for chunk in _CLAUSE_SPLIT.split(title or "") if chunk and chunk.strip(" .")
             for p in _split_and(chunk.strip(" .")) if p.strip(" .")]
    if len(parts) < 2 or len(parts) > 4:
        return []
    if any(len(p.split()) < 2 for p in parts):
        return []
    return parts

"""Pluggable level-scoring backends for hierarchical Soul Tree classification.

Backends implement ``LevelScorer.score_choices(task_text, choices, context=...)``
and receive ONLY the choices at the current tree level (O(branch_width)), never
the entire tag database.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class Choice:
    """One bounded candidate at a single level of the Soul Tree."""

    id: str
    label: str
    description: str = ""
    outcome: str = ""
    examples: tuple[str, ...] = ()
    path: tuple[str, ...] = ()
    # Direct child branch names (one level down only; never deep descendant dumps).
    child_names: tuple[str, ...] = ()
    includes: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()
    # Compact hints from descendants used ONLY by the zero-cost offline LocalHybridScorer.
    # Remote backends (DecisionModelScorer, LLMBranchScorer) never serialize local_hints.
    local_hints: tuple[str, ...] = ()
    is_root: bool = False


@runtime_checkable
class LevelScorer(Protocol):
    """Scores bounded choices at a single tree level."""

    name: str

    def score_choices(
        self,
        task_text: str,
        choices: Sequence[Choice],
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, float] | None:
        ...


# ---------------------------------------------------------------------------
# Offline lexical, stem, n-gram, abstention & optional ONNX backend
# ---------------------------------------------------------------------------

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "around", "as", "at", "basic", "basics", "be",
        "been", "being", "by", "can", "could", "daily", "develop", "developing",
        "did", "do", "does", "doing", "done", "drill", "drilling", "drills",
        "focus", "focusing", "for", "from", "get", "getting", "go", "going",
        "got", "had", "has", "have", "having", "her", "here", "him", "his",
        "hour", "hours", "i", "if", "improve", "improving", "in", "intend",
        "into", "is", "it", "its", "just", "make", "making", "me", "min", "mins",
        "minute", "minutes", "more", "most", "my", "need", "new", "next", "of",
        "off", "on", "one", "or", "our", "out", "over", "plan", "planning",
        "practice", "practicing", "really", "review", "reviewing", "routine",
        "session", "should", "so", "some", "something", "stuff", "take",
        "taking", "task", "that", "the", "their", "them", "then", "there",
        "these", "they", "thing", "things", "this", "those", "through", "time",
        "to", "today", "tomorrow", "tonight", "try", "trying", "under", "up",
        "us", "very", "want", "was", "we", "week", "weekly", "were", "what",
        "when", "where", "which", "while", "who", "will", "with", "work",
        "working", "would", "yesterday", "you", "your",
    }
)

_NEGATION_RE = re.compile(
    r"^\s*(?:don['’]?t|do\s+not|never|stop|avoid|skip|quit)\b",
    re.IGNORECASE,
)

_OBSERVER_VERB_RE = re.compile(
    r"\b(?:watch(?:ed|ing)?|spectat(?:e|ed|ing)|observ(?:e|ed|ing)|"
    r"photograph(?:s|ed|ing)?|filming|filmed|cheer(?:ed|ing)?\s+on|"
    r"drove|driving|drop(?:ped|ping)?\s+off|pick(?:ed|ing)?\s+up)\b",
    re.IGNORECASE,
)

_OTHER_PERSON_RE = re.compile(
    r"\b(?:friend|cousin|nephew|niece|brother|sister|sibling|someone(?:\s+else)?|"
    r"kid|kids|child|children|son|daughter|teammate|partner|spouse|neighbor|"
    r"coworker|colleague|classmate|my\s+[a-z]+['’]s)\b",
    re.IGNORECASE,
)

_VAGUE_PATTERNS = (
    re.compile(r"^\s*(?:get\s+it\s+over\s+with|do\s+it\s+later|handle\s+it|deal\s+with\s+it)\s*\.?\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:follow\s+up\s+on|check\s+in\s+on|finish|handle|wrap\s+up)\s+(?:yesterday|today|that|this|stuff|things|it)(?:['’]?s\s+(?:stuff|things))?\s*\.?\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:think\s+about\s+life|figure\s+things\s+out|sort\s+things\s+out|misc(?:ellaneous)?|todo|tbd)\b", re.IGNORECASE),
)

# Domain-general concept bridge (maps colloquial phrasing to canonical vocabulary).
# Never hardcodes Soul Tree node IDs, so swapping Soul Trees remains 100% clean.
_CONCEPT_SYNONYMS: dict[str, tuple[str, ...]] = {
    # Physical
    "barbell": ("strength", "weights", "lifting", "physical"),
    "dumbbell": ("strength", "weights", "lifting", "physical"),
    "dumbbells": ("strength", "weights", "lifting", "physical"),
    "weights": ("strength", "lifting", "physical"),
    "lifting": ("strength", "weights", "physical"),
    "lift": ("strength", "weights", "physical"),
    "hypertrophy": ("strength", "training", "physical"),
    "deadlift": ("deadlifts", "strength", "physical"),
    "deadlifts": ("deadlifts", "strength", "physical"),
    "squat": ("squats", "strength", "physical"),
    "squats": ("squats", "strength", "physical"),
    "bench": ("bench", "press", "strength", "physical"),
    "pushup": ("push", "ups", "strength", "physical"),
    "pushups": ("push", "ups", "strength", "physical"),
    "jog": ("run", "endurance", "cardio", "physical"),
    "jogging": ("run", "endurance", "cardio", "physical"),
    "marathon": ("run", "endurance", "cardio", "physical"),
    "5k": ("run", "endurance", "cardio", "physical"),
    "10k": ("run", "endurance", "cardio", "physical"),
    "cardio": ("endurance", "aerobic", "run", "physical"),
    "aerobic": ("endurance", "physical"),
    "swim": ("swimming", "endurance", "physical"),
    "swimming": ("swimming", "endurance", "physical"),
    "bike": ("cycling", "endurance", "physical"),
    "cycling": ("cycling", "endurance", "physical"),
    "stroll": ("walk", "walking", "movement", "physical"),
    "walk": ("walk", "walking", "movement", "physical"),
    "walking": ("walk", "walking", "movement", "physical"),
    "trail": ("hiking", "hike", "movement", "physical"),
    "hike": ("hiking", "movement", "physical"),
    "hiking": ("hiking", "movement", "physical"),
    "vinyasa": ("yoga", "movement", "physical"),
    "asana": ("yoga", "movement", "physical"),
    "pilates": ("pilates", "movement", "physical"),
    "flexibility": ("stretching", "stretch", "mobility", "physical"),
    "stretch": ("stretching", "movement", "physical"),
    "stretching": ("stretching", "movement", "physical"),
    "meal": ("meals", "nutrition", "eat", "physical"),
    "meals": ("meals", "nutrition", "eat", "physical"),
    "macros": ("nutrition", "meals", "eat", "physical"),
    "protein": ("nutrition", "meals", "physical"),
    "diet": ("nutrition", "meals", "physical"),
    "groceries": ("nutrition", "meals", "physical"),
    "doctor": ("health", "checkup", "medical", "physical"),
    "dentist": ("health", "checkup", "medical", "physical"),
    "checkup": ("health", "medical", "physical"),
    "clinic": ("health", "medical", "physical"),
    "appointment": ("health", "checkup"),
    # Mental
    "algorithm": ("algorithms", "computer", "science", "mental"),
    "algorithms": ("algorithms", "computer", "science", "mental"),
    "leetcode": ("algorithms", "computer", "science", "mental"),
    "recursion": ("algorithms", "computer", "science", "mental"),
    "graph": ("algorithms", "computer", "science", "mental"),
    "python": ("python", "computer", "science", "mental"),
    "pytest": ("python", "computer", "science", "mental"),
    "fastapi": ("python", "computer", "science", "mental"),
    "asyncio": ("python", "computer", "science", "mental"),
    "javascript": ("javascript", "computer", "science", "mental"),
    "typescript": ("javascript", "computer", "science", "mental"),
    "react": ("javascript", "computer", "science", "mental"),
    "sql": ("databases", "computer", "science", "mental"),
    "postgres": ("databases", "computer", "science", "mental"),
    "postgresql": ("databases", "computer", "science", "mental"),
    "database": ("databases", "computer", "science", "mental"),
    "databases": ("databases", "computer", "science", "mental"),
    "neural": ("machine", "learning", "computer", "science", "mental"),
    "transformer": ("machine", "learning", "computer", "science", "mental"),
    "pytorch": ("machine", "learning", "computer", "science", "mental"),
    "ml": ("machine", "learning", "computer", "science", "mental"),
    "linux": ("linux", "systems", "computer", "science", "mental"),
    "piano": ("piano", "music", "mental"),
    "keyboard": ("piano", "music"),
    "chopin": ("piano", "music", "mental"),
    "guitar": ("guitar", "music", "mental"),
    "acoustic": ("guitar", "music", "mental"),
    "violin": ("violin", "music", "mental"),
    "vocal": ("singing", "music", "mental"),
    "vocals": ("singing", "music", "mental"),
    "sing": ("singing", "music", "mental"),
    "singing": ("singing", "music", "mental"),
    "chords": ("music", "theory", "mental"),
    "scales": ("music", "theory", "mental"),
    "harmony": ("music", "theory", "mental"),
    "counterpoint": ("music", "theory", "mental"),
    "french": ("french", "languages", "language", "mental"),
    "spanish": ("spanish", "languages", "language", "mental"),
    "japanese": ("japanese", "languages", "language", "mental"),
    "nihongo": ("japanese", "languages", "language", "mental"),
    "hiragana": ("hiragana", "japanese", "languages", "mental"),
    "ひらがな": ("hiragana", "japanese", "languages", "mental"),
    "katakana": ("katakana", "japanese", "languages", "mental"),
    "カタカナ": ("katakana", "japanese", "languages", "mental"),
    "kanji": ("kanji", "japanese", "languages", "mental"),
    "漢字": ("kanji", "japanese", "languages", "mental"),
    "syllabary": ("japanese", "languages", "mental"),
    "vocabulary": ("languages", "language", "mental"),
    "essay": ("writing", "write", "mental"),
    "poem": ("writing", "write", "mental"),
    "article": ("writing", "write", "mental"),
    "blog": ("writing", "write", "mental"),
    "journal": ("writing", "write", "mental"),
    "prose": ("writing", "write", "mental"),
    "draft": ("writing", "mental"),
    "book": ("learning", "read", "reading", "mental"),
    "chapter": ("learning", "read", "reading", "mental"),
    "read": ("learning", "book", "mental"),
    "reading": ("learning", "book", "mental"),
    # Financial
    "budget": ("budgeting", "spending", "financial"),
    "budgeting": ("budgeting", "spending", "financial"),
    "expenses": ("budgeting", "spending", "financial"),
    "spending": ("budgeting", "financial"),
    "rent": ("bills", "payment", "financial"),
    "landlord": ("bills", "rent", "payment", "financial"),
    "bill": ("bills", "payment", "financial"),
    "bills": ("bills", "payment", "financial"),
    "billing": ("bills", "payment", "financial"),
    "invoice": ("bills", "payment", "financial"),
    "utility": ("bills", "payment", "financial"),
    "charge": ("bills", "payment", "financial"),
    "duplicate": ("bills", "billing"),
    "dispute": ("bills", "billing", "payment"),
    "pay": ("bills", "payment", "financial"),
    "payment": ("bills", "financial"),
    "invest": ("investing", "investments", "financial"),
    "investing": ("investing", "investments", "financial"),
    "investment": ("investing", "investments", "financial"),
    "investments": ("investing", "financial"),
    "portfolio": ("investing", "investments", "financial"),
    "etf": ("investing", "investments", "financial"),
    "stocks": ("investing", "investments", "financial"),
    "index": ("investing", "investments"),
    "401k": ("investing", "investments", "financial"),
    "ira": ("investing", "investments", "financial"),
    "rebalance": ("investing", "investments", "financial"),
    "savings": ("saving", "save", "emergency", "fund", "financial"),
    "saving": ("saving", "save", "emergency", "fund", "financial"),
    "save": ("saving", "emergency", "fund", "financial"),
    "emergency": ("saving", "fund", "financial"),
    "tax": ("taxes", "file", "financial"),
    "taxes": ("taxes", "file", "financial"),
    "irs": ("taxes", "file", "financial"),
    "1040": ("taxes", "file", "financial"),
    "1099": ("taxes", "file", "financial"),
    "w2": ("taxes", "file", "financial"),
    "deductions": ("taxes", "file", "financial"),
    # Social
    "mom": ("relationships", "family", "call", "social"),
    "mother": ("relationships", "family", "call", "social"),
    "dad": ("relationships", "family", "call", "social"),
    "father": ("relationships", "family", "call", "social"),
    "friend": ("relationships", "catch", "social"),
    "friends": ("relationships", "catch", "social"),
    "family": ("relationships", "social"),
    "reconnect": ("relationships", "social"),
    "ring": ("call", "relationships"),
    "volunteer": ("community", "volunteer", "social"),
    "volunteering": ("community", "volunteer", "social"),
    "shelter": ("community", "volunteer", "social"),
    "charity": ("community", "volunteer", "social"),
    "cleanup": ("community", "volunteer", "social"),
    "neighborhood": ("community", "social"),
    "networking": ("networking", "professional", "connections", "social"),
    "meetup": ("networking", "connections", "social"),
    "conference": ("networking", "professional", "social"),
    "linkedin": ("networking", "professional", "social"),
    "recruiter": ("networking", "professional", "social"),
    "coffee": ("networking", "relationships"),
    "speech": ("communication", "public", "speaking", "social"),
    "keynote": ("communication", "public", "speaking", "social"),
    "presentation": ("communication", "public", "speaking", "social"),
    "toastmasters": ("communication", "public", "speaking", "social"),
    "speaking": ("communication", "public", "social"),
    "rhetoric": ("communication", "speaking", "social"),
}


def stem_token(token: str) -> str:
    """Lightweight deterministic English stemmer (safe for unicode/CJK tokens)."""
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
    if t.endswith("es") and len(t) > 4 and (t.endswith("ches") or t.endswith("shes") or t.endswith("xes") or t.endswith("zes") or t.endswith("ses")):
        return t[:-2]
    if t.endswith("s") and not t.endswith("ss") and len(t) > 3:
        return t[:-1]
    return t


def tokenize(text: str, *, remove_stopwords: bool = True) -> list[str]:
    raw = re.findall(r"[^\W_]+", (text or "").casefold())
    if not remove_stopwords:
        return raw
    return [tok for tok in raw if tok not in _STOPWORDS]


def stemmed_tokens(text: str) -> list[str]:
    return [stem_token(tok) for tok in tokenize(text, remove_stopwords=True)]


def bigrams(tokens: Sequence[str]) -> set[tuple[str, str]]:
    if len(tokens) < 2:
        return set()
    return {(tokens[i], tokens[i + 1]) for i in range(len(tokens) - 1)}


def char_ngrams(text: str, n: int = 4) -> set[str]:
    cleaned = " ".join(tokenize(text, remove_stopwords=True))
    if len(cleaned) < n:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def expand_tokens_with_synonyms(tokens: Sequence[str]) -> dict[str, float]:
    """Return canonical stemmed token->weight map (original 1.0, synonym expansions 0.72)."""
    weights: dict[str, float] = {}
    for tok in tokens:
        st = stem_token(tok)
        weights[st] = max(weights.get(st, 0.0), 1.0)
        for syn in _CONCEPT_SYNONYMS.get(tok, ()):
            syn_st = stem_token(syn)
            weights[syn_st] = max(weights.get(syn_st, 0.0), 0.72)
        for syn in _CONCEPT_SYNONYMS.get(st, ()):
            syn_st = stem_token(syn)
            weights[syn_st] = max(weights.get(syn_st, 0.0), 0.65)
    return weights


def detect_abstention_signal(title: str, description: str = "") -> str | None:
    """Detect negation, observer-only phrasing, or purely vague tasks."""
    title_s = (title or "").strip()
    desc_s = (description or "").strip()
    combined = f"{title_s}. {desc_s}" if desc_s else title_s

    if _NEGATION_RE.search(title_s) or (desc_s and _NEGATION_RE.search(desc_s)):
        return "negated_intent"

    # Observer-only phrasing: watching/photographing/driving someone else's activity.
    if _OBSERVER_VERB_RE.search(combined) and _OTHER_PERSON_RE.search(combined):
        return "observer_only"

    for pat in _VAGUE_PATTERNS:
        if pat.search(title_s) and not desc_s:
            return "vague_task"

    meaningful = tokenize(combined, remove_stopwords=True)
    if not meaningful:
        return "no_content_tokens"

    return None


class LocalHybridScorer:
    """Zero-cost offline scorer using lexical/stem/n-gram overlap + optional ONNX boost."""

    name = "local"

    def __init__(self, nlp_dir: str | Path | None = None, onnx_weight: float = 0.35) -> None:
        self.nlp_dir = Path(nlp_dir) if nlp_dir else None
        self.onnx_weight = float(onnx_weight)
        self._encoder: Any = None
        self._encoder_attempted = False

    def _get_encoder(self) -> Any:
        if self._encoder_attempted:
            return self._encoder
        self._encoder_attempted = True
        if not self.nlp_dir or not (self.nlp_dir / "encoder.onnx").is_file():
            return None
        try:
            from utils.semantic import SemanticClassifier

            self._encoder = SemanticClassifier(self.nlp_dir)
        except Exception:
            self._encoder = None
        return self._encoder

    def _onnx_boosts(self, task_text: str, choices: Sequence[Choice]) -> dict[str, float]:
        encoder = self._get_encoder()
        if encoder is None or not choices:
            return {}
        try:
            texts = [task_text] + [
                " ".join(
                    filter(
                        None,
                        [
                            c.label,
                            c.description,
                            c.outcome,
                            *c.child_names,
                            *c.includes[:3],
                            *c.examples[:6],
                        ],
                    )
                )
                for c in choices
            ]
            vectors = encoder.encode(texts)
            task_vec = vectors[0]
            boosts: dict[str, float] = {}
            for choice, vec in zip(choices, vectors[1:]):
                sim = float(task_vec @ vec)
                boosts[choice.id] = max(0.0, min(1.0, sim))
            return boosts
        except Exception:
            return {}

    def score_choices(
        self,
        task_text: str,
        choices: Sequence[Choice],
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, float]:
        if not choices:
            return {}

        ctx = context or {}
        title = str(ctx.get("title") or task_text)
        description = str(ctx.get("description") or "")

        abstain_signal = detect_abstention_signal(title, description)
        if abstain_signal is not None:
            scores = {c.id: 0.0 for c in choices}
            scores["abstain"] = 0.95
            return scores

        # Build task token representation combining title and description.
        # Description carries slightly higher weight than a bare location title,
        # without discounting domain-rich titles.
        title_tokens = tokenize(title, remove_stopwords=True)
        desc_tokens = tokenize(description, remove_stopwords=True)
        if desc_tokens:
            title_weights = expand_tokens_with_synonyms(title_tokens)
            desc_weights = expand_tokens_with_synonyms(desc_tokens)
            title_factor = 0.85 if len(title_tokens) <= 2 and len(desc_tokens) >= 4 else 1.05
            desc_factor = 1.15 if len(title_tokens) <= 2 and len(desc_tokens) >= 4 else 0.95
            task_weights: dict[str, float] = {}
            for k, v in title_weights.items():
                task_weights[k] = max(task_weights.get(k, 0.0), v * title_factor)
            for k, v in desc_weights.items():
                task_weights[k] = max(task_weights.get(k, 0.0), v * desc_factor)
            task_all_tokens = stemmed_tokens(title) + stemmed_tokens(description)
            task_phrase_norm = f"{title} {description}".casefold()
            desc_phrase_norm = description.casefold()
        else:
            task_weights = expand_tokens_with_synonyms(title_tokens)
            task_all_tokens = stemmed_tokens(title)
            task_phrase_norm = title.casefold()
            desc_phrase_norm = ""

        task_bigrams = bigrams(task_all_tokens)
        task_token_ngrams = [
            (tok, char_ngrams(tok))
            for tok in tokenize(f"{title} {description}", remove_stopwords=True)
            if len(tok) >= 5
        ]
        title_phrase_norm = title.casefold()
        title_content_tokens = set(tokenize(title, remove_stopwords=True))

        # Build per-choice token sets (direct vs descendant hints) and IDF across siblings.
        direct_sets: dict[str, set[str]] = {}
        hint_sets: dict[str, set[str]] = {}
        label_tokens_map: dict[str, set[str]] = {}
        doc_freq: dict[str, int] = {}

        for choice in choices:
            label_toks = set(stemmed_tokens(choice.label))
            direct_text = " ".join(
                filter(
                    None,
                    [choice.label, choice.description, choice.outcome, *choice.includes, *choice.examples],
                )
            )
            direct_toks = set(stemmed_tokens(direct_text))
            hint_text = " ".join((*choice.child_names, *choice.local_hints))
            hint_toks = set(stemmed_tokens(hint_text))

            label_tokens_map[choice.id] = label_toks
            direct_sets[choice.id] = direct_toks
            hint_sets[choice.id] = hint_toks

            combined_choice_toks = direct_toks | hint_toks
            for tok in combined_choice_toks:
                doc_freq[tok] = doc_freq.get(tok, 0) + 1

        n_choices = max(len(choices), 1)
        onnx_boosts = self._onnx_boosts(task_text, choices)

        raw_scores: dict[str, float] = {}
        for choice in choices:
            score = 0.0

            # 1. Exact label match in title (or modest boost if only in description)
            label_norm = choice.label.casefold().strip()
            desc_label_boost = 0.0
            if label_norm and len(label_norm) >= 3:
                label_re = rf"(?<!\w){re.escape(label_norm)}(?!\w)"
                if re.search(label_re, title_phrase_norm):
                    score = max(score, 0.68)
                elif desc_phrase_norm and re.search(label_re, desc_phrase_norm):
                    desc_label_boost = 0.12

            for ex in choice.examples:
                ex_norm = ex.casefold().strip()
                ex_toks = set(tokenize(ex_norm, remove_stopwords=True))
                if not ex_norm or not ex_toks:
                    continue
                # Only treat an example substring as exact if it covers most of the title's
                # content tokens (prevents "Practice French" from hijacking "Practice French and Spanish").
                coverage = len(ex_toks & title_content_tokens) / max(len(title_content_tokens), 1)
                if ex_norm == title.casefold().strip() or (ex_norm in task_phrase_norm and coverage >= 0.75):
                    score = max(score, 0.85)

            # 2. Direct token overlap (IDF-weighted)
            direct_toks = direct_sets[choice.id]
            label_toks = label_tokens_map[choice.id]
            hint_toks = hint_sets[choice.id]

            direct_hits = 0.0
            label_hits = 0.0
            hint_hits = 0.0
            for tok, tw in task_weights.items():
                idf = math.log((n_choices + 1.5) / (doc_freq.get(tok, 0) + 0.5)) + 0.35
                if tok in label_toks:
                    label_hits += tw * idf
                if tok in direct_toks:
                    direct_hits += tw * idf
                elif tok in hint_toks:
                    hint_hits += tw * idf

            # Squash weighted hits into [0, 1] smoothly with good dynamic range
            label_component = 1.0 - math.exp(-0.45 * label_hits)
            direct_component = 1.0 - math.exp(-0.24 * direct_hits)
            hint_component = 1.0 - math.exp(-0.28 * hint_hits)

            # For roots and internal branches, descendant hints carry strong routing signal.
            if choice.is_root:
                lexical = max(
                    0.50 * direct_component + 0.50 * hint_component,
                    0.90 * hint_component,
                    0.90 * direct_component,
                )
            else:
                lexical = max(
                    0.48 * label_component + 0.36 * direct_component + 0.28 * hint_component,
                    0.85 * hint_component,
                    0.84 * label_component,
                )
            lexical = min(1.0, lexical + desc_label_boost)

            # 3. Bigram overlap against label / examples
            choice_bg = bigrams(stemmed_tokens(choice.label))
            for ex in choice.examples:
                choice_bg |= bigrams(stemmed_tokens(ex))
            bg_overlap = len(task_bigrams & choice_bg)
            if bg_overlap > 0:
                lexical = min(1.0, lexical + 0.14 * min(bg_overlap, 2))

            # 4. Symmetric per-token character n-gram similarity for morphological variants
            if task_token_ngrams and len(choice.label.strip()) >= 6:
                label_ngrams = char_ngrams(choice.label)
                if label_ngrams:
                    best_sim = 0.0
                    for _, tok_ngrams in task_token_ngrams:
                        if not tok_ngrams:
                            continue
                        inter = len(tok_ngrams & label_ngrams)
                        union = len(tok_ngrams | label_ngrams)
                        if union:
                            best_sim = max(best_sim, inter / union)
                    if best_sim >= 0.72:
                        lexical = max(lexical, 0.45 * best_sim)

            combined = max(score, lexical)

            # 5. Optional ONNX bi-encoder boost
            if choice.id in onnx_boosts:
                w = self.onnx_weight
                combined = (1.0 - w) * combined + w * onnx_boosts[choice.id]

            raw_scores[choice.id] = round(max(0.0, min(1.0, combined)), 4)

        return raw_scores


# ---------------------------------------------------------------------------
# Decision-Model backend (omnikit.jev / Clef-compatible bounded-choice API)
# ---------------------------------------------------------------------------

def _dedupe_preserve(items: Sequence[str], *, limit: int | None = None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = str(item).strip()
        if not clean:
            continue
        key = clean.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
        if limit is not None and len(out) >= limit:
            break
    return out


def _compact_choice_summary(choice: Choice) -> str:
    """Compact bounded description of a node, including direct child branch names and cues."""
    parts = [choice.label]
    if choice.description:
        parts.append(choice.description)
    elif choice.outcome:
        parts.append(choice.outcome)
    if choice.child_names:
        branches = _dedupe_preserve(choice.child_names)
        if branches:
            parts.append(f"Branches: {', '.join(branches)}")
    if choice.includes:
        inc = _dedupe_preserve(choice.includes, limit=4)
        if inc:
            parts.append(f"Includes: {'; '.join(inc)}")
    if choice.excludes:
        exc = _dedupe_preserve(choice.excludes, limit=4)
        if exc:
            parts.append(f"Excludes: {'; '.join(exc)}")
    if choice.examples:
        max_examples = max(6, len(choice.child_names))
        sample_items = _dedupe_preserve(choice.examples, limit=max_examples)
        if sample_items:
            parts.append(f"Examples: {'; '.join(sample_items)}")
    return " — ".join(parts)


def _abstain_semantics(level: int, scope: str, parent_label: str | None) -> tuple[str, str]:
    """Return level-specific (abstain_criterion, instructions) for bounded-choice scoring.

    At Level 0 (``scope == "roots"``), ``"abstain"`` means the task itself cannot be classified
    (vague, observer-only, negated, or lacks context -> ``needs_context``).
    At Level >= 1, ``"abstain"`` means STOP HERE at the current parent category rather than
    forcing a narrower child branch.
    """
    if level == 0 and scope == "roots":
        criterion = (
            "Task is vague, observer-only (watching or helping someone else), negated, "
            "or lacks enough context to classify (needs_context)."
        )
        instructions = (
            "Choose the matching root domain(s) at level 0 (roots) for what the user personally "
            "intends to do (split probability across two roots if the task clearly spans both). "
            "Pick 'abstain' ONLY if the task is vague, negated, observer-only, or lacks context "
            "(needs_context)."
        )
        return criterion, instructions

    label = (parent_label or scope).strip()
    if parent_label:
        criterion = (
            f"STOP HERE — the current parent category '{label}' is already the right level of "
            "specificity; do not force a narrower child."
        )
        instructions = (
            f"Choose the narrower child branch(es) under '{label}' (level {level}, scope '{scope}') "
            "only if the task clearly belongs to a specific child (split probability across two "
            "siblings if both clearly apply). Pick 'abstain' to STOP HERE when "
            f"'{label}' is already the right level of specificity; do not force a narrower child."
        )
    else:
        criterion = (
            f"STOP HERE — the current parent category '{label}' has no matching child branch "
            "for this task; do not force a narrower child."
        )
        instructions = (
            f"Choose the child branch(es) under '{label}' (level {level}, scope '{scope}') "
            "that clearly match what the user personally intends to do (split probability across "
            "two siblings if both clearly apply). Pick 'abstain' to STOP HERE if no narrower "
            f"child under '{label}' clearly fits."
        )
    return criterion, instructions


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_LOCAL_MODEL = "laya-atma"


def local_provider(env_prefix: str = "ATMA_JEV"):
    """A keyless Jev provider for a decision model served on this machine, or None.

    ``{prefix}_LOCAL_URL`` (for example ``http://127.0.0.1:8426``) must be a loopback address;
    ``{prefix}_LOCAL_MODEL`` names the model (default ``laya-atma``).
    """
    import os
    from urllib.parse import urlparse

    url = os.environ.get(f"{env_prefix}_LOCAL_URL", "").strip()
    if not url:
        return None
    host = (urlparse(url).hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"{env_prefix}_LOCAL_URL must be a loopback address, got host {host!r}")
    from omnikit.jev import Provider

    model = os.environ.get(f"{env_prefix}_LOCAL_MODEL", "").strip() or DEFAULT_LOCAL_MODEL
    return Provider("local", model, url, static_key="local")


class DecisionModelScorer:
    """Bounded-choice decision backend backed by ``omnikit.jev.JevClient``.

    Submits ONE compact ``choice`` question per tree level containing ONLY the
    current level's siblings plus ``"abstain"``, failing cleanly to ``None`` when
    disabled or unreachable.
    """

    name = "decision"

    def __init__(
        self,
        client: Any | None = None,
        *,
        env_prefix: str = "ATMA_JEV",
        enabled: bool | None = None,
        timeout: float | None = None,
    ) -> None:
        if client is not None:
            self.client = client
        else:
            from omnikit.jev import JevClient, JevConfig, standard_providers

            local = local_provider(env_prefix)
            cfg = JevConfig(
                env_prefix=env_prefix,
                # A local model is used alone: task text never falls through to a remote service.
                providers=(local,) if local else standard_providers(env_prefix),
                default_order="local" if local else "native,openrouter",
                logger_name=__name__,
            )
            self.client = JevClient(cfg, enabled=enabled, timeout=timeout)
        self.call_log: list[dict[str, Any]] = []

    def score_choices(
        self,
        task_text: str,
        choices: Sequence[Choice],
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, float] | None:
        if not choices:
            return {}
        if not getattr(self.client, "enabled", True):
            return None

        ctx = context or {}
        scope = str(ctx.get("scope") or "roots")
        level = int(ctx.get("level", 0))
        parent_label = str(ctx.get("parent") or "").strip() or None

        criteria: dict[str, str] = {
            choice.id: _compact_choice_summary(choice) for choice in choices
        }
        abstain_criterion, instructions = _abstain_semantics(level, scope, parent_label)
        criteria["abstain"] = abstain_criterion

        state: dict[str, Any] = {
            "task": task_text,
            "level": level,
            "scope": scope,
        }
        if parent_label:
            state["parent"] = parent_label

        questions = {
            "branch": {
                "type": "choice",
                "instructions": instructions,
                "criteria": criteria,
            }
        }
        self.call_log.append(
            {
                "scope": scope,
                "level": level,
                "candidates": [c.id for c in choices],
                "criteria_keys": list(criteria.keys()),
                "state": state,
                "questions": questions,
            }
        )

        try:
            answers = self.client.decide(state, questions)
        except Exception:
            return None

        if not isinstance(answers, dict):
            return None

        entry = answers.get("branch")
        if not isinstance(entry, dict):
            return None

        probs = entry.get("probabilities") or entry.get("scores")
        if not isinstance(probs, dict) or not probs:
            return None

        allowed = set(criteria.keys())
        parsed: dict[str, float] = {}
        for k, v in probs.items():
            if k in allowed:
                try:
                    parsed[k] = max(0.0, min(1.0, float(v)))
                except (TypeError, ValueError):
                    continue
        return parsed or None


# ---------------------------------------------------------------------------
# Branch-scoped LLM backend (omnikit.providers.complete)
# ---------------------------------------------------------------------------

def _extract_json_object(raw: str) -> dict[str, Any] | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


class LLMBranchScorer:
    """Branch-scoped LLM scorer backed by ``omnikit.providers.complete``.

    Prompts with ONLY the current tree level's bounded siblings (never the full
    Soul Tree) and parses strict JSON with explicit abstention support.
    """

    name = "llm"

    def __init__(self, complete_fn: Callable[[list[dict[str, str]]], str] | None = None) -> None:
        self._complete_fn = complete_fn
        self.call_log: list[dict[str, Any]] = []

    def _complete(self, messages: list[dict[str, str]]) -> str:
        if self._complete_fn is not None:
            return self._complete_fn(messages)
        from omnikit.providers import complete

        return complete(messages)

    def score_choices(
        self,
        task_text: str,
        choices: Sequence[Choice],
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, float] | None:
        if not choices:
            return {}

        ctx = context or {}
        scope = str(ctx.get("scope") or "roots")
        level = int(ctx.get("level", 0))
        parent_label = str(ctx.get("parent") or "").strip() or None

        # Strictly current level's siblings only (direct child names, never deep descendant dumps).
        options_payload = []
        for c in choices:
            max_examples = max(6, len(c.child_names))
            entry: dict[str, Any] = {
                "id": c.id,
                "name": c.label,
                "description": c.description,
                "outcome": c.outcome,
                "examples": _dedupe_preserve(c.examples, limit=max_examples),
            }
            if c.child_names:
                entry["branches"] = _dedupe_preserve(c.child_names)
            if c.includes:
                entry["includes"] = _dedupe_preserve(c.includes, limit=4)
            if c.excludes:
                entry["excludes"] = _dedupe_preserve(c.excludes, limit=4)
            options_payload.append(entry)

        if level == 0 and scope == "roots":
            abstain_guidance = (
                "If the task is vague, negated, observer-only (watching someone else), or lacks context "
                "(needs_context), set 'abstain' high (e.g., 0.9) and candidate scores low. "
                "If the task clearly spans two root domains, score both matching roots high."
            )
        else:
            label = parent_label or scope
            abstain_guidance = (
                f"At this sub-level under '{label}', 'abstain' means STOP HERE — the current parent "
                f"category '{label}' is already the right level of specificity; do not force a narrower "
                "child. Set 'abstain' high (e.g., 0.9) when the task belongs at the parent level or no "
                "child clearly fits. If two sibling branches both clearly apply, score both high."
            )

        system_prompt = (
            "You classify a user's task at ONE level of a hierarchical Soul Tree. "
            "You are given ONLY the candidate branches at this level. "
            "Score how strongly the user's intended personal action matches each candidate (0.0 to 1.0). "
            f"{abstain_guidance} "
            "Respond with strict JSON only: "
            '{"scores": {"<candidate_id>": 0.0}, "abstain": 0.0, "reason": "brief"}'
        )
        user_payload: dict[str, Any] = {
            "scope": scope,
            "level": level,
            "candidates": options_payload,
            "task": task_text,
        }
        if parent_label:
            user_payload["parent"] = parent_label
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        self.call_log.append(
            {
                "scope": scope,
                "level": level,
                "candidates": [c.id for c in choices],
                "messages": messages,
            }
        )

        try:
            raw = self._complete(messages)
        except Exception:
            return None

        parsed = _extract_json_object(raw)
        if not parsed:
            return None

        allowed = {c.id for c in choices}
        scores: dict[str, float] = {}

        if isinstance(parsed.get("scores"), dict):
            for cid, val in parsed["scores"].items():
                if cid in allowed:
                    try:
                        scores[cid] = max(0.0, min(1.0, float(val)))
                    except (TypeError, ValueError):
                        continue
            if "abstain" in parsed:
                try:
                    scores["abstain"] = max(0.0, min(1.0, float(parsed["abstain"])))
                except (TypeError, ValueError):
                    pass
            return scores or None

        # Tolerate single-choice JSON fallback: {"choice": "<id>|null", "confidence": 0.9}
        if "choice" in parsed:
            chosen = parsed["choice"]
            if chosen is None or chosen == "abstain":
                return {c.id: 0.0 for c in choices} | {"abstain": 0.95}
            if chosen in allowed:
                conf = float(parsed.get("confidence", 0.85))
                conf = max(0.0, min(1.0, conf))
                return {c.id: (conf if c.id == chosen else 0.0) for c in choices}

        return None

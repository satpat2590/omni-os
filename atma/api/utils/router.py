"""Route a task to Soul Tree tag paths with the configured Odin classifier backend.

Capture (``governance.selection``), live preview (``governance.preview``), and the daily
pass (``daily.run``) call :func:`route` when the activity catalog (``utils/taxonomy.py``) finds
nothing. A
confident route at or above the auto-tag gate links its governed Soul Tree tags and records
the backend method that ran (for example ``flat_fusion``, ``flat_fusion:memory``, ``flat:onnx``,
or ``hierarchical:decision``); a weaker
one (or a ``needs_context`` route with borderline top candidates) is kept on the task as
a ``suggestion`` and the task stays ``pending`` for the daily pass, a stronger backend,
or 1-tap owner confirmation.

The default backend is ``flat_fusion``: every node is scored at once, with the owner's corrections
(``DynamicKNNMemory`` fed from ``classification_feedback``) taking precedence and an optional local
decision model settling close calls. It uses the ONNX encoder when present (``ATMA_CLASSIFIER_NLP_DIR``
or auto-discovered ``.omni-local/nlp``) and hashed words and keywords when not.

A node can name second homes in other roots (``also_in`` in the Soul Tree). A task on such a node is
linked to both: yoga is physical, and mental.

Configuration (environment, neutral defaults):
    ATMA_CLASSIFIER                 ``hierarchical`` (default) or ``catalog`` (activity catalog only, no model)
    ATMA_CLASSIFIER_BACKEND         ``flat_fusion`` (default),
                                    or explicit ``local``, ``onnx_flat``, ``decision``, ``llm``, ``hosted``, ``module:Class``
    ATMA_CLASSIFIER_NLP_DIR         ONNX encoder/verifier directory (``""`` disables auto-discovery)
    ATMA_CLASSIFIER_INDEX_CACHE_DIR disk cache directory for the node and errand vectors
    ATMA_AUTOTAG_MIN_CONFIDENCE     link tags at or above this confidence (default 0.65)
    ATMA_CLASSIFIER_MULTI_ROOT      ``1`` (default) lets a task carry tags in two roots
    ATMA_DECIDER_URL, ATMA_DECIDER_MODEL  optional local model asked only about close calls
                                    (``classifiers/decider.py``; loopback addresses only)
    ATMA_SOUL_TREE_PATH             the Soul Tree YAML (see ``SoulTreeView.load_default``)
    ATMA_ERRANDS                    ``1`` (default) files non-growth tasks as Dharma errands;
                                    ``0`` restores the old behaviour (they wait as needs_context)

Errands and compound titles (Dharma, sprint 6). When the Soul Tree classifier doesn't tag a task
with confidence, :func:`route` asks two more questions before leaving it ``needs_context``:

1. Is it several activities in one title ("get groceries and then cook dinner")? Each clause is
   routed alone, and a confident clause tags the task (``method="compound"``). Growth wins: a
   task that contains growth is a task, even if it contains an errand too.
2. Is it an errand ("wash the dishes")? :class:`classifiers.errand.ErrandDetector` compares it
   with errand prototypes and the Soul Tree's own examples. An errand gets ``kind="errand"``,
   no paths and no suggestions, and is never linked to the tree.

A confident route is overridden to an errand only by a much stronger errand margin, so growth
tagging that already works is left as it is.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import taxonomy

DEFAULT_MIN_CONFIDENCE = 0.65
SUGGESTION_MIN_SCORE = 0.25
# The right node is in the top three far more often than it is first, so an unsure route offers three.
MAX_SUGGESTIONS = 3
# What a task is routed with unless configured otherwise. Gardener gates this same backend.
DEFAULT_BACKEND = "flat_fusion"
# Removed in OMNI-313. An install still configured for one of these gets the default instead.
RETIRED_BACKENDS = frozenset({"dual-system", "dual_system", "coarse_to_fine", "coarse-to-fine",
                              "graph_filter", "graph-filter"})

_NON_SUGGESTABLE_ABSTAIN_REASONS: frozenset[str] = frozenset(
    {
        "question",
        "negated_intent",
        "observer_only",
        "observer_entailment",
        "vague_task",
        "empty_input",
        "no_content_tokens",
        "backend_unavailable",
        "empty_tree",
    }
)

_lock = threading.Lock()
_cache: dict[tuple, tuple[Any, Any]] = {}
_memory_cache: dict[tuple, Any] = {}
_calibration_cache: dict[tuple, Any] = {}
_errand_cache: dict[tuple, Any] = {}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _has_onnx_assets(path: str | Path | None) -> bool:
    if not path:
        return False
    return (Path(path) / "encoder.onnx").is_file()


def nlp_dir() -> str:
    """Resolved ONNX NLP asset directory, or '' when disabled or unavailable."""
    raw = os.environ.get("ATMA_CLASSIFIER_NLP_DIR")
    if raw is not None:
        return raw.strip()
    candidate = _repo_root() / ".omni-local" / "nlp"
    if _has_onnx_assets(candidate):
        return str(candidate)
    return ""


def index_cache_dir() -> str:
    """Disk cache directory for the node and errand vectors, or '' when disabled."""
    raw = os.environ.get("ATMA_CLASSIFIER_INDEX_CACHE_DIR")
    if raw is not None:
        return raw.strip()
    ndir = nlp_dir()
    if _has_onnx_assets(ndir):
        return str(Path(ndir).parent / "classifier_cache")
    return ""


def enabled() -> bool:
    return os.environ.get("ATMA_CLASSIFIER", "hierarchical").strip().lower() != "catalog"


def _backend() -> str:
    explicit = os.environ.get("ATMA_CLASSIFIER_BACKEND", "").strip()
    if explicit and explicit.lower() not in RETIRED_BACKENDS:
        return explicit
    return DEFAULT_BACKEND


def calibration():
    """The fitted calibration for the configured backend (ATMA_CLASSIFIER_CALIBRATION), or None.

    A file fitted for another scorer is ignored: its map says nothing about this backend's scores.
    """
    path = os.environ.get("ATMA_CLASSIFIER_CALIBRATION", "").strip()
    if not path:
        return None
    try:
        key = (path, os.path.getmtime(path), _backend())
    except OSError:
        print(f"[WARN] classifier calibration not found: {path}")
        return None
    with _lock:
        if key not in _calibration_cache:
            from .classifiers.calibration import Calibration

            try:
                cal = Calibration.load(path)
            except (ValueError, KeyError, TypeError) as exc:
                print(f"[WARN] classifier calibration unreadable ({path}): {exc}")
                cal = None
            if cal is not None and (cal.scorer or "").strip().lower() != key[2].lower():
                print(f"[WARN] classifier calibration is for {cal.scorer!r}, backend is {key[2]!r}: ignored")
                cal = None
            if cal is not None and (cal.tree_id or cal.tree_version):
                active_tid, active_tver = taxonomy.active_tree_identity()
                if cal.tree_id and cal.tree_id != active_tid:
                    print(
                        f"[WARN] classifier calibration is for tree {cal.tree_id!r}, "
                        f"active tree is {active_tid!r}: ignored"
                    )
                    cal = None
                elif cal.tree_version and active_tver and cal.tree_version != active_tver:
                    print(
                        f"[WARN] classifier calibration is for tree version {cal.tree_version!r}, "
                        f"active version is {active_tver!r}: ignored"
                    )
                    cal = None
            _calibration_cache.clear()
            _calibration_cache[key] = cal
        return _calibration_cache[key]


def min_confidence() -> float:
    """The auto-tag gate: ATMA_AUTOTAG_MIN_CONFIDENCE, else the calibration's fitted gate, else 0.65."""
    raw = os.environ.get("ATMA_AUTOTAG_MIN_CONFIDENCE", "").strip()
    value = DEFAULT_MIN_CONFIDENCE
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = DEFAULT_MIN_CONFIDENCE
    else:
        cal = calibration()
        if cal is not None and cal.min_confidence is not None:
            value = cal.min_confidence
    return max(0.0, min(1.0, value))


@dataclass(frozen=True)
class Route:
    classifier: str
    method: str
    confidence: float
    paths: list[dict[str, Any]] = field(default_factory=list)
    abstain_reason: str | None = None
    hint_conflict: bool = False
    suggested_secondary: list[dict[str, Any]] = field(default_factory=list)
    kind: str = "task"  # "errand": not growth, never linked to the Soul Tree
    errand: dict[str, Any] | None = None  # the errand detector's evidence, when it ran
    compound: dict[str, Any] | None = None  # per-clause outcome for a compound title

    @property
    def is_errand(self) -> bool:
        return self.kind == "errand"

    @property
    def confident(self) -> bool:
        return (
            bool(self.paths)
            and self.method != "needs_context"
            and not self.hint_conflict
            and self.confidence >= min_confidence()
        )

    def snapshot(self) -> dict[str, Any]:
        """The fields a classification snapshot records about this route."""
        out: dict[str, Any] = {"classifier": self.classifier, "classifier_method": self.method,
                               "confidence": round(self.confidence, 4)}
        if self.abstain_reason:
            out["abstain_reason"] = self.abstain_reason
        if self.hint_conflict:
            out["hint_conflict"] = True
        if self.paths:
            out["paths" if self.confident else "suggestion"] = self.paths
        if self.suggested_secondary:
            out["secondary_suggestions"] = self.suggested_secondary
        out["kind"] = self.kind
        if self.errand:
            out["errand"] = self.errand
        if self.compound:
            out["compound"] = self.compound
        return out


def _settings() -> tuple:
    active_tid, active_tver = taxonomy.active_tree_identity()
    return (
        _backend(),
        nlp_dir(),
        index_cache_dir(),
        taxonomy.second_homes_enabled(),
        os.environ.get("ATMA_SOUL_TREE_PATH", "").strip(),
        os.environ.get("ATMA_SOUL_TREE_PACK", "").strip(),
        os.environ.get("ATMA_SOUL_TREE_REGISTRY", "").strip(),
        active_tid,
        active_tver,
    )


def _load_feedback_memory(encoder: Any, tree: Any) -> Any:
    """Build ``DynamicKNNMemory`` seeded safely from Postgres ``classification_feedback``."""
    from .classifiers.memory import DynamicKNNMemory, FeedbackMemoryStore

    store = FeedbackMemoryStore()
    try:
        from .db import db

        store.load_from_postgres(db, tree=tree, limit=2000)
    except Exception:
        # DB-free probes, unit tests without Postgres, or unmigrated DBs keep empty memory cleanly.
        pass
    return DynamicKNNMemory(store=store, encoder=encoder)


def _build_flat_fusion(tree: Any, ndir: str, cdir: str) -> tuple[Any, Any]:
    """Construct the default backend with the owner's corrections and the optional decider."""
    from .classifiers.decider import LocalDecider
    from .classifiers.flat_fusion import FlatFusionClassifier

    try:
        decider = LocalDecider.from_env()
    except ValueError as exc:  # a bad address turns the decider off, never routing
        print(f"[WARN] {exc}")
        decider = None
    classifier = FlatFusionClassifier(nlp_dir=ndir or None, cache_dir=cdir or None, decider=decider)
    memory = _load_feedback_memory(classifier.encoder, tree)
    classifier.memory = memory
    return classifier, memory


def _load():
    """The configured classifier and Soul Tree, built once per configuration."""
    cal = calibration()
    key = (*_settings(), cal)
    with _lock:
        if key in _cache:
            return _cache[key]
        from .classifiers import HierarchicalClassifier, LocalHybridScorer, SoulTreeView, get_classifier
        from .classifiers.calibration import CalibratedClassifier

        backend, ndir, cdir, multi_root, tree_path, *_rest = key
        wanted = os.environ.get("ATMA_CLASSIFIER_BACKEND", "").strip()
        if wanted.lower() in RETIRED_BACKENDS:
            print(f"[WARN] classifier backend {wanted!r} was removed: using {backend!r}")
        tree = SoulTreeView.load_default(tree_path or None)
        local_kwargs = {"nlp_dir": ndir} if ndir else {}
        memory = None

        if backend in ("flat_fusion", "flat-fusion"):
            classifier, memory = _build_flat_fusion(tree, ndir, cdir)
        elif backend == "local":
            classifier = HierarchicalClassifier("local", multi_root=multi_root, **local_kwargs)
        elif backend in ("decision", "llm"):
            # A remote backend that is down falls back to the offline scorer, never to nothing.
            classifier = HierarchicalClassifier(backend, multi_root=multi_root,
                                                fallback_scorer=LocalHybridScorer(**local_kwargs))
        else:
            extra_kwargs = dict(local_kwargs)
            if cdir:
                extra_kwargs["cache_dir"] = cdir
            classifier = None
            for attempt in (extra_kwargs, local_kwargs, {}):
                try:
                    classifier = get_classifier(backend, **attempt)
                    break
                except TypeError:
                    continue
            if classifier is None:
                classifier = get_classifier(backend)

        if cal is not None:
            # Remaps only results this backend's scorer produced; a fallback keeps its own scale.
            classifier = CalibratedClassifier(classifier, cal)
        _cache.clear()
        _memory_cache.clear()
        _cache[key] = (classifier, tree)
        if memory is not None:
            _memory_cache[key] = memory
        return classifier, tree


def reset() -> None:
    """Forget the cached classifier and episodic memory (tests, or after Soul Tree changes)."""
    with _lock:
        _cache.clear()
        _memory_cache.clear()
        _calibration_cache.clear()
        _errand_cache.clear()


def errands_enabled() -> bool:
    return os.environ.get("ATMA_ERRANDS", "1").strip() != "0"


def _encoder_of(classifier: Any) -> Any:
    """The sentence encoder a loaded classifier already holds, so errands reuse it."""
    seen = set()
    stack = [classifier]
    while stack:
        obj = stack.pop()
        if obj is None or id(obj) in seen:
            continue
        seen.add(id(obj))
        enc = getattr(obj, "_bi_encoder", None)
        if enc is not None and hasattr(enc, "encode"):
            return enc
        stack.extend(getattr(obj, name, None) for name in ("inner", "classifier", "base"))
    return None


def _owner_errands() -> list[str]:
    """Titles the owner marked as errands (latest feedback per task), best-effort."""
    try:
        from .db import db

        rows = db.query(
            """SELECT DISTINCT ON (cf.task_id) cf.kind, cf.corrected_category, t.title,
                      COALESCE(t.description,'') AS description
               FROM classification_feedback cf JOIN tasks t ON t.id=cf.task_id
               WHERE t.category='errand'
               ORDER BY cf.task_id, cf.created_at DESC, cf.id DESC LIMIT 2000""")
    except Exception:
        return []
    from .classifiers.errand import task_text

    return [task_text(r["title"], r["description"]) for r in rows or ()
            if r.get("corrected_category") == "errand" and r.get("kind") not in HISTORY_ONLY_KINDS]


def errand_detector() -> Any:
    """The errand detector for the configured classifier and Soul Tree, built once."""
    classifier, tree = _load()
    key = (id(classifier), id(tree))
    with _lock:
        if key in _errand_cache:
            return _errand_cache[key]
    from .classifiers.errand import ErrandDetector, growth_anchors

    encoder = _encoder_of(classifier)
    if encoder is None:
        ndir = nlp_dir()
        if _has_onnx_assets(ndir):
            try:
                from .classifiers.flat_discriminative import ONNXTextEncoder

                encoder = ONNXTextEncoder(ndir)
            except Exception as exc:
                print(f"[WARN] errand encoder unavailable, using hashing: {exc}")
    if encoder is None:
        from .classifiers.memory import HashingTextEncoder

        encoder = HashingTextEncoder()
    detector = ErrandDetector(encoder, growth=growth_anchors(tree), cache_dir=index_cache_dir() or None)
    detector.add_prototypes(_owner_errands())
    with _lock:
        _errand_cache.clear()
        _errand_cache[key] = detector
    return detector


def teach_errand(title: str, description: str | None = "") -> None:
    """Add an owner-confirmed errand to the live detector (no retraining)."""
    with _lock:
        detectors = list(_errand_cache.values())
    from .classifiers.errand import task_text

    for detector in detectors:
        try:
            detector.add_prototypes([task_text(title, description or "")])
        except Exception:
            continue


def _notify_memory_feedback(
    title: str,
    description: str,
    paths: list[dict[str, Any]],
    *,
    kind: str,
    corrected_category: str | None = None,
) -> None:
    """Immediately append an owner correction/confirmation into any live cached DynamicKNNMemory."""
    clean_title = (title or "").strip()
    if not clean_title:
        return
    parsed_paths = [
        (str(item["category"]).strip().lower(), tuple(item["path"]))
        for item in paths
        if isinstance(item, dict) and item.get("category") and item.get("path")
    ]
    expect_abstain = (corrected_category in ("unclassified", "errand") and not parsed_paths)
    if not parsed_paths and not expect_abstain:
        return
    with _lock:
        memories = list(_memory_cache.values())
    for memory in memories:
        try:
            memory.add_correction(
                clean_title,
                description=description or "",
                paths=parsed_paths,
                kind=kind,
                expect_abstain=expect_abstain,
                persist=False,
            )
        except Exception:
            continue


def _top_candidates(result: Any, tree: Any, *, limit: int) -> list[dict[str, Any]]:
    """The best nodes of a whole-tree ranking, read from the classifier's trace."""
    scores: dict[str, float] = {}
    for step in reversed(result.trace):
        if step.scope == "flat_multilabel" and step.scores:
            scores = dict(step.scores)
            break
    out: list[dict[str, Any]] = []
    for node_id, score in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]:
        node = tree.get_node(node_id)
        if node is not None:
            out.append({"node_id": node.id, "category": node.category, "path": list(node.path),
                        "score": round(float(score), 4)})
    return out


def _borderline_suggestions(
    result: Any,
    tree: Any,
    *,
    root_hint: str | None = None,
    limit: int = 2,
) -> list[dict[str, Any]]:
    """Extract non-redundant 1-tap UI suggestion paths from a ``needs_context`` result."""
    if result.abstain_reason in _NON_SUGGESTABLE_ABSTAIN_REASONS:
        return []
    raw_cands = _top_candidates(result, tree, limit=6)
    if not raw_cands:
        return []

    filtered = [
        c for c in raw_cands
        if float(c.get("score") or 0.0) >= SUGGESTION_MIN_SCORE
        and (not root_hint or c.get("category") == root_hint)
    ]
    if not filtered:
        return []

    # Prefer the most specific node when an ancestor and descendant share the same propagated score.
    filtered.sort(key=lambda c: (-float(c["score"]), -len(c["path"]), c["node_id"]))
    chosen: list[dict[str, Any]] = []
    for cand in filtered:
        cand_path = tuple(cand["path"])
        cand_cat = cand["category"]
        redundant = False
        for prev in chosen:
            if prev["category"] != cand_cat:
                continue
            prev_path = tuple(prev["path"])
            if prev_path[: len(cand_path)] == cand_path or cand_path[: len(prev_path)] == prev_path:
                redundant = True
                break
        if redundant:
            continue
        chosen.append(
            {
                "category": cand_cat,
                "path": list(cand_path),
                "node_id": cand["node_id"],
                "confidence": round(float(cand["score"]), 4),
            }
        )
        if len(chosen) >= limit:
            break
    return chosen


def route(title: str, description: str | None = "", hint: str | None = None, *,
          errands: bool | None = None) -> Route | None:
    """Classify a task: Soul Tree paths, or an errand; None when routing is off or fails.

    ``errands=False`` asks only the Soul Tree question (the owner said this is growth).
    """
    tree_route = _route_tree(title, description, hint)
    if tree_route is None or not (errands if errands is not None else errands_enabled()):
        return tree_route
    try:
        return _dharma(tree_route, title, description or "", hint)
    except Exception as exc:  # errand detection must never block capture
        print(f"[WARN] errand detection failed: {exc}")
        return tree_route


def _errand_route(base: Route, evidence: dict[str, Any], compound: dict[str, Any] | None = None) -> Route:
    return Route(classifier=base.classifier, method="errand", confidence=round(evidence["margin"], 4),
                 kind="errand", errand=evidence, compound=compound)


def _dharma(base: Route, title: str, description: str, hint: str | None) -> Route:
    """Growth, compound growth, or errand, for a routed task (see the module docstring)."""
    from .classifiers.errand import clauses, is_underspecified

    if base.method == "needs_context" and base.abstain_reason in ("question", "negated_intent"):
        return base
    # A root hint is the owner saying "this is growth, in this root": never file it as an errand.
    allow_errand = not hint
    detector = errand_detector()
    score = detector.score(title, description)
    evidence = score.snapshot()
    if base.confident:
        if allow_errand and detector.is_errand(score, abstain_reason=None, confident=True):
            return _errand_route(base, {**evidence, "overrode": base.paths[0].get("node_id")})
        return base

    parts = clauses(title)
    compound = None
    errand_parts: set[str] = set()
    if parts:
        routed = [(part, _route_tree(part, "", hint)) for part in parts]
        growth = [(part, r) for part, r in routed if r is not None and r.confident]
        errand_parts = {part for part, r in routed if not (r is not None and r.confident)
                        and detector.is_errand(detector.score(part), abstain_reason=None, confident=False)}
        sure = [r.paths[0] for _, r in growth]

        def agrees(r: Route | None) -> bool:
            # An unsure clause whose best guess lies on a confident clause's branch adds nothing new.
            guess = r.paths[0] if r is not None and r.paths else None
            return bool(guess) and any(
                guess["category"] == p["category"]
                and (list(guess["path"][: len(p["path"])]) == list(p["path"])
                     or list(p["path"][: len(guess["path"])]) == list(guess["path"]))
                for p in sure)

        agreeing = {part for part, r in routed if not (r is not None and r.confident) and agrees(r)}
        compound = {"clauses": [
            {"text": part, "confident": bool(r and r.confident), "errand": part in errand_parts,
             "path": (r.paths[0]["category"] + "/" + "/".join(r.paths[0]["path"])) if r and r.confident else None}
            for part, r in routed]}
        # Tag only when every clause is accounted for: growth the tree is sure of, an errand, or a
        # guess on the same branch. A clause that points elsewhere may be the real intent, so the
        # task waits for the owner.
        if growth and len(growth) + len(errand_parts | agreeing) == len(parts):
            # Title order: the first growth clause is the primary tag, a second one rides along
            # (the same two-tag limit as multi-root routing).
            part, first = growth[0]
            paths = [first.paths[0]]
            for _, other in growth[1:]:
                if len(paths) < 2 and other.paths[0].get("node_id") not in {p.get("node_id") for p in paths}:
                    paths.append(other.paths[0])
            return Route(classifier=first.classifier, method="compound", confidence=first.confidence,
                         paths=paths, hint_conflict=first.hint_conflict, kind="task",
                         errand=evidence, compound={**compound, "chosen": [p for p, _ in growth][:2]})

    if not allow_errand or is_underspecified(title, description):
        return replace(base, compound=compound) if compound else base
    if parts:
        # Several activities: an errand only if every one of them is. One growth-looking clause
        # ("..., then call grandma") is enough to keep the task out of the errand list.
        if len(errand_parts) == len(parts):
            return _errand_route(base, {**evidence, "by_clauses": True}, compound)
    elif detector.is_errand(score, abstain_reason=base.abstain_reason, confident=False):
        return _errand_route(base, evidence, compound)
    return replace(base, errand=evidence, compound=compound)


def _route_tree(title: str, description: str | None = "", hint: str | None = None) -> Route | None:
    """Classify a task against the Soul Tree; None when routing is off or the classifier fails."""
    if not enabled() or not (title or "").strip():
        return None
    title, clean_desc = taxonomy.strip_sample_noise(title, description)
    description = clean_desc
    if title.strip().endswith("?"):
        # A question ("Pay rent?") states no intention yet; it waits for the owner.
        return Route(classifier="router", method="needs_context", confidence=0.0, abstain_reason="question")
    if taxonomy.declines_activity(title):
        return Route(classifier="router", method="needs_context", confidence=0.0, abstain_reason="negated_intent")
    try:
        classifier, tree = _load()
        root_hint = hint if hint in tree.roots else None
        # The hint is a constraint, not evidence: passing it would score the root 1.0 and inflate the
        # confidence of a weak branch match. Classify freely, then require agreement with the hint.
        result = classifier.classify(title=title, description=description or "", hint=None, tree=tree)
    except Exception as exc:  # routing must never block capture
        print(f"[WARN] Soul Tree routing failed: {exc}")
        return None
    paths = [
        {"category": category, "path": path, "node_id": node_id, "confidence": round(conf, 4)}
        for category, path, node_id, conf in (result.all_paths() if hasattr(result, "all_paths") else
                                               ([(result.category, list(result.path), result.node_id,
                                                  float(result.confidence))] if result.path else []))
    ]
    # Treat backend output as a prediction. Only the active tree supplies node identities.
    # Never promote a secondary guess when the primary is unknown.
    known = []
    for index, item in enumerate(paths):
        node = tree.find_by_path(item["category"], item["path"])
        if node is None:
            if index == 0:
                return Route(classifier=getattr(classifier, "name", type(classifier).__name__),
                             method="needs_context", confidence=0.0, abstain_reason="unknown_tree_path")
            continue
        known.append({**item, "node_id": node.id})
    paths = known
    suggested_secondary: list[dict[str, Any]] = []

    if not paths and result.method == "needs_context":
        # Surface borderline top candidates as non-auto-tagged 1-tap UI suggestions
        # while keeping method="needs_context" so Route.confident stays strictly False.
        cands = _borderline_suggestions(result, tree, root_hint=root_hint, limit=MAX_SUGGESTIONS)
        if cands:
            paths = [cands[0]]
            suggested_secondary = cands[1:]
        return Route(
            classifier=getattr(classifier, "name", type(classifier).__name__),
            method="needs_context",
            confidence=float(paths[0]["confidence"]) if paths else 0.0,
            paths=paths,
            abstain_reason=result.abstain_reason,
            hint_conflict=False,
            suggested_secondary=suggested_secondary,
        )

    conflict = bool(root_hint and paths and paths[0]["category"] != root_hint)
    if root_hint and not conflict:
        paths = [p for p in paths if p["category"] == root_hint] + [p for p in paths if p["category"] != root_hint]

    # Gate every secondary tag independently against the calibrated threshold so a weak
    # secondary tag can never ride along blindly on a confident primary tag.
    gate = min_confidence()
    if len(paths) > 1:
        primary = paths[0]
        kept_secondary: list[dict[str, Any]] = []
        for item in paths[1:]:
            if float(item.get("confidence", 0.0)) >= gate:
                kept_secondary.append(item)
            else:
                suggested_secondary.append(item)
        paths = [primary, *kept_secondary]

    # A second home is written in the tree by a person, so it needs no score of its own: it is as sure
    # as the primary. It takes the one spare place before a guessed second tag does.
    if paths and _settings()[3]:
        home = tree.second_home(paths[0]["node_id"])
        if home is not None:
            rest = [p for p in paths[1:] if p["node_id"] != home.id]
            paths = [paths[0], {"category": home.category, "path": list(home.path), "node_id": home.id,
                                "confidence": paths[0]["confidence"], "source": "also_in"}]
            suggested_secondary = [p for p in (*rest, *suggested_secondary) if p["node_id"] != home.id]

    if paths and result.confidence < gate:
        shown = {p["node_id"] for p in (*paths, *suggested_secondary)}
        more = _borderline_suggestions(result, tree, root_hint=root_hint, limit=MAX_SUGGESTIONS)
        suggested_secondary += [c for c in more if c["node_id"] not in shown]
        suggested_secondary = suggested_secondary[: MAX_SUGGESTIONS - len(paths)]

    return Route(
        classifier=getattr(classifier, "name", type(classifier).__name__),
        method=result.method,
        confidence=float(result.confidence) if paths else 0.0,
        paths=paths,
        abstain_reason=result.abstain_reason,
        hint_conflict=conflict,
        suggested_secondary=suggested_secondary,
    )


def _tags_has_tree_columns(cur) -> bool:
    cur.execute(
        "SELECT COUNT(*) AS n FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'tags' "
        "AND column_name IN ('tree_id', 'node_id', 'retired_at')"
    )
    row = cur.fetchone()
    return int(row["n"] if isinstance(row, dict) else row[0]) == 3


def resolve_tree_tag(
    cur,
    category: str,
    path: list[str],
    *,
    create: bool = True,
    tree_id: str | None = None,
) -> int | None:
    """The tag id for a Soul Tree path, creating governed (not auto) tags for missing levels.

    Matches each level by normalized name under its parent (scoped by active ``tree_id`` when
    migration 035 columns exist), recording canonical ``node_id`` on created tags.
    With ``create=False`` it only reads, and returns None when a level is missing.
    """
    from .governance import normalized

    def _slug(seg: str) -> str:
        import re
        return re.sub(r"[^a-z0-9]+", "-", str(seg).strip().lower()).strip("-")

    has_tree_cols = _tags_has_tree_columns(cur)
    active_tid = (tree_id or taxonomy.active_tree_identity()[0]).strip() if has_tree_cols else None
    parent = None
    slug_parts = [category.strip().lower()]
    for name in path:
        seg_slug = _slug(name)
        if seg_slug:
            slug_parts.append(seg_slug)
        node_id = "/".join(slug_parts) if len(slug_parts) >= 2 else None
        if has_tree_cols:
            cur.execute(
                "SELECT id,name FROM tags WHERE tree_id=%s AND category=%s "
                "AND parent_tag_id IS NOT DISTINCT FROM %s AND retired_at IS NULL ORDER BY id",
                (active_tid, category, parent),
            )
        else:
            cur.execute(
                "SELECT id,name FROM tags WHERE category=%s AND parent_tag_id IS NOT DISTINCT FROM %s ORDER BY id",
                (category, parent),
            )
        match = next((row["id"] for row in cur.fetchall() if normalized(row["name"]) == normalized(name)), None)
        if match is None:
            if not create:
                return None
            if has_tree_cols:
                cur.execute(
                    "INSERT INTO tags(name,category,parent_tag_id,auto_created,tree_id,node_id) "
                    "VALUES (%s,%s,%s,false,%s,%s) RETURNING id",
                    (name, category, parent, active_tid, node_id),
                )
            else:
                cur.execute(
                    "INSERT INTO tags(name,category,parent_tag_id,auto_created) VALUES (%s,%s,%s,false) RETURNING id",
                    (name, category, parent),
                )
            match = cur.fetchone()["id"]
        parent = match
    return parent


def find_tree_tag(cur, category: str, path: list[str]) -> int | None:
    """The existing tag id for a Soul Tree path, or None. Never writes."""
    return resolve_tree_tag(cur, category, path, create=False)


def tree_has_path(category: str, path: list[str]) -> bool:
    """Whether the configured Soul Tree (ATMA_SOUL_TREE_PATH) has this exact path.

    Loads only the tree, not the classifier, so a request can afford it.
    """
    from .classifiers import SoulTreeView

    if not isinstance(category, str) or not isinstance(path, list) or not path:
        return False
    if not all(isinstance(name, str) and name.strip() for name in path):
        return False
    tree = SoulTreeView.load_default(os.environ.get("ATMA_SOUL_TREE_PATH", "").strip() or None)
    return tree.find_by_path(category, path) is not None


def tree_view():
    """The configured Soul Tree without the classifier, or None when it can't be read."""
    from .classifiers import SoulTreeView

    try:
        return SoulTreeView.load_default(os.environ.get("ATMA_SOUL_TREE_PATH", "").strip() or None)
    except Exception:
        return None


def second_home(category: str, path: list[str], *, tree=None):
    """The node in another root that a task on this Soul Tree path also belongs to, or None.

    The same rule whoever chose the node: Atma, the activity catalog, or the owner by hand.
    """
    if not path or not taxonomy.second_homes_enabled():
        return None
    tree = tree or tree_view()
    if tree is None:  # an unreadable tree must not stop the owner choosing a node
        return None
    node = tree.find_by_path(str(category), list(path))
    return tree.second_home(node.id) if node is not None else None


def tag_path(cur, tag_id: int) -> tuple[str | None, list[str]]:
    """(category, names from the root) for a tag id."""
    cur.execute(
        """WITH RECURSIVE up AS (
               SELECT id,name,category,parent_tag_id,0 AS depth FROM tags WHERE id=%s
               UNION ALL SELECT t.id,t.name,t.category,t.parent_tag_id,up.depth+1
               FROM tags t JOIN up ON t.id=up.parent_tag_id)
           SELECT name,category FROM up ORDER BY depth DESC""",
        (tag_id,),
    )
    rows = cur.fetchall()
    return (rows[-1]["category"] if rows else None), [r["name"] for r in rows]


# classification_feedback kinds that are history, not owner labels: Atma classifying a task again
# (resuggest) and the owner removing its node (cleared). Training and live memory skip them, and
# each still supersedes the task's older labels.
HISTORY_ONLY_KINDS = frozenset({"resuggest", "cleared"})


def tag_paths_for(cur, tag_ids) -> list[dict[str, Any]]:
    """``[{tag_id, category, path}]`` for tag ids, the shape classification_feedback stores."""
    paths = []
    for tag_id in tag_ids or []:
        category, names = tag_path(cur, tag_id)
        paths.append({"tag_id": tag_id, "category": category, "path": names})
    return paths


def record_feedback(cur, task_id: int, previous: dict | None, *, kind: str,
                    corrected_tag_ids: list[int] | None = None, corrected_category: str | None = None,
                    source: str = "owner", actor: str | None = None,
                    previous_tag_ids: list[int] | None = None) -> None:
    """Append one classification change to classification_feedback, the task's history.

    Owner labels (correction, confirmation, manual, category) also feed live kNN memory; the
    history-only kinds (resuggest, cleared) do not. ``previous_tag_ids`` are the tags linked before
    the change and ``actor`` says who made it.
    """
    from psycopg2.extras import Json

    paths = tag_paths_for(cur, corrected_tag_ids)
    resolved_category = corrected_category or (paths[0]["category"] if paths else None)
    cur.execute(
        """INSERT INTO classification_feedback(task_id,kind,predicted,corrected_category,corrected_paths,source,
                                               actor,previous_paths)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (task_id, kind, Json(previous) if previous else None,
         resolved_category, Json(paths), source, actor, Json(tag_paths_for(cur, previous_tag_ids))),
    )
    if kind in HISTORY_ONLY_KINDS:
        return
    # Feed live in-process DynamicKNNMemory immediately (zero retraining).
    try:
        cur.execute("SELECT title, COALESCE(description, '') AS description FROM tasks WHERE id=%s", (task_id,))
        row = cur.fetchone()
        if row:
            _notify_memory_feedback(
                row["title"],
                row["description"],
                paths,
                kind=kind,
                corrected_category=resolved_category,
            )
    except Exception:
        pass

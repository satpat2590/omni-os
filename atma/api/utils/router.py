"""Route a task to Soul Tree tag paths with the Odin / hierarchical classifier.

Capture (``governance.selection``), live preview (``governance.preview``), and the daily
pass (``daily.run``) call :func:`route` when the exact catalog lookup finds nothing. A
confident route at or above the auto-tag gate links its governed Soul Tree tags; a weaker
one (or a ``needs_context`` route with borderline top candidates) is kept on the task as
a ``suggestion`` and the task stays ``pending`` for the daily pass, a stronger backend,
or 1-tap owner confirmation.

When local ONNX assets are present (via ``ATMA_CLASSIFIER_NLP_DIR`` or auto-discovered
``.omni-local/nlp``), the default backend automatically selects Odin's
``dual-system`` (``CoarseToFineGraphClassifier`` with disk-persisted ``GraphSubtreeIndex``
+ ``DynamicKNNMemory`` fed from ``classification_feedback`` + bundled ``dev_cal`` Platt
calibration), falling back cleanly to the offline ``local`` backend when ONNX assets
are absent.

Configuration (environment, neutral defaults):
    ATMA_CLASSIFIER                 ``hierarchical`` (default) or ``catalog`` (exact catalog only)
    ATMA_CLASSIFIER_BACKEND         auto (``dual-system`` when ONNX present, else ``local``),
                                    or explicit ``local``, ``dual-system``, ``coarse_to_fine``,
                                    ``onnx_flat``, ``decision``, ``llm``, ``hosted``, ``module:Class``
    ATMA_CLASSIFIER_NLP_DIR         ONNX encoder/verifier directory (``""`` disables auto-discovery)
    ATMA_CLASSIFIER_INDEX_CACHE_DIR disk cache directory for persisted ``GraphSubtreeIndex``
    ATMA_AUTOTAG_MIN_CONFIDENCE     link tags at or above this confidence (default 0.65)
    ATMA_CLASSIFIER_MULTI_ROOT      ``1`` (default) lets a task carry tags in two roots
    ATMA_SOUL_TREE_PATH             the Soul Tree YAML (see ``SoulTreeView.load_default``)
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_MIN_CONFIDENCE = 0.65
SUGGESTION_MIN_SCORE = 0.25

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
    """Disk cache directory for ``GraphSubtreeIndex`` persistence, or '' when disabled."""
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
    if explicit:
        return explicit
    if _has_onnx_assets(nlp_dir()):
        return "dual-system"
    return "local"


def _calibration_matches_backend(cal_scorer: str, backend: str) -> bool:
    cs = (cal_scorer or "").strip().lower()
    bk = (backend or "").strip().lower()
    if cs == bk:
        return True
    if bk in ("dual-system", "dual_system") and cs in (
        "dual-system",
        "dual_system",
        "coarse_to_fine",
        "coarse-to-fine",
        "coarse_to_fine:onnx",
    ):
        return True
    if bk in ("coarse_to_fine", "coarse-to-fine", "graph_filter", "graph-filter") and cs in (
        "coarse_to_fine",
        "coarse-to-fine",
        "coarse_to_fine:onnx",
    ):
        return True
    return False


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
            if cal is not None and not _calibration_matches_backend(cal.scorer, key[2]):
                print(f"[WARN] classifier calibration is for {cal.scorer!r}, backend is {key[2]!r}: ignored")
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
        return out


def _settings() -> tuple:
    return (
        _backend(),
        nlp_dir(),
        index_cache_dir(),
        os.environ.get("ATMA_CLASSIFIER_MULTI_ROOT", "1").strip() != "0",
        os.environ.get("ATMA_SOUL_TREE_PATH", "").strip(),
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


def _build_dual_system(tree: Any, ndir: str, cdir: str, cal: Any) -> tuple[Any, Any]:
    """Construct Odin ``DualSystemClassifier`` with persisted ``CoarseToFineGraphClassifier`` + kNN."""
    from .classifiers.coarse_to_fine import CoarseToFineGraphClassifier
    from .classifiers.dual_system import DualSystemClassifier

    s1 = CoarseToFineGraphClassifier(
        nlp_dir=ndir or None,
        cache_dir=cdir or None,
    )
    s1._ensure_models()
    memory = _load_feedback_memory(s1._bi_encoder, tree)
    classifier = DualSystemClassifier(
        system1=s1,
        memory=memory,
        calibration=cal,
        auto_calibration=True,
    )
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
        from .classifiers.coarse_to_fine import CoarseToFineGraphClassifier
        from .classifiers.dual_system import DualSystemClassifier

        backend, ndir, cdir, multi_root, tree_path, _ = key
        tree = SoulTreeView.load_default(tree_path or None)
        local_kwargs = {"nlp_dir": ndir} if ndir else {}
        memory = None

        if backend in ("dual-system", "dual_system"):
            classifier, memory = _build_dual_system(tree, ndir, cdir, cal)
        elif backend in ("coarse_to_fine", "coarse-to-fine", "graph_filter", "graph-filter"):
            classifier = CoarseToFineGraphClassifier(
                nlp_dir=ndir or None,
                cache_dir=cdir or None,
            )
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

        if cal is not None and not isinstance(classifier, DualSystemClassifier):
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
    expect_abstain = (corrected_category == "unclassified" and not parsed_paths)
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
    from .classifiers.dual_system import top_candidates_from_result

    raw_cands = top_candidates_from_result(result, tree, limit=6)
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


def route(title: str, description: str | None = "", hint: str | None = None) -> Route | None:
    """Classify a task against the Soul Tree; None when routing is off or the classifier fails."""
    if not enabled() or not (title or "").strip():
        return None
    if title.strip().endswith("?"):
        # A question ("Pay rent?") states no intention yet; it waits for the owner.
        return Route(classifier="router", method="needs_context", confidence=0.0, abstain_reason="question")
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
    suggested_secondary: list[dict[str, Any]] = []

    if not paths and result.method == "needs_context":
        # Surface borderline top candidates as non-auto-tagged 1-tap UI suggestions
        # while keeping method="needs_context" so Route.confident stays strictly False.
        cands = _borderline_suggestions(result, tree, root_hint=root_hint, limit=2)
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

    return Route(
        classifier=getattr(classifier, "name", type(classifier).__name__),
        method=result.method,
        confidence=float(result.confidence) if paths else 0.0,
        paths=paths,
        abstain_reason=result.abstain_reason,
        hint_conflict=conflict,
        suggested_secondary=suggested_secondary,
    )


def resolve_tree_tag(cur, category: str, path: list[str], *, create: bool = True) -> int | None:
    """The tag id for a Soul Tree path, creating governed (not auto) tags for missing levels.

    Matches each level by normalized name under its parent, the same key ``atma tree sync`` uses.
    With ``create=False`` it only reads, and returns None when a level is missing.
    """
    from .governance import normalized

    parent = None
    for name in path:
        cur.execute(
            "SELECT id,name FROM tags WHERE category=%s AND parent_tag_id IS NOT DISTINCT FROM %s ORDER BY id",
            (category, parent),
        )
        match = next((row["id"] for row in cur.fetchall() if normalized(row["name"]) == normalized(name)), None)
        if match is None:
            if not create:
                return None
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


def record_feedback(cur, task_id: int, previous: dict | None, *, kind: str,
                    corrected_tag_ids: list[int] | None = None, corrected_category: str | None = None,
                    source: str = "owner") -> None:
    """Append one correction (or confirmation) to classification_feedback and live kNN memory."""
    from psycopg2.extras import Json

    paths = []
    for tag_id in corrected_tag_ids or []:
        category, names = tag_path(cur, tag_id)
        paths.append({"tag_id": tag_id, "category": category, "path": names})
    resolved_category = corrected_category or (paths[0]["category"] if paths else None)
    cur.execute(
        """INSERT INTO classification_feedback(task_id,kind,predicted,corrected_category,corrected_paths,source)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (task_id, kind, Json(previous) if previous else None,
         resolved_category, Json(paths), source),
    )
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

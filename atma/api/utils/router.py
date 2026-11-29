"""Route a task to Soul Tree tag paths with the hierarchical classifier.

Capture (``governance.selection``) and the daily pass (``daily.run``) call :func:`route` when the
exact catalog lookup finds nothing. A route at or above the auto-tag confidence links its tags; a
weaker one is kept on the task as a ``suggestion`` and the task stays ``pending`` for the daily
pass, a stronger backend, or the owner.

Configuration (environment, neutral defaults):
    ATMA_CLASSIFIER               ``hierarchical`` (default) or ``catalog`` (exact catalog matches only)
    ATMA_CLASSIFIER_BACKEND       ``local`` (default, offline), ``decision``, ``llm`` or ``module:Class``
    ATMA_CLASSIFIER_NLP_DIR       optional ONNX encoder directory for the local backend's embedding boost
    ATMA_AUTOTAG_MIN_CONFIDENCE   link tags at or above this confidence (default 0.65)
    ATMA_CLASSIFIER_MULTI_ROOT    ``1`` (default) lets a task carry tags in two roots
    ATMA_SOUL_TREE_PATH           the Soul Tree YAML (see ``SoulTreeView.load_default``)
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any

DEFAULT_MIN_CONFIDENCE = 0.65
_lock = threading.Lock()
_cache: dict[tuple, tuple[Any, Any]] = {}


def enabled() -> bool:
    return os.environ.get("ATMA_CLASSIFIER", "hierarchical").strip().lower() != "catalog"


def _backend() -> str:
    return os.environ.get("ATMA_CLASSIFIER_BACKEND", "local").strip() or "local"


_calibration_cache: dict[tuple, Any] = {}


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
            if cal is not None and cal.scorer != key[2]:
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
        return bool(self.paths) and not self.hint_conflict and self.confidence >= min_confidence()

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
        os.environ.get("ATMA_CLASSIFIER_NLP_DIR", "").strip(),
        os.environ.get("ATMA_CLASSIFIER_MULTI_ROOT", "1").strip() != "0",
        os.environ.get("ATMA_SOUL_TREE_PATH", "").strip(),
    )


def _load():
    """The configured classifier and Soul Tree, built once per configuration."""
    cal = calibration()
    key = (*_settings(), cal)
    with _lock:
        if key in _cache:
            return _cache[key]
        from .classifiers import HierarchicalClassifier, LocalHybridScorer, SoulTreeView, get_classifier
        from .classifiers.calibration import CalibratedClassifier

        backend, nlp_dir, multi_root, tree_path, _ = key
        tree = SoulTreeView.load_default(tree_path or None)
        local_kwargs = {"nlp_dir": nlp_dir} if nlp_dir else {}
        if backend == "local":
            classifier = HierarchicalClassifier("local", multi_root=multi_root, **local_kwargs)
        elif backend in ("decision", "llm"):
            # A remote backend that is down falls back to the offline scorer, never to nothing.
            classifier = HierarchicalClassifier(backend, multi_root=multi_root,
                                                fallback_scorer=LocalHybridScorer(**local_kwargs))
        else:
            try:
                classifier = get_classifier(backend, **local_kwargs)
            except TypeError:
                classifier = get_classifier(backend)
        if cal is not None:
            # Remaps only results this backend's scorer produced; a fallback keeps its own scale.
            classifier = CalibratedClassifier(classifier, cal)
        _cache.clear()
        _cache[key] = (classifier, tree)
        return classifier, tree


def reset() -> None:
    """Forget the cached classifier (tests, or after the Soul Tree file changes)."""
    with _lock:
        _cache.clear()
        _calibration_cache.clear()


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
    conflict = bool(root_hint and paths and paths[0]["category"] != root_hint)
    if root_hint and not conflict:
        paths = [p for p in paths if p["category"] == root_hint] + [p for p in paths if p["category"] != root_hint]

    # Gate every secondary tag independently against the calibrated threshold so a weak
    # secondary tag can never ride along blindly on a confident primary tag.
    gate = min_confidence()
    suggested_secondary: list[dict[str, Any]] = []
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
    """Append one correction (or confirmation) to classification_feedback, the distillation's gold labels."""
    from psycopg2.extras import Json

    paths = []
    for tag_id in corrected_tag_ids or []:
        category, names = tag_path(cur, tag_id)
        paths.append({"tag_id": tag_id, "category": category, "path": names})
    cur.execute(
        """INSERT INTO classification_feedback(task_id,kind,predicted,corrected_category,corrected_paths,source)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (task_id, kind, Json(previous) if previous else None,
         corrected_category or (paths[0]["category"] if paths else None), Json(paths), source),
    )

"""DB-free live classification probe and diagnostic triage engine for Atma's Soul Tree.

Runs a sample task (title + optional description + optional root hint) through:
1. Live instant/capture routing (`taxonomy.lookup` + `router.route`, honoring auto-tag gate)
2. Registered Odin / hierarchical / dual-system classifiers (`get_classifier(...)`)
3. Optional local ONNX dense semantic retrieval against Soul Tree positive node docs

Strictly read-only: never writes to Postgres, never mutates `router._cache`,
and never reads `~/.config/omni/*.env`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from typing import Any, Mapping, Optional, Sequence, Union

from .audit import (
    _dense_cosine,
    _has_onnx_encoder_files,
    _l2_normalize_rows,
    _load_onnx_text_encoder,
    node_positive_doc,
)
from .board_facade import SOUL_TREE_BOARD_DOMAIN, board_add
from .schema import DEFAULT_TREE_PATH, SoulNode, SoulTree, load_tree, resolve_tree_path

DEFAULT_PROBE_BACKENDS: tuple[str, ...] = (
    "instant",
    "flat_fusion",
    "local",
    "coarse_to_fine",
    "dual_system",
    "semantic",
)

FAILURE_MODES: tuple[str, ...] = (
    "correct",
    "missing_soul_tree_node",
    "rubric_or_example_overlap",
    "classifier_issue",
    "calibration_or_threshold",
)

FAILURE_MODE_TO_BOARD_KIND: dict[str, str] = {
    "missing_soul_tree_node": "missing-node",
    "rubric_or_example_overlap": "rubric-overlap",
    "classifier_issue": "classifier-bug",
    "calibration_or_threshold": "calibration",
}

FAILURE_MODE_TO_OWNER_ROLE: dict[str, str] = {
    "missing_soul_tree_node": "soul-tree-curator",
    "rubric_or_example_overlap": "soul-tree-curator",
    "classifier_issue": "classifier-engineer",
    "calibration_or_threshold": "soul-tree-trainer",
}

RATING_CLOSENESS_SCORES: dict[str, Optional[float]] = {
    "exact": 1.0,
    "too_granular_child": 0.70,
    "too_coarse_parent": 0.65,
    "sibling_miss": 0.40,
    "same_root_miss": 0.20,
    "cross_root_miss": 0.0,
    "false_abstain": 0.0,
    "false_positive_ood": 0.0,
    "missing_node": 0.0,
    "unlabeled": None,
}

PROBE_RATINGS: tuple[str, ...] = tuple(RATING_CLOSENESS_SCORES.keys())

GRANULARITY_BUCKETS: tuple[str, ...] = (
    "broad_l1",
    "mid_l2",
    "granular_l3",
    "ood_abstain",
    "unlabeled",
)

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "the",
        "this",
        "to",
        "with",
        "your",
    }
)

GENERIC_ACTION_TOKENS = frozenset(
    {
        "book",
        "books",
        "chapter",
        "chapters",
        "check",
        "complete",
        "course",
        "do",
        "doing",
        "finish",
        "learn",
        "learning",
        "lesson",
        "listen",
        "make",
        "module",
        "notes",
        "page",
        "pages",
        "plan",
        "practice",
        "practicing",
        "read",
        "reading",
        "review",
        "reviewing",
        "schedule",
        "session",
        "start",
        "study",
        "studying",
        "take",
        "update",
        "watch",
        "work",
        "working",
        "write",
        "writing",
    }
)

_ABSTAIN_LITERALS = frozenset({"abstain", "none", "null", "unclassified", "ood"})


def _ensure_api_on_path() -> None:
    api_dir = str(Path(__file__).resolve().parents[1] / "api")
    if api_dir not in sys.path:
        sys.path.insert(0, api_dir)


def _tokenize_raw(text: str) -> list[str]:
    return [tok for tok in _TOKEN_RE.findall((text or "").casefold()) if tok and tok not in _STOPWORDS]


def _resolve_probe_nlp_dir(nlp_dir: Optional[Union[str, Path]] = None) -> Optional[Path]:
    """Locate local ONNX NLP assets (encoder.onnx + tokenizer.json) if installed."""
    if nlp_dir is not None:
        cand = Path(nlp_dir).expanduser()
        return cand.resolve() if _has_onnx_encoder_files(cand) else None

    for env_key in ("ATMA_CLASSIFIER_NLP_DIR", "ATMA_NLP_DIR", "ATMA_TEST_NLP_DIR"):
        raw = (os.environ.get(env_key) or "").strip()
        if raw:
            cand = Path(raw).expanduser()
            if _has_onnx_encoder_files(cand):
                return cand.resolve()

    if os.environ.get("ATMA_DISABLE_DEFAULT_NLP_CACHE", "").strip() == "1":
        return None

    repo_root = Path(__file__).resolve().parents[2]
    candidates: list[Path] = [repo_root / ".omni-local" / "nlp"]
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        raw_common = Path(proc.stdout.strip())
        common_dir = raw_common if raw_common.is_absolute() else (repo_root / raw_common).resolve()
        candidates.append(common_dir.parent / ".omni-local" / "nlp")
    candidates.append(Path.home() / ".cache" / "atma-bakeoff-nlp")

    for cand in candidates:
        if _has_onnx_encoder_files(cand):
            return cand.resolve()
    return None


def _parse_backends(backends: Optional[Union[str, Sequence[str]]]) -> list[str]:
    if backends is None:
        return list(DEFAULT_PROBE_BACKENDS)
    if isinstance(backends, str):
        raw = [part.strip().lower() for part in backends.split(",") if part.strip()]
    else:
        raw = [str(part).strip().lower() for part in backends if str(part).strip()]
    deduped: list[str] = []
    for item in raw:
        if item not in deduped:
            deduped.append(item)
    return deduped or list(DEFAULT_PROBE_BACKENDS)


def _node_path_names(tree: SoulTree, node: SoulNode) -> list[str]:
    by_id = tree.node_map()
    names: list[str] = []
    cur: Optional[SoulNode] = node
    seen: set[str] = set()
    while cur is not None and cur.id not in seen:
        seen.add(cur.id)
        names.append(cur.name)
        cur = by_id.get(cur.parent) if cur.parent else None
    names.reverse()
    return names


def _resolve_node_by_path(tree: SoulTree, category: str, path: Sequence[str]) -> Optional[SoulNode]:
    cat = (category or "").strip().lower()
    target_names = [p.strip().casefold() for p in path if str(p).strip()]
    if not cat or not target_names:
        return None
    for node in tree.nodes:
        if node.category != cat:
            continue
        if [n.casefold() for n in _node_path_names(tree, node)] == target_names:
            return node
    return None


def _parse_expected_target(tree: SoulTree, expected: Optional[str]) -> Optional[dict[str, Any]]:
    if expected is None:
        return None
    raw = expected.strip()
    if not raw:
        return None
    if raw.lower() in _ABSTAIN_LITERALS:
        return {
            "raw": raw,
            "expect_abstain": True,
            "node_id": None,
            "exists": True,
            "category": "unclassified",
            "path": [],
        }

    by_id = tree.node_map()
    lowered = raw.lower()
    if lowered in by_id:
        node = by_id[lowered]
        return {
            "raw": raw,
            "expect_abstain": False,
            "node_id": node.id,
            "exists": True,
            "category": node.category,
            "path": _node_path_names(tree, node),
        }

    # Accept display path format like "mental/Reading and Research" or "Mental -> Reading and Research"
    parts = [p.strip() for p in re.split(r"\s*(?:/|->|→)\s*", raw) if p.strip()]
    if len(parts) >= 2 and parts[0].lower() in tree.roots:
        node = _resolve_node_by_path(tree, parts[0].lower(), parts[1:])
        if node is not None:
            return {
                "raw": raw,
                "expect_abstain": False,
                "node_id": node.id,
                "exists": True,
                "category": node.category,
                "path": _node_path_names(tree, node),
            }

    # Accept bare root category format like "mental"
    if len(parts) == 1 and parts[0].lower() in tree.roots:
        return {
            "raw": raw,
            "expect_abstain": False,
            "node_id": None,
            "root_only": True,
            "exists": True,
            "category": parts[0].lower(),
            "path": [],
        }

    return {
        "raw": raw,
        "expect_abstain": False,
        "node_id": lowered if "/" in lowered else None,
        "exists": False,
        "category": parts[0].lower() if parts and parts[0].lower() in tree.roots else None,
        "path": parts[1:] if len(parts) >= 2 else [],
    }


def _extract_top_competitors(trace: Sequence[Mapping[str, Any]], *, limit: int = 5) -> list[dict[str, Any]]:
    competitors: list[dict[str, Any]] = []
    for step in reversed(trace):
        scores = step.get("scores")
        if isinstance(scores, Mapping) and scores:
            ranked = sorted(
                ((str(k), float(v)) for k, v in scores.items()),
                key=lambda kv: (-kv[1], kv[0]),
            )
            for label, val in ranked[:limit]:
                competitors.append(
                    {
                        "label": label,
                        "score": round(val, 4),
                        "level": step.get("level"),
                        "scope": step.get("scope"),
                    }
                )
            break
    return competitors


@dataclass
class _ProbeContext:
    """Session-scoped cache reused across all cases in :func:`probe_suite`."""

    resolved_tree_path: Path
    tree: SoulTree
    is_default_tree: bool
    by_id: dict[str, SoulNode]
    tree_view: Any
    explicit_nlp: Optional[Path]
    resolved_nlp: Optional[Path]
    node_tokens_map: dict[str, set[str]] = field(default_factory=dict)
    idf_df: dict[str, int] = field(default_factory=dict)
    classifiers: dict[tuple[Any, ...], Any] = field(default_factory=dict)
    instant_clf: Any = None
    instant_clf_loaded: bool = False
    instant_gate: Optional[float] = None
    instant_cal: Any = None
    instant_cal_loaded: bool = False
    activity_catalog: Any = None
    activity_catalog_loaded: bool = False
    onnx_encoder: Any = None
    onnx_encoder_failed: Optional[str] = None
    semantic_index: dict[Optional[str], tuple[list[SoulNode], Any]] = field(default_factory=dict)
    _router_cache_saved: Optional[dict[Any, Any]] = None
    _router_cal_cache_saved: Optional[dict[Any, Any]] = None

    def ensure_lexical_index(self) -> tuple[dict[str, set[str]], dict[str, int]]:
        if not self.node_tokens_map:
            node_tokens_map = {node.id: _node_token_set(node) for node in self.tree.nodes}
            df: dict[str, int] = {}
            for toks in node_tokens_map.values():
                for tok in toks:
                    df[tok] = df.get(tok, 0) + 1
            self.node_tokens_map = node_tokens_map
            self.idf_df = df
        return self.node_tokens_map, self.idf_df

    def get_registered_classifier(self, backend_name: str, nlp_dir: Optional[Path]) -> Any:
        multi_root = os.environ.get("ATMA_CLASSIFIER_MULTI_ROOT", "1").strip() != "0"
        nlp_key = str(nlp_dir) if nlp_dir is not None else None
        key = (backend_name, nlp_key, multi_root if backend_name in ("local", "hierarchical") else None)
        if key in self.classifiers:
            return self.classifiers[key]

        _ensure_api_on_path()
        from utils.classifiers import get_classifier

        kwargs: dict[str, Any] = {}
        if nlp_dir is not None:
            kwargs["nlp_dir"] = str(nlp_dir)
        if backend_name in ("local", "hierarchical"):
            kwargs["multi_root"] = multi_root

        try:
            clf = get_classifier(backend_name, **kwargs)
        except TypeError:
            minimal_kwargs = {"nlp_dir": str(nlp_dir)} if nlp_dir is not None else {}
            try:
                clf = get_classifier(backend_name, **minimal_kwargs)
            except TypeError:
                clf = get_classifier(backend_name)
        self.classifiers[key] = clf
        return clf


def _build_probe_context(
    tree_ref: Optional[Union[str, Path]] = None,
    nlp_dir: Optional[Union[str, Path]] = None,
) -> _ProbeContext:
    resolved_tree_path = resolve_tree_path(tree_ref)
    tree = load_tree(resolved_tree_path)
    is_default_tree = tree_ref is None and resolved_tree_path.resolve() == DEFAULT_TREE_PATH.resolve()

    _ensure_api_on_path()
    from utils.classifiers import SoulTreeView

    tree_view = SoulTreeView.load_default(str(resolved_tree_path))
    explicit_nlp = Path(nlp_dir).expanduser().resolve() if nlp_dir is not None else None
    resolved_nlp = _resolve_probe_nlp_dir(nlp_dir)

    ctx = _ProbeContext(
        resolved_tree_path=resolved_tree_path,
        tree=tree,
        is_default_tree=is_default_tree,
        by_id=tree.node_map(),
        tree_view=tree_view,
        explicit_nlp=explicit_nlp,
        resolved_nlp=resolved_nlp,
    )
    try:
        from utils import taxonomy

        ctx.activity_catalog = taxonomy.catalog()
        ctx.activity_catalog_loaded = True
    except Exception:
        ctx.activity_catalog = None
        ctx.activity_catalog_loaded = True
    return ctx


def _ancestor_ids(by_id: Mapping[str, SoulNode], node: SoulNode) -> list[str]:
    ancestors: list[str] = []
    cur: Optional[SoulNode] = node
    seen: set[str] = set()
    while cur is not None and cur.id not in seen:
        seen.add(cur.id)
        ancestors.append(cur.id)
        cur = by_id.get(cur.parent) if cur.parent else None
    return ancestors


def _granularity_bucket_for_expected(expected_info: Optional[Mapping[str, Any]]) -> str:
    if expected_info is None:
        return "unlabeled"
    if expected_info.get("expect_abstain"):
        return "ood_abstain"
    if expected_info.get("root_only"):
        return "broad_l1"
    path = expected_info.get("path") or []
    depth = len(path)
    if depth <= 0:
        return "unlabeled"
    if depth == 1:
        return "broad_l1"
    if depth == 2:
        return "mid_l2"
    return "granular_l3"


def rate_probe_case(
    tree: SoulTree,
    expected_info: Optional[Mapping[str, Any]],
    primary_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Rate a primary backend prediction against the expected Soul Tree target.

    Returns a dict with ``rating``, ``closeness_score`` (``0.0..1.0`` or ``None`` for
    unlabeled cases), and ``granularity_bucket``.
    """
    if expected_info is None:
        return {
            "rating": "unlabeled",
            "closeness_score": None,
            "granularity_bucket": "unlabeled",
        }

    bucket = _granularity_bucket_for_expected(expected_info)
    pred_node_id = primary_result.get("node_id")
    pred_path = primary_result.get("path") or []
    pred_abstained = not bool(pred_path)
    pred_auto = primary_result.get("auto")
    pred_gate = primary_result.get("gate")
    pred_conf = float(primary_result.get("confidence") or 0.0)

    if expected_info.get("expect_abstain"):
        if pred_abstained or (pred_auto is False and pred_gate is not None and pred_conf < float(pred_gate)):
            rating = "exact"
        else:
            rating = "false_positive_ood"
    elif not expected_info.get("exists"):
        rating = "missing_node"
    elif expected_info.get("root_only"):
        if pred_abstained or not pred_node_id:
            rating = "false_abstain"
        elif primary_result.get("category") == expected_info.get("category"):
            rating = "exact"
        else:
            rating = "cross_root_miss"
    else:
        expected_node_id = expected_info.get("node_id")
        if pred_node_id == expected_node_id:
            rating = "exact"
        elif pred_abstained or not pred_node_id:
            rating = "false_abstain"
        else:
            by_id = tree.node_map()
            exp_node = by_id.get(str(expected_node_id)) if expected_node_id else None
            pred_node = by_id.get(str(pred_node_id))
            if exp_node is None or pred_node is None:
                exp_cat = expected_info.get("category")
                pred_cat = primary_result.get("category")
                rating = "same_root_miss" if (exp_cat and pred_cat and exp_cat == pred_cat) else "cross_root_miss"
            else:
                exp_ancestors = set(_ancestor_ids(by_id, exp_node))
                pred_ancestors = set(_ancestor_ids(by_id, pred_node))
                if pred_node.id in exp_ancestors:
                    rating = "too_coarse_parent"
                elif exp_node.id in pred_ancestors:
                    rating = "too_granular_child"
                elif exp_node.category == pred_node.category and exp_node.parent == pred_node.parent:
                    rating = "sibling_miss"
                elif exp_node.category == pred_node.category:
                    rating = "same_root_miss"
                else:
                    rating = "cross_root_miss"

    return {
        "rating": rating,
        "closeness_score": RATING_CLOSENESS_SCORES[rating],
        "granularity_bucket": bucket,
    }


def _run_instant_backend(
    title: str,
    description: str,
    hint: Optional[str],
    *,
    tree: SoulTree,
    tree_view: Any,
    tree_path: Path,
    is_default_tree: bool,
    nlp_dir_override: Optional[Path],
    context: Optional[_ProbeContext] = None,
) -> dict[str, Any]:
    """Run live instant capture path (`taxonomy.lookup` + `router.route`) without DB or cache mutation."""
    _ensure_api_on_path()
    from utils import router, taxonomy
    from utils.classifiers import HierarchicalClassifier, LocalHybridScorer, get_classifier
    from utils.classifiers.calibration import CalibratedClassifier

    t0 = time.perf_counter()
    if context is not None and context.instant_gate is not None:
        gate = context.instant_gate
    else:
        gate = float(router.min_confidence())
        if context is not None:
            context.instant_gate = gate

    if not (title or "").strip():
        return {
            "backend": "instant",
            "available": True,
            "classifier": "taxonomy",
            "method": "empty",
            "category": "unclassified",
            "path": [],
            "node_id": None,
            "confidence": 0.0,
            "gate": gate,
            "auto": False,
            "abstain_reason": "empty_title",
            "hint_conflict": False,
            "paths": [],
            "suggested_secondary": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    cat, path, method = taxonomy.lookup(title, description, hint)
    if path:
        matched_node = _resolve_node_by_path(tree, cat, path)
        node_id = matched_node.id if matched_node else None
        return {
            "backend": "instant",
            "available": True,
            "classifier": "catalog",
            "method": method,
            "category": cat,
            "path": list(path),
            "node_id": node_id,
            "confidence": 1.0,
            "gate": gate,
            "auto": True,
            "abstain_reason": None,
            "hint_conflict": False,
            "paths": [
                {
                    "category": cat,
                    "path": list(path),
                    "node_id": node_id,
                    "confidence": 1.0,
                }
            ],
            "suggested_secondary": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # Live path via router.route when probing the default tree without nlp_dir override,
    # while snapshotting and restoring router caches so probe never mutates router state.
    if is_default_tree and nlp_dir_override is None:
        # When called from probe_suite with a context whose router caches are already saved
        # around the whole suite, let router.route reuse its own cache across cases.
        if context is not None and context._router_cache_saved is not None:
            routed = router.route(title, description, hint)
        else:
            with router._lock:
                saved_cache = dict(router._cache)
                saved_cal_cache = dict(router._calibration_cache)
            try:
                routed = router.route(title, description, hint)
            finally:
                with router._lock:
                    router._cache.clear()
                    router._cache.update(saved_cache)
                    router._calibration_cache.clear()
                    router._calibration_cache.update(saved_cal_cache)

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if routed is None:
            return {
                "backend": "instant",
                "available": True,
                "classifier": "router",
                "method": "pending",
                "category": hint or "unclassified",
                "path": [],
                "node_id": None,
                "confidence": 0.0,
                "gate": gate,
                "auto": False,
                "abstain_reason": "router_disabled_or_unavailable",
                "hint_conflict": False,
                "paths": [],
                "suggested_secondary": [],
                "latency_ms": latency_ms,
            }

        primary = routed.paths[0] if routed.paths else None
        return {
            "backend": "instant",
            "available": True,
            "classifier": routed.classifier,
            "method": routed.method,
            "category": primary["category"] if primary else (hint or "unclassified"),
            "path": list(primary["path"]) if primary else [],
            "node_id": primary.get("node_id") if primary else None,
            "confidence": round(float(routed.confidence), 4),
            "gate": gate,
            "auto": bool(routed.confident),
            "abstain_reason": routed.abstain_reason,
            "hint_conflict": bool(routed.hint_conflict),
            "paths": [dict(p) for p in routed.paths],
            "suggested_secondary": [dict(p) for p in routed.suggested_secondary],
            "latency_ms": latency_ms,
        }

    # Custom --file or explicit --nlp-dir path: mirror router.route() logic with zero global mutation.
    if title.strip().endswith("?"):
        return {
            "backend": "instant",
            "available": True,
            "classifier": "router",
            "method": "needs_context",
            "category": hint or "unclassified",
            "path": [],
            "node_id": None,
            "confidence": 0.0,
            "gate": gate,
            "auto": False,
            "abstain_reason": "question",
            "hint_conflict": False,
            "paths": [],
            "suggested_secondary": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    if context is not None and context.instant_clf_loaded:
        clf = context.instant_clf
    else:
        backend_name = router._backend()
        multi_root = os.environ.get("ATMA_CLASSIFIER_MULTI_ROOT", "1").strip() != "0"
        eff_nlp = str(nlp_dir_override) if nlp_dir_override is not None else os.environ.get("ATMA_CLASSIFIER_NLP_DIR", "").strip()
        local_kwargs = {"nlp_dir": eff_nlp} if eff_nlp else {}
        if backend_name == "local":
            clf = HierarchicalClassifier("local", multi_root=multi_root, **local_kwargs)
        elif backend_name in ("decision", "llm"):
            clf = HierarchicalClassifier(
                backend_name,
                multi_root=multi_root,
                fallback_scorer=LocalHybridScorer(**local_kwargs),
            )
        else:
            try:
                clf = get_classifier(backend_name, **local_kwargs)
            except TypeError:
                clf = get_classifier(backend_name)

        if context is not None and context.instant_cal_loaded:
            cal = context.instant_cal
        else:
            with router._lock:
                saved_cal_cache = dict(router._calibration_cache)
            try:
                cal = router.calibration()
            finally:
                with router._lock:
                    router._calibration_cache.clear()
                    router._calibration_cache.update(saved_cal_cache)
            if context is not None:
                context.instant_cal = cal
                context.instant_cal_loaded = True

        if cal is not None:
            clf = CalibratedClassifier(clf, cal)

        if context is not None:
            context.instant_clf = clf
            context.instant_clf_loaded = True

    root_hint = hint if hint in tree_view.roots else None
    result = clf.classify(title=title, description=description or "", hint=None, tree=tree_view)
    paths = [
        {"category": c, "path": list(p), "node_id": nid, "confidence": round(float(conf), 4)}
        for c, p, nid, conf in (
            result.all_paths()
            if hasattr(result, "all_paths")
            else ([(result.category, list(result.path), result.node_id, float(result.confidence))] if result.path else [])
        )
    ]
    conflict = bool(root_hint and paths and paths[0]["category"] != root_hint)
    if root_hint and not conflict:
        paths = [p for p in paths if p["category"] == root_hint] + [p for p in paths if p["category"] != root_hint]

    suggested_secondary: list[dict[str, Any]] = []
    if len(paths) > 1:
        primary_item = paths[0]
        kept: list[dict[str, Any]] = []
        for item in paths[1:]:
            if float(item.get("confidence", 0.0)) >= gate:
                kept.append(item)
            else:
                suggested_secondary.append(item)
        paths = [primary_item, *kept]

    conf = float(result.confidence) if paths else 0.0
    auto = bool(paths) and not conflict and conf >= gate
    primary = paths[0] if paths else None
    return {
        "backend": "instant",
        "available": True,
        "classifier": getattr(clf, "name", type(clf).__name__),
        "method": result.method,
        "category": primary["category"] if primary else (hint or "unclassified"),
        "path": list(primary["path"]) if primary else [],
        "node_id": primary.get("node_id") if primary else None,
        "confidence": round(conf, 4),
        "gate": gate,
        "auto": auto,
        "abstain_reason": result.abstain_reason,
        "hint_conflict": conflict,
        "paths": paths,
        "suggested_secondary": suggested_secondary,
        "trace": [step.to_dict() for step in getattr(result, "trace", [])],
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "tree_file": str(tree_path),
    }


def _run_registered_backend(
    backend_name: str,
    title: str,
    description: str,
    hint: Optional[str],
    *,
    tree_view: Any,
    nlp_dir: Optional[Path],
    context: Optional[_ProbeContext] = None,
) -> dict[str, Any]:
    """Dynamically resolve and run a registered classifier backend via ``get_classifier``."""
    _ensure_api_on_path()
    from utils.classifiers import get_classifier

    t0 = time.perf_counter()
    try:
        if context is not None:
            clf = context.get_registered_classifier(backend_name, nlp_dir)
        else:
            kwargs: dict[str, Any] = {}
            if nlp_dir is not None:
                kwargs["nlp_dir"] = str(nlp_dir)
            if backend_name in ("local", "hierarchical"):
                kwargs["multi_root"] = os.environ.get("ATMA_CLASSIFIER_MULTI_ROOT", "1").strip() != "0"
            try:
                clf = get_classifier(backend_name, **kwargs)
            except TypeError:
                # Retry without optional kwargs that a specific backend may not accept.
                minimal_kwargs = {"nlp_dir": str(nlp_dir)} if nlp_dir is not None else {}
                try:
                    clf = get_classifier(backend_name, **minimal_kwargs)
                except TypeError:
                    clf = get_classifier(backend_name)
        result = clf.classify(
            title=title,
            description=description or "",
            hint=hint,
            tree=tree_view,
        )
    except Exception as exc:
        return {
            "backend": backend_name,
            "available": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    trace_dicts = [step.to_dict() for step in getattr(result, "trace", [])]
    secondary_dicts = [
        {
            "category": s.category,
            "path": list(s.path),
            "node_id": s.node_id,
            "confidence": round(float(s.confidence), 4),
            "method": s.method,
        }
        for s in getattr(result, "secondary", ())
        if getattr(s, "path", None)
    ]
    return {
        "backend": backend_name,
        "available": True,
        "classifier": getattr(clf, "name", backend_name),
        "method": result.method,
        "category": result.category,
        "path": list(result.path),
        "node_id": result.node_id,
        "confidence": round(float(result.confidence), 4),
        "abstain_reason": result.abstain_reason,
        "candidates_evaluated": int(getattr(result, "candidates_evaluated", 0)),
        "secondary": secondary_dicts,
        "trace": trace_dicts,
        "top_competitors": _extract_top_competitors(trace_dicts),
        "nlp_dir_used": str(nlp_dir) if nlp_dir is not None else None,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _run_semantic_backend(
    title: str,
    description: str,
    hint: Optional[str],
    *,
    tree: SoulTree,
    nlp_dir: Optional[Path],
    top_k: int = 5,
    context: Optional[_ProbeContext] = None,
) -> dict[str, Any]:
    """Run dense ONNX cosine retrieval against positive Soul Tree node docs (graceful when offline)."""
    t0 = time.perf_counter()
    if nlp_dir is None:
        return {
            "backend": "semantic",
            "available": False,
            "reason": (
                "ONNX NLP assets (encoder.onnx + tokenizer.json) not found; "
                "pass --nlp-dir or set ATMA_CLASSIFIER_NLP_DIR."
            ),
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    if context is not None and context.onnx_encoder_failed is not None:
        return {
            "backend": "semantic",
            "available": False,
            "nlp_dir": str(nlp_dir),
            "reason": context.onnx_encoder_failed,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    try:
        if context is not None and context.onnx_encoder is not None:
            encoder = context.onnx_encoder
        else:
            encoder = _load_onnx_text_encoder(nlp_dir)
            if context is not None:
                context.onnx_encoder = encoder

        query = ". ".join(part.strip() for part in (title, description) if part and part.strip())
        if context is not None and hint in context.semantic_index:
            nodes, node_vecs = context.semantic_index[hint]
            q_vec = _l2_normalize_rows(encoder.encode([query]))[0]
        else:
            nodes = [n for n in tree.nodes if not hint or n.category == hint]
            if not nodes:
                nodes = list(tree.nodes)
            if context is not None:
                node_vecs = _l2_normalize_rows(encoder.encode([node_positive_doc(node) for node in nodes]))
                context.semantic_index[hint] = (nodes, node_vecs)
                q_vec = _l2_normalize_rows(encoder.encode([query]))[0]
            else:
                docs = [query, *[node_positive_doc(node) for node in nodes]]
                vectors = _l2_normalize_rows(encoder.encode(docs))
                q_vec = vectors[0]
                node_vecs = vectors[1:]
        scored = [
            (node, _dense_cosine(q_vec, vec))
            for node, vec in zip(nodes, node_vecs)
        ]
        scored.sort(key=lambda pair: (-pair[1], pair[0].id))
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        if context is not None and context.onnx_encoder is None:
            context.onnx_encoder_failed = reason
        return {
            "backend": "semantic",
            "available": False,
            "nlp_dir": str(nlp_dir),
            "reason": reason,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    top_matches = [
        {
            "node_id": node.id,
            "name": node.name,
            "category": node.category,
            "path": _node_path_names(tree, node),
            "cosine": round(float(score), 4),
        }
        for node, score in scored[:top_k]
    ]
    top1 = top_matches[0] if top_matches else None
    margin = (
        round(float(scored[0][1] - scored[1][1]), 4)
        if len(scored) >= 2
        else (round(float(scored[0][1]), 4) if scored else 0.0)
    )
    return {
        "backend": "semantic",
        "available": True,
        "classifier": "onnx_positive_doc_cosine",
        "method": "semantic:onnx_cosine",
        "category": top1["category"] if top1 else "unclassified",
        "path": list(top1["path"]) if top1 else [],
        "node_id": top1["node_id"] if top1 else None,
        "confidence": top1["cosine"] if top1 else 0.0,
        "margin": margin,
        "top_matches": top_matches,
        "nlp_dir_used": str(nlp_dir),
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _node_token_set(node: SoulNode) -> set[str]:
    text_parts = [node.name, node.description, node.outcome, *node.includes, *node.examples]
    tokens: set[str] = set()
    for part in text_parts:
        tokens.update(_tokenize_raw(part))
    return tokens


def _inspect_node_rubric(tree: SoulTree, node: SoulNode, task_tokens: list[str]) -> dict[str, Any]:
    node_tokens = _node_token_set(node)
    task_set = set(task_tokens)
    overlap = sorted(task_set & node_tokens)
    generic_overlap = [t for t in overlap if t in GENERIC_ACTION_TOKENS]
    numeral_overlap = [t for t in overlap if t.isdigit()]
    domain_overlap = [t for t in overlap if t not in GENERIC_ACTION_TOKENS and not t.isdigit()]
    unmatched_task = sorted(t for t in task_set if t not in node_tokens)

    matched_examples: list[dict[str, Any]] = []
    for ex in node.examples:
        ex_toks = set(_tokenize_raw(ex))
        shared = sorted(task_set & ex_toks)
        if shared:
            matched_examples.append({"example": ex, "shared_tokens": shared})

    return {
        "id": node.id,
        "name": node.name,
        "category": node.category,
        "parent": node.parent,
        "path": _node_path_names(tree, node),
        "description": node.description,
        "outcome": node.outcome,
        "includes": list(node.includes),
        "excludes": list(node.excludes),
        "example_count": len(node.examples),
        "examples": list(node.examples),
        "matching_tokens": overlap,
        "domain_tokens_matched": domain_overlap,
        "generic_action_tokens_matched": generic_overlap,
        "numeral_tokens_matched": numeral_overlap,
        "unmatched_task_tokens": unmatched_task,
        "matched_examples": matched_examples[:5],
    }


def _compute_lexical_neighbors(
    tree: SoulTree,
    task_tokens: list[str],
    *,
    top_k: int = 5,
    context: Optional[_ProbeContext] = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Rank Soul Tree nodes by IDF-weighted lexical overlap with the task."""
    n_nodes = max(len(tree.nodes), 1)
    if context is not None:
        node_tokens_map, df = context.ensure_lexical_index()
    else:
        node_tokens_map = {node.id: _node_token_set(node) for node in tree.nodes}
        df = {}
        for toks in node_tokens_map.values():
            for tok in toks:
                df[tok] = df.get(tok, 0) + 1

    unique_task = list(dict.fromkeys(task_tokens))
    task_idf_sum = sum(math.log((n_nodes + 1) / (df.get(t, 0) + 1)) + 1.0 for t in unique_task) or 1.0

    scored: list[tuple[SoulNode, float, list[str], list[str]]] = []
    for node in tree.nodes:
        ntoks = node_tokens_map[node.id]
        shared = [t for t in unique_task if t in ntoks]
        if not shared:
            continue
        score = sum(math.log((n_nodes + 1) / (df.get(t, 0) + 1)) + 1.0 for t in shared) / task_idf_sum
        domain_shared = [t for t in shared if t not in GENERIC_ACTION_TOKENS and not t.isdigit()]
        scored.append((node, score, shared, domain_shared))

    scored.sort(key=lambda item: (-item[1], -len(item[3]), item[0].id))
    rank_by_id = {node.id: idx + 1 for idx, (node, _, _, _) in enumerate(scored)}
    neighbors = [
        {
            "node_id": node.id,
            "name": node.name,
            "category": node.category,
            "path": _node_path_names(tree, node),
            "lexical_score": round(score, 4),
            "shared_tokens": shared,
            "domain_tokens": domain_shared,
        }
        for node, score, shared, domain_shared in scored[:top_k]
    ]
    return neighbors, rank_by_id


def _build_probe_signature(
    title: str,
    description: str,
    expected_raw: Optional[str],
    failure_mode: Optional[str],
) -> str:
    payload = "|".join(
        [
            " ".join((title or "").casefold().split()),
            " ".join((description or "").casefold().split()),
            (expected_raw or "").casefold().strip(),
            (failure_mode or "").casefold().strip(),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _build_repro_command(
    title: str,
    description: str,
    hint: Optional[str],
    expected_raw: Optional[str],
) -> str:
    parts = ["atma/bin/atma", "soul-tree", "probe", shlex.quote(title)]
    if description:
        parts.extend(["--description", shlex.quote(description)])
    if hint:
        parts.extend(["--hint", shlex.quote(hint)])
    if expected_raw:
        parts.extend(["--expected", shlex.quote(expected_raw)])
    parts.append("--json")
    return " ".join(parts)


def _diagnose_probe(
    *,
    title: str,
    description: str,
    hint: Optional[str],
    tree: SoulTree,
    backend_results: Mapping[str, dict[str, Any]],
    expected_info: Optional[dict[str, Any]],
    matched_rubric: Optional[dict[str, Any]],
    expected_rubric: Optional[dict[str, Any]],
    lexical_neighbors: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    primary_backend = "instant" if "instant" in backend_results else next(iter(backend_results), "instant")
    primary = backend_results.get(primary_backend) or {}
    pred_node_id = primary.get("node_id")
    pred_conf = float(primary.get("confidence") or 0.0)
    pred_auto = primary.get("auto")
    pred_gate = primary.get("gate")
    pred_abstained = not bool(primary.get("path"))

    heuristic_flags: list[str] = []
    if matched_rubric is not None:
        if not matched_rubric["domain_tokens_matched"] and (
            matched_rubric["generic_action_tokens_matched"] or matched_rubric["numeral_tokens_matched"]
        ):
            heuristic_flags.append("only_generic_or_numeral_token_overlap")
        if matched_rubric["unmatched_task_tokens"]:
            unmatched_non_generic = [
                t
                for t in matched_rubric["unmatched_task_tokens"]
                if t not in GENERIC_ACTION_TOKENS and not t.isdigit()
            ]
            if len(unmatched_non_generic) >= 2:
                heuristic_flags.append("unmatched_entity_or_domain_tokens")

    if pred_auto is False and not pred_abstained:
        heuristic_flags.append("below_auto_tag_gate")

    avail_preds = {
        bname: res.get("node_id")
        for bname, res in backend_results.items()
        if res.get("available") and bname != "semantic"
    }
    if len(set(avail_preds.values())) > 1:
        heuristic_flags.append("cross_backend_disagreement")

    # Unverified mode (no --expected passed)
    if expected_info is None:
        reasons: list[str] = []
        if "only_generic_or_numeral_token_overlap" in heuristic_flags:
            reasons.append(
                f"Matched node {pred_node_id!r} shares zero domain tokens with the task "
                f"(only generic/numeral tokens: {matched_rubric['generic_action_tokens_matched'] + matched_rubric['numeral_tokens_matched']})."
            )
        if "cross_backend_disagreement" in heuristic_flags:
            reasons.append(f"Backends disagree on target node: {avail_preds}.")
        if not reasons:
            reasons.append("No --expected target supplied; review matched path, scores, and rubric alignment.")
        return {
            "verdict": "unverified",
            "failure_mode": None,
            "reasons": reasons,
            "heuristic_flags": heuristic_flags,
            "suggested_board_kind": None,
            "suggested_owner_role": None,
            "card_draft": None,
        }

    # Verified mode (--expected supplied)
    expect_abstain = bool(expected_info["expect_abstain"])
    expected_exists = bool(expected_info["exists"])
    expected_node_id = expected_info.get("node_id")

    reasons = []
    if expect_abstain:
        if pred_abstained or (pred_auto is False and pred_gate is not None and pred_conf < float(pred_gate)):
            verdict = "correct"
            failure_mode = "correct"
            reasons.append("Classifier abstained or stayed below the auto-tag gate as expected.")
        else:
            verdict = "wrong"
            if pred_gate is not None and pred_conf < float(pred_gate) + 0.05 and matched_rubric and matched_rubric["domain_tokens_matched"]:
                failure_mode = "calibration_or_threshold"
                reasons.append(
                    f"Expected abstention, but {primary_backend} barely cleared gate {pred_gate} "
                    f"on {pred_node_id!r} (confidence={pred_conf:.4f})."
                )
            else:
                failure_mode = "classifier_issue"
                reasons.append(
                    f"Expected abstention (OOD), but {primary_backend} confidently routed to "
                    f"{pred_node_id!r} (confidence={pred_conf:.4f}, auto={pred_auto})."
                )
    elif not expected_exists:
        verdict = "wrong"
        failure_mode = "missing_soul_tree_node"
        reasons.append(
            f"Expected Soul Tree target {expected_info['raw']!r} does not exist in {tree.name} "
            f"({len(tree.nodes)} nodes); instant routed to {pred_node_id or 'abstain'} ({pred_conf:.4f})."
        )
    elif expected_info.get("root_only"):
        pred_cat = primary.get("category")
        exp_cat = expected_info.get("category")
        if pred_abstained:
            verdict = "wrong"
            failure_mode = "classifier_issue"
            reasons.append(
                f"Expected root category {exp_cat!r}, but {primary_backend} abstained."
            )
        elif pred_cat == exp_cat:
            if pred_auto is False and pred_gate is not None:
                verdict = "wrong"
                failure_mode = "calibration_or_threshold"
                reasons.append(
                    f"Top-1 prediction matched expected root category {exp_cat!r} ({pred_node_id!r}), "
                    f"but confidence {pred_conf:.4f} fell below auto-tag gate {pred_gate:.2f}."
                )
            else:
                verdict = "correct"
                failure_mode = "correct"
                reasons.append(
                    f"Live {primary_backend} classifier matched expected root category {exp_cat!r} "
                    f"via {pred_node_id!r} (confidence={pred_conf:.4f}, auto={pred_auto})."
                )
        else:
            verdict = "wrong"
            failure_mode = "classifier_issue"
            reasons.append(
                f"Expected root category {exp_cat!r}, but {primary_backend} routed to "
                f"{pred_cat!r} ({pred_node_id or 'abstain'}, confidence={pred_conf:.4f})."
            )
    elif pred_node_id == expected_node_id:
        if pred_auto is False and pred_gate is not None:
            verdict = "wrong"
            failure_mode = "calibration_or_threshold"
            reasons.append(
                f"Top-1 prediction matched expected node {expected_node_id!r}, "
                f"but confidence {pred_conf:.4f} fell below auto-tag gate {pred_gate:.2f}."
            )
        else:
            verdict = "correct"
            failure_mode = "correct"
            reasons.append(
                f"Live {primary_backend} classifier matched expected node {expected_node_id!r} "
                f"(confidence={pred_conf:.4f}, auto={pred_auto})."
            )
    else:
        verdict = "wrong"
        # Distinguish rubric/example overlap vs classifier issue when expected node exists.
        other_got_right = any(
            res.get("available") and res.get("node_id") == expected_node_id
            for bname, res in backend_results.items()
            if bname != primary_backend
        )
        matched_only_generic = bool(
            matched_rubric
            and not matched_rubric["domain_tokens_matched"]
            and (matched_rubric["generic_action_tokens_matched"] or matched_rubric["numeral_tokens_matched"])
        )
        expected_weak_rubric = bool(
            expected_rubric
            and (
                expected_rubric["example_count"] < 5
                or not expected_rubric["includes"]
                or not expected_rubric["excludes"]
            )
        )
        matched_missing_exclude = bool(
            matched_rubric
            and expected_node_id
            and matched_rubric["domain_tokens_matched"]
            and not any(expected_node_id in ex for ex in matched_rubric["excludes"])
        )

        if matched_only_generic:
            failure_mode = "classifier_issue"
            reasons.append(
                f"Expected {expected_node_id!r}, got {pred_node_id!r} ({pred_conf:.4f}) despite ZERO domain token "
                f"overlap (matched only generic/numeral tokens: "
                f"{matched_rubric['generic_action_tokens_matched'] + matched_rubric['numeral_tokens_matched']})."
            )
        elif expected_weak_rubric or matched_missing_exclude:
            failure_mode = "rubric_or_example_overlap"
            if expected_weak_rubric:
                reasons.append(
                    f"Expected node {expected_node_id!r} has under-specified rubric/examples "
                    f"(examples={expected_rubric['example_count']}, includes={len(expected_rubric['includes'])}, "
                    f"excludes={len(expected_rubric['excludes'])})."
                )
            if matched_missing_exclude:
                reasons.append(
                    f"Colliding node {pred_node_id!r} shares domain tokens "
                    f"{matched_rubric['domain_tokens_matched']} and lacks a contrastive exclude for {expected_node_id!r}."
                )
        elif other_got_right:
            failure_mode = "classifier_issue"
            reasons.append(
                f"Primary backend {primary_backend} predicted {pred_node_id or 'abstain'} ({pred_conf:.4f}) "
                f"instead of {expected_node_id!r}, while another backend matched {expected_node_id!r}."
            )
        else:
            failure_mode = "classifier_issue"
            reasons.append(
                f"Expected existing node {expected_node_id!r} (rubric intact), but {primary_backend} "
                f"predicted {pred_node_id or 'abstain'} ({pred_conf:.4f})."
            )

    if verdict == "correct":
        return {
            "verdict": verdict,
            "failure_mode": failure_mode,
            "reasons": reasons,
            "heuristic_flags": heuristic_flags,
            "suggested_board_kind": None,
            "suggested_owner_role": None,
            "card_draft": None,
        }

    kind = FAILURE_MODE_TO_BOARD_KIND[failure_mode]
    owner_role = FAILURE_MODE_TO_OWNER_ROLE[failure_mode]
    sig = _build_probe_signature(title, description, expected_info["raw"], failure_mode)
    repro_cmd = _build_repro_command(title, description, hint, expected_info["raw"])

    short_task = title if len(title) <= 55 else title[:52] + "..."
    if failure_mode == "missing_soul_tree_node":
        card_title = f"Add Soul Tree node for {expected_info['raw']} ({short_task})"
    elif failure_mode == "rubric_or_example_overlap":
        card_title = f"Resolve Soul Tree rubric overlap: {pred_node_id} vs {expected_node_id}"
    elif failure_mode == "calibration_or_threshold":
        card_title = f"Calibrate threshold for {expected_node_id or 'abstain'} ({short_task})"
    else:
        card_title = f"Fix classifier misroute ({pred_node_id or 'abstain'} != {expected_info['raw']}): {short_task}"
    card_title = card_title[:190]

    backend_lines = []
    for bname, res in backend_results.items():
        if not res.get("available"):
            backend_lines.append(f"- `{bname}`: unavailable ({res.get('reason', '-')})")
        else:
            bpath = res.get("node_id") or (" / ".join(res.get("path") or []) or "abstain")
            extra = f", auto={res['auto']}, gate={res['gate']}" if "auto" in res else ""
            backend_lines.append(
                f"- `{bname}`: `{bpath}` (conf={float(res.get('confidence') or 0.0):.4f}{extra}, method={res.get('method')})"
            )

    neighbor_lines = [
        f"- `{n['node_id']}` (lex={n['lexical_score']:.3f}, shared={n['shared_tokens']})"
        for n in lexical_neighbors[:5]
    ] or ["- (none)"]

    body = "\n".join(
        [
            "## Soul Tree Probe Triage Report",
            f"- **Sample Task:** {title}",
            *([f"- **Description:** {description}"] if description else []),
            *([f"- **Root Hint:** {hint}"] if hint else []),
            f"- **Expected:** `{expected_info['raw']}` (exists in tree: `{expected_exists}`)",
            f"- **Observed ({primary_backend}):** `{pred_node_id or 'abstain'}` (conf={pred_conf:.4f}, auto={pred_auto})",
            f"- **Failure Mode:** `{failure_mode}`",
            f"- **Suggested Role:** `{owner_role}`",
            "",
            "### Diagnostic Reasons",
            *[f"- {r}" for r in reasons],
            "",
            "### Backend Results",
            *backend_lines,
            "",
            "### Top Lexical Soul Tree Neighbors",
            *neighbor_lines,
            "",
            "### Reproduction",
            f"```bash\n{repro_cmd}\n```",
        ]
    )

    priority = 1 if failure_mode == "classifier_issue" else 2
    card_draft = {
        "title": card_title,
        "kind": kind,
        "labels": ["triage", kind],
        "priority": priority,
        "domain": SOUL_TREE_BOARD_DOMAIN,
        "body": body,
        "metadata": {
            "probe_signature": sig,
            "probe_title": title,
            "probe_description": description,
            "failure_mode": failure_mode,
            "predicted_node_id": pred_node_id,
            "predicted_confidence": round(pred_conf, 4),
            "expected_target": expected_info["raw"],
            "expected_exists": expected_exists,
            "suggested_owner_role": owner_role,
            "repro_command": repro_cmd,
        },
    }

    return {
        "verdict": verdict,
        "failure_mode": failure_mode,
        "reasons": reasons,
        "heuristic_flags": heuristic_flags,
        "suggested_board_kind": kind,
        "suggested_owner_role": owner_role,
        "card_draft": card_draft,
    }


def probe_task(
    title: str,
    *,
    description: str = "",
    hint: Optional[str] = None,
    expected: Optional[str] = None,
    backends: Optional[Union[str, Sequence[str]]] = None,
    tree_ref: Optional[Union[str, Path]] = None,
    nlp_dir: Optional[Union[str, Path]] = None,
    top_k_neighbors: int = 5,
    create_card: bool = False,
    ready: bool = False,
    board_domain: str = SOUL_TREE_BOARD_DOMAIN,
    board_bin: Optional[Union[str, Path]] = None,
    board_runner: Any = None,
    context: Optional[_ProbeContext] = None,
) -> dict[str, Any]:
    """Probe a sample task through live Atma classifiers, inspect Soul Tree rubrics, and diagnose."""
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("Task title cannot be empty.")
    clean_desc = (description or "").strip()

    if context is not None:
        resolved_tree_path = context.resolved_tree_path
        tree = context.tree
        is_default_tree = context.is_default_tree
        by_id = context.by_id
        tree_view = context.tree_view
        explicit_nlp = context.explicit_nlp
        resolved_nlp = context.resolved_nlp
    else:
        resolved_tree_path = resolve_tree_path(tree_ref)
        tree = load_tree(resolved_tree_path)
        is_default_tree = tree_ref is None and resolved_tree_path.resolve() == DEFAULT_TREE_PATH.resolve()
        by_id = tree.node_map()

        _ensure_api_on_path()
        from utils.classifiers import SoulTreeView

        tree_view = SoulTreeView.load_default(str(resolved_tree_path))
        explicit_nlp = Path(nlp_dir).expanduser().resolve() if nlp_dir is not None else None
        resolved_nlp = _resolve_probe_nlp_dir(nlp_dir)

    requested_backends = _parse_backends(backends)

    backend_results: dict[str, dict[str, Any]] = {}
    for bname in requested_backends:
        if bname == "instant":
            backend_results[bname] = _run_instant_backend(
                clean_title,
                clean_desc,
                hint,
                tree=tree,
                tree_view=tree_view,
                tree_path=resolved_tree_path,
                is_default_tree=is_default_tree,
                nlp_dir_override=explicit_nlp,
                context=context,
            )
        elif bname == "semantic":
            backend_results[bname] = _run_semantic_backend(
                clean_title,
                clean_desc,
                hint,
                tree=tree,
                nlp_dir=resolved_nlp,
                top_k=top_k_neighbors,
                context=context,
            )
        else:
            # For `local`, pass nlp_dir only when explicitly requested (matching live env)
            # so `local` stays fast and shows the exact pure-lexical DrillStep trace unless
            # ONNX boost is explicitly configured; neural/Odin backends use auto-resolved nlp_dir.
            backend_nlp = (
                explicit_nlp
                if bname == "local" and not os.environ.get("ATMA_CLASSIFIER_NLP_DIR", "").strip()
                else resolved_nlp
            )
            backend_results[bname] = _run_registered_backend(
                bname,
                clean_title,
                clean_desc,
                hint,
                tree_view=tree_view,
                nlp_dir=backend_nlp,
                context=context,
            )

    primary_key = "instant" if "instant" in backend_results else requested_backends[0]
    primary_res = backend_results.get(primary_key) or {}
    matched_node_id = primary_res.get("node_id")

    task_tokens = _tokenize_raw(f"{clean_title} {clean_desc}")
    lexical_neighbors, rank_by_id = _compute_lexical_neighbors(
        tree,
        task_tokens,
        top_k=top_k_neighbors,
        context=context,
    )

    matched_rubric: Optional[dict[str, Any]] = None
    if matched_node_id and matched_node_id in by_id:
        matched_rubric = _inspect_node_rubric(tree, by_id[matched_node_id], task_tokens)
        matched_rubric["lexical_rank"] = rank_by_id.get(matched_node_id)

    expected_info = _parse_expected_target(tree, expected)
    expected_rubric: Optional[dict[str, Any]] = None
    if expected_info and expected_info.get("node_id") and expected_info["node_id"] in by_id:
        expected_rubric = _inspect_node_rubric(tree, by_id[expected_info["node_id"]], task_tokens)
        expected_rubric["lexical_rank"] = rank_by_id.get(expected_info["node_id"])

    rating_info = rate_probe_case(tree, expected_info, primary_res)
    diagnosis = _diagnose_probe(
        title=clean_title,
        description=clean_desc,
        hint=hint,
        tree=tree,
        backend_results=backend_results,
        expected_info=expected_info,
        matched_rubric=matched_rubric,
        expected_rubric=expected_rubric,
        lexical_neighbors=lexical_neighbors,
    )
    diagnosis["rating"] = rating_info["rating"]
    diagnosis["closeness_score"] = rating_info["closeness_score"]
    diagnosis["granularity_bucket"] = rating_info["granularity_bucket"]

    board_action: Optional[dict[str, Any]] = None
    if create_card:
        draft = diagnosis.get("card_draft")
        if draft is None:
            board_action = {
                "requested": True,
                "created": False,
                "deduplicated": False,
                "reason": (
                    "Verdict is correct; no defect card needed."
                    if diagnosis["verdict"] == "correct"
                    else "Pass --expected <node_id|abstain> so probe can diagnose a concrete defect before creating a card."
                ),
            }
        else:
            outcome = board_add(
                draft["title"],
                body=draft["body"],
                scope="base",
                priority=draft["priority"],
                ready=ready,
                kind=draft["kind"],
                metadata=draft["metadata"],
                domain=board_domain,
                deduplicate=True,
                board_bin=board_bin,
                runner=board_runner,
            )
            board_action = {"requested": True, **outcome}

    return {
        "schema_version": 1,
        "task": {
            "title": clean_title,
            "description": clean_desc,
            "hint": hint,
            "tokens": task_tokens,
        },
        "tree": {
            "name": tree.name,
            "version": tree.version,
            "node_count": len(tree.nodes),
            "file": str(resolved_tree_path),
        },
        "expected": expected_info,
        "primary_backend": primary_key,
        "backends": backend_results,
        "rubric_diagnostics": {
            "matched_node": matched_rubric,
            "expected_node": expected_rubric,
            "lexical_neighbors": lexical_neighbors,
        },
        "diagnosis": diagnosis,
        "board_action": board_action,
    }


def render_probe_report(report: Mapping[str, Any]) -> str:
    """Render a human-readable diagnostic summary of a Soul Tree probe report."""
    task = report["task"]
    tree_info = report["tree"]
    diag = report["diagnosis"]
    backends = report["backends"]
    rubric_diag = report["rubric_diagnostics"]

    lines: list[str] = [
        f"Soul Tree Probe — {tree_info['name']} v{tree_info['version']} ({tree_info['node_count']} nodes)",
        f"  Task:        {task['title']}",
    ]
    if task.get("description"):
        lines.append(f"  Description: {task['description']}")
    if task.get("hint"):
        lines.append(f"  Hint:        {task['hint']}")
    if report.get("expected"):
        exp = report["expected"]
        lines.append(f"  Expected:    {exp['raw']} (exists={exp['exists']})")

    lines.append("")
    lines.append("Backends:")
    for bname, res in backends.items():
        if not res.get("available"):
            lines.append(f"  - {bname:<15} UNAVAILABLE ({res.get('reason', '-')})")
            continue
        target = res.get("node_id") or (" / ".join(res.get("path") or []) or "(abstained)")
        conf = float(res.get("confidence") or 0.0)
        extra_parts: list[str] = [f"conf={conf:.4f}"]
        if "auto" in res:
            extra_parts.append(f"auto={res['auto']} (gate={res.get('gate')})")
        if res.get("abstain_reason"):
            extra_parts.append(f"abstain={res['abstain_reason']}")
        if res.get("latency_ms") is not None:
            extra_parts.append(f"{res['latency_ms']:.1f}ms")
        lines.append(f"  - {bname:<15} {target:<42} {', '.join(extra_parts)}")

    matched = rubric_diag.get("matched_node")
    if matched:
        lines.append("")
        lines.append(f"Matched Node Rubric ({matched['id']}):")
        lines.append(f"  Name:          {matched['name']} ({' -> '.join(matched['path'])})")
        lines.append(f"  Domain overlap:{' ' + ', '.join(matched['domain_tokens_matched']) if matched['domain_tokens_matched'] else ' (none)'}")
        if matched["generic_action_tokens_matched"] or matched["numeral_tokens_matched"]:
            noisy = matched["generic_action_tokens_matched"] + matched["numeral_tokens_matched"]
            lines.append(f"  Generic/Num:   {', '.join(noisy)}")
        if matched["unmatched_task_tokens"]:
            lines.append(f"  Unmatched:     {', '.join(matched['unmatched_task_tokens'])}")

    neighbors = rubric_diag.get("lexical_neighbors") or []
    if neighbors:
        lines.append("")
        lines.append("Nearest Lexical Soul Tree Neighbors:")
        for nb in neighbors:
            lines.append(
                f"  - {nb['node_id']:<42} lex={nb['lexical_score']:.3f} shared={nb['shared_tokens']}"
            )

    lines.append("")
    fm = f" ({diag['failure_mode']})" if diag.get("failure_mode") else ""
    lines.append(f"Diagnosis: {diag['verdict'].upper()}{fm}")
    for reason in diag.get("reasons") or []:
        lines.append(f"  - {reason}")
    if diag.get("suggested_owner_role"):
        lines.append(
            f"  Recommended: kind={diag['suggested_board_kind']} owner={diag['suggested_owner_role']}"
        )

    ba = report.get("board_action")
    if ba:
        lines.append("")
        if ba.get("created") and ba.get("card"):
            lines.append(f"Board Card Created: OMNI-{ba['card'].get('id')} — {ba['card'].get('title')}")
        elif ba.get("deduplicated") and ba.get("card"):
            lines.append(f"Board Card Exists (deduplicated): OMNI-{ba['card'].get('id')} — {ba['card'].get('title')}")
        else:
            lines.append(f"Board Action Skipped: {ba.get('reason', '-')}")

    return "\n".join(lines)


def _extract_case_expected(case: Mapping[str, Any]) -> Optional[str]:
    if case.get("expect_abstain"):
        return "abstain"
    if "expected" in case and case.get("expected") is not None:
        raw = str(case.get("expected")).strip()
        return raw or None
    category = str(case.get("expected_category") or "").strip()
    path = [str(p).strip() for p in (case.get("expected_path") or []) if str(p).strip()]
    if category:
        return "/".join([category, *path]) if path else category
    if path:
        return "/".join(path)
    return None


def probe_suite(
    benchmark,
    *,
    backends=None,
    tree_ref=None,
    nlp_dir=None,
    create_card=False,
    ready=False,
    board_domain=SOUL_TREE_BOARD_DOMAIN,
    board_bin=None,
    board_runner=None,
    split=None,
    limit=None,
    bucket: Optional[str] = None,
) -> dict[str, Any]:
    """Run a curated benchmark or ad-hoc task list through Odin backends and rate/triage each case.

    ``benchmark`` is a path to a JSON file (a list of cases or ``{"cases": [...]}``) or an
    in-memory sequence of case mappings. Supports both the full classifier-benchmark shape
    (``title``, ``description``, ``expected_category``, ``expected_path``, optional
    ``expect_abstain``, optional ``split``) and simplified/unlabeled ad-hoc lists
    (``{"title": ..., "expected": ...}`` or ``{"title": ...}``).

    Loads Soul Tree, NLP dir, activity catalog, and classifier backends once via
    :class:`_ProbeContext`, probes every case, computes granularity/closeness ratings, and
    returns an enriched aggregate rollup. With ``create_card=True``, each failing case files
    a deduplicated Soul Tree board card (injectable ``board_runner`` for tests).
    """
    if isinstance(benchmark, (str, Path)):
        data = json.loads(Path(benchmark).read_text(encoding="utf-8"))
        cases = data["cases"] if isinstance(data, dict) and "cases" in data else data
    else:
        cases = list(benchmark)
    if split is not None:
        cases = [c for c in cases if c.get("split") == split]
    if bucket is not None and bucket not in GRANULARITY_BUCKETS:
        cases = [c for c in cases if c.get("bucket") == bucket]
    if limit is not None:
        cases = cases[: int(limit)]

    ctx = _build_probe_context(tree_ref=tree_ref, nlp_dir=nlp_dir)
    requested_backends = _parse_backends(backends)

    _ensure_api_on_path()
    from utils import router

    save_router = "instant" in requested_backends and ctx.is_default_tree and ctx.explicit_nlp is None
    if save_router:
        with router._lock:
            ctx._router_cache_saved = dict(router._cache)
            ctx._router_cal_cache_saved = dict(router._calibration_cache)

    results: list[dict[str, Any]] = []
    try:
        for case in cases:
            title = str(case.get("title") or "").strip()
            if not title:
                continue
            description = str(case.get("description") or "")
            hint = case.get("hint")
            expected = _extract_case_expected(case)
            case_bucket = (
                "unlabeled"
                if expected is None
                else _granularity_bucket_for_expected(_parse_expected_target(ctx.tree, expected))
            )
            if bucket is not None and bucket in GRANULARITY_BUCKETS and case_bucket != bucket:
                continue
            report = probe_task(
                title,
                description=description,
                hint=hint,
                expected=expected,
                backends=requested_backends,
                tree_ref=tree_ref,
                nlp_dir=nlp_dir,
                create_card=create_card,
                ready=ready,
                board_domain=board_domain,
                board_bin=board_bin,
                board_runner=board_runner,
                context=ctx,
            )
            diag = report["diagnosis"]
            primary_key = report.get("primary_backend")
            primary_res = (report.get("backends") or {}).get(primary_key) or {}
            action = report.get("board_action") or {}
            backend_agreement = {
                bname: res.get("node_id")
                for bname, res in (report.get("backends") or {}).items()
                if res.get("available")
            }
            record = {
                "id": case.get("id"),
                "title": title,
                "verdict": diag.get("verdict"),
                "expected": expected,
                "predicted_node_id": primary_res.get("node_id"),
                "confidence": primary_res.get("confidence"),
                "auto": primary_res.get("auto"),
                "rating": diag.get("rating"),
                "closeness_score": diag.get("closeness_score"),
                "granularity_bucket": diag.get("granularity_bucket"),
                "failure_mode": diag.get("failure_mode"),
                "suggested_board_kind": diag.get("suggested_board_kind"),
                "suggested_owner_role": diag.get("suggested_owner_role"),
                "reasons": list(diag.get("reasons") or []),
                "backend_agreement": backend_agreement,
                "card_created": bool(action.get("created")),
                "card_deduplicated": bool(action.get("deduplicated")),
                "primary_backend": primary_key,
            }
            results.append(record)
    finally:
        if save_router and ctx._router_cache_saved is not None and ctx._router_cal_cache_saved is not None:
            with router._lock:
                router._cache.clear()
                router._cache.update(ctx._router_cache_saved)
                router._calibration_cache.clear()
                router._calibration_cache.update(ctx._router_cal_cache_saved)
            ctx._router_cache_saved = None
            ctx._router_cal_cache_saved = None

    passed = sum(1 for r in results if r["verdict"] == "correct")
    scored_values = [float(r["closeness_score"]) for r in results if r["closeness_score"] is not None]
    mean_closeness = round(sum(scored_values) / len(scored_values), 4) if scored_values else None

    by_rating: dict[str, int] = {}
    by_failure_mode: dict[str, int] = {}
    bucket_acc: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        rating_key = r["rating"] or "unlabeled"
        by_rating[rating_key] = by_rating.get(rating_key, 0) + 1
        fm = r.get("failure_mode")
        if fm is not None:
            by_failure_mode[fm] = by_failure_mode.get(fm, 0) + 1
        bkey = r.get("granularity_bucket") or "unlabeled"
        bucket_acc.setdefault(bkey, []).append(r)

    by_granularity_bucket: dict[str, dict[str, Any]] = {}
    for bkey, items in bucket_acc.items():
        b_scores = [float(i["closeness_score"]) for i in items if i["closeness_score"] is not None]
        b_passed = sum(1 for i in items if i["verdict"] == "correct")
        by_granularity_bucket[bkey] = {
            "total": len(items),
            "passed": b_passed,
            "triaged": len(items) - b_passed,
            "mean_closeness": round(sum(b_scores) / len(b_scores), 4) if b_scores else None,
        }

    return {
        "schema_version": 1,
        "total": len(results),
        "passed": passed,
        "triaged": len(results) - passed,
        "mean_closeness": mean_closeness,
        "by_rating": by_rating,
        "by_failure_mode": by_failure_mode,
        "by_granularity_bucket": by_granularity_bucket,
        "create_card": bool(create_card),
        "backends": list(requested_backends),
        "cases": results,
    }


def render_probe_suite_report(report: Mapping[str, Any], fmt: str = "text") -> str:
    """Render a probe-suite rollup in ``text`` or ``markdown`` format."""
    norm_fmt = (fmt or "text").strip().lower()
    if norm_fmt == "json":
        return json.dumps(report, indent=2, ensure_ascii=False)
    if norm_fmt not in ("text", "markdown"):
        raise ValueError(f"Unsupported probe-suite format: {fmt!r} (expected 'text' or 'markdown').")

    total = report.get("total", 0)
    passed = report.get("passed", 0)
    triaged = report.get("triaged", 0)
    mean_closeness = report.get("mean_closeness")
    closeness_str = f"{mean_closeness:.4f}" if isinstance(mean_closeness, (int, float)) else "n/a"
    backends = ", ".join(report.get("backends") or [])
    by_rating = report.get("by_rating") or {}
    by_failure_mode = report.get("by_failure_mode") or {}
    by_bucket = report.get("by_granularity_bucket") or {}
    cases = report.get("cases") or []

    if norm_fmt == "markdown":
        lines: list[str] = [
            "## Soul Tree Probe Suite Report",
            f"- **Total:** {total} | **Passed:** {passed} | **Triaged:** {triaged} | **Mean Closeness:** {closeness_str}",
            f"- **Backends:** `{backends}`",
            "",
        ]
        if by_bucket:
            lines.extend([
                "### By Granularity Bucket",
                "| Bucket | Total | Passed | Triaged | Mean Closeness |",
                "| --- | ---: | ---: | ---: | ---: |",
            ])
            for bkey, info in by_bucket.items():
                bc = info.get("mean_closeness")
                bc_str = f"{bc:.4f}" if isinstance(bc, (int, float)) else "n/a"
                lines.append(
                    f"| `{bkey}` | {info.get('total', 0)} | {info.get('passed', 0)} | {info.get('triaged', 0)} | {bc_str} |"
                )
            lines.append("")
        if by_rating:
            lines.extend([
                "### By Rating",
                "| Rating | Count |",
                "| --- | ---: |",
            ])
            for rkey, count in sorted(by_rating.items()):
                lines.append(f"| `{rkey}` | {count} |")
            lines.append("")
        if by_failure_mode:
            lines.extend([
                "### By Failure Mode",
                "| Failure Mode | Count |",
                "| --- | ---: |",
            ])
            for fkey, count in sorted(by_failure_mode.items()):
                lines.append(f"| `{fkey}` | {count} |")
            lines.append("")
        lines.extend([
            "### Cases",
            "| ID | Title | Bucket | Expected | Predicted | Conf | Auto | Rating | Closeness | Failure Mode | Owner |",
            "| --- | --- | --- | --- | --- | ---: | --- | --- | ---: | --- | --- |",
        ])
        for case in cases:
            cid = case.get("id") or "-"
            title = str(case.get("title") or "").replace("|", "\\|")
            bkt = case.get("granularity_bucket") or "-"
            exp = case.get("expected") or "-"
            pred = case.get("predicted_node_id") or "(abstain)"
            conf = case.get("confidence")
            conf_str = f"{float(conf):.4f}" if isinstance(conf, (int, float)) else "-"
            auto = "-" if case.get("auto") is None else str(case.get("auto"))
            rating = case.get("rating") or "-"
            cs = case.get("closeness_score")
            cs_str = f"{float(cs):.2f}" if isinstance(cs, (int, float)) else "n/a"
            fm = case.get("failure_mode") or "-"
            owner = case.get("suggested_owner_role") or "-"
            lines.append(
                f"| `{cid}` | {title} | `{bkt}` | `{exp}` | `{pred}` | {conf_str} | {auto} | `{rating}` | {cs_str} | `{fm}` | `{owner}` |"
            )
        return "\n".join(lines)

    # text format
    lines = [
        f"passed {passed}/{total}, triaged {triaged}, mean_closeness={closeness_str}",
    ]
    if by_bucket:
        bucket_parts = []
        for bkey, info in by_bucket.items():
            bc = info.get("mean_closeness")
            bc_str = f"{bc:.4f}" if isinstance(bc, (int, float)) else "n/a"
            bucket_parts.append(f"{bkey}={info.get('passed', 0)}/{info.get('total', 0)} ({bc_str})")
        lines.append("buckets: " + ", ".join(bucket_parts))
    if by_rating:
        lines.append("ratings: " + ", ".join(f"{k}={v}" for k, v in sorted(by_rating.items())))
    if by_failure_mode:
        lines.append("failure_modes: " + ", ".join(f"{k}={v}" for k, v in sorted(by_failure_mode.items())))
    for case in cases:
        if case.get("verdict") != "correct":
            cs = case.get("closeness_score")
            cs_str = f"{float(cs):.2f}" if isinstance(cs, (int, float)) else "n/a"
            lines.append(
                f"  [{case.get('verdict')}|{case.get('rating')}:{cs_str}|{case.get('granularity_bucket')}] "
                f"{case.get('id')}: {case.get('title')} "
                f"(pred={case.get('predicted_node_id') or 'abstain'}, exp={case.get('expected') or '-'})"
            )
    return "\n".join(lines)

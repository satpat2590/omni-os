"""Offline evaluation harness for Soul Tree classifiers.

A case expects either an abstention or one or more tag paths:

    {"id", "title", "description", "expected_category", "expected_path", "accepted_paths",
     "expected_paths": [{"category": "...", "path": [...]}, ...], "expect_abstain"}

``expected_path`` / ``accepted_paths`` grade the primary prediction (exact path accuracy).
``expected_paths`` lists every tag the task should carry (for example a skill tag and a venture
tag); the primary prediction is exact when it is any of them, and the full predicted set (the
primary plus any ``secondary`` results a classifier returns) is graded with set precision/recall.

Besides right/wrong, every case gets a graded closeness score (how near the answer is in the
tree) and, when the classifier exposes a candidate ranking in its trace, Recall@k, reciprocal
rank and nDCG. See ``path_closeness`` and ``ranking_metrics``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .base import SoulTreeClassifier, SoulTreeView, TreeNode

DEFAULT_BENCHMARK_PATH = Path(__file__).resolve().with_name("benchmark.json")
REAL_BENCHMARK_PATH = Path(__file__).resolve().with_name("benchmark_real.json")
CURATED_BENCHMARK_PATH = Path(__file__).resolve().with_name("benchmark_curated.json")
DEFAULT_SNAPSHOTS_DIR = Path(__file__).resolve().parents[3] / "soul_tree" / "snapshots"
BENCHMARK_ALIASES = {
    "default": DEFAULT_BENCHMARK_PATH,
    "real": REAL_BENCHMARK_PATH,
    "curated": CURATED_BENCHMARK_PATH,
}
ECE_BINS = 10
UNCLASSIFIED = "unclassified"

# Graded closeness, per answered tag against the gold tag it is nearest to. The ordering matters
# more than the values: exact (1.0) > ancestor of gold > deeper LCA > same root, other branch
# (ROOT_CREDIT) > abstained when it should have answered (ABSTAIN_CREDIT) > wrong root (0.0) >
# answered when it should have abstained (FALSE_ANSWER_PENALTY).
ROOT_CREDIT = 0.25
DEPTH_CREDIT = 0.5
ANCESTOR_BONUS = 0.15
ABSTAIN_CREDIT = 0.15
FALSE_ANSWER_PENALTY = -0.5
RANK_CUTOFFS = (1, 3, 5)
NDCG_K = 5
RANKING_DEPTH = 10
# Trace scopes whose ``scores`` rank candidate nodes across the whole tree (the flat
# backends). Without one, the ranking is read off a hierarchical walk instead.
GLOBAL_RANKING_SCOPES = frozenset({"flat_multilabel"})

PathKey = tuple[str, tuple[str, ...]]


def resolve_benchmark_path(path: str | Path | None = None) -> Path:
    """A benchmark file path, or one of the bundled aliases ``default``, ``real``, ``curated``."""
    if path is None:
        return DEFAULT_BENCHMARK_PATH
    alias = BENCHMARK_ALIASES.get(str(path).strip().lower())
    return alias if alias is not None else Path(path)


def load_benchmark(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load evaluation cases from a JSON benchmark file (or a bundled alias)."""
    target = resolve_benchmark_path(path)
    data = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        return list(data["cases"])
    if isinstance(data, list):
        return list(data)
    raise ValueError(f"Benchmark JSON must be a list or an object with a 'cases' list: {target}")


def _key(category: Any, path: Iterable[Any]) -> tuple[str, tuple[str, ...]]:
    return (str(category or ""), tuple(str(p) for p in path))


def expected_set(case: dict[str, Any]) -> set[tuple[str, tuple[str, ...]]]:
    """Every (category, path) the case expects; empty for an abstention case."""
    if case.get("expect_abstain"):
        return set()
    raw = case.get("expected_paths")
    if raw:
        return {_key(item.get("category"), item.get("path") or []) for item in raw}
    path = list(case.get("expected_path") or [])
    return {_key(case.get("expected_category"), path)} if path else set()


def predicted_set(result: Any) -> set[tuple[str, tuple[str, ...]]]:
    """The primary prediction plus any ``secondary`` results; empty when it abstained."""
    if result.method == "needs_context" or not result.path:
        return set()
    out = {_key(result.category, result.path)}
    for extra in getattr(result, "secondary", None) or ():
        if getattr(extra, "path", None):
            out.add(_key(extra.category, extra.path))
    return out


def expected_calibration_error(points: Sequence[tuple[float, bool]], bins: int = ECE_BINS) -> float | None:
    """ECE over (confidence, correct) pairs for answered cases; None with no answers."""
    if not points:
        return None
    total = len(points)
    ece = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(c, ok) for c, ok in points if (lo <= c < hi) or (b == bins - 1 and c == 1.0)]
        if not sel:
            continue
        conf = sum(c for c, _ in sel) / len(sel)
        acc = sum(1 for _, ok in sel if ok) / len(sel)
        ece += abs(acc - conf) * len(sel) / total
    return round(ece, 4)


def load_benchmarks(paths: str | Path | Sequence[str | Path] | None = None) -> list[dict[str, Any]]:
    """Load and concatenate several benchmarks; ``"curated,real"`` is accepted as one string."""
    if paths is None:
        return load_benchmark(None)
    if isinstance(paths, (str, Path)):
        items: list[str | Path] = [p.strip() for p in str(paths).split(",") if p.strip()]
    else:
        items = list(paths)
    cases: list[dict[str, Any]] = []
    for item in items:
        cases.extend(load_benchmark(item))
    return cases


def gold_slots(case: Mapping[str, Any]) -> list[set[PathKey]]:
    """The tags a case expects, each as the set of paths that count for it.

    The primary slot holds ``expected_path`` plus its ``accepted_paths``; every other entry of
    ``expected_paths`` is its own slot. Empty for an abstention case.
    """
    expected = expected_set(dict(case))
    if not expected:
        return []
    category = case.get("expected_category") or sorted(expected)[0][0]
    primary_path = list(case.get("expected_path") or [])
    primary = _key(category, primary_path) if primary_path else sorted(expected)[0]
    slot = {primary}
    for alt in case.get("accepted_paths") or ():
        if alt:
            slot.add(_key(category, alt))
    slots = [slot]
    for key in sorted(expected - {primary}):
        slots.append({key})
    return slots


def node_closeness(pred: PathKey, gold: PathKey) -> float:
    """How near one predicted path is to one gold path, in [0, 1].

    1.0 when equal, 0.0 across roots. Within a root, ``ROOT_CREDIT`` plus ``DEPTH_CREDIT`` times the
    shared-prefix depth over the deeper of the two paths, plus ``ANCESTOR_BONUS`` when the
    prediction is an ancestor of the gold path (right branch, just not specific enough).
    """
    if pred == gold:
        return 1.0
    (p_cat, p_path), (g_cat, g_path) = pred, gold
    if p_cat != g_cat:
        return 0.0
    lca = 0
    for a, b in zip(p_path, g_path):
        if a != b:
            break
        lca += 1
    deepest = max(len(p_path), len(g_path), 1)
    score = ROOT_CREDIT + DEPTH_CREDIT * lca / deepest
    if p_path and lca == len(p_path) < len(g_path):
        score += ANCESTOR_BONUS
    return round(min(score, 0.95), 4)


def _slot_closeness(pred: PathKey, slot: set[PathKey]) -> float:
    return max((node_closeness(pred, gold) for gold in slot), default=0.0)


def path_closeness(predicted: set[PathKey], slots: Sequence[set[PathKey]], *, expect_abstain: bool) -> float:
    """Graded score of one case's predicted tag set.

    Abstention cases score 1.0 when abstained and ``FALSE_ANSWER_PENALTY`` when answered.
    Otherwise an abstention scores ``ABSTAIN_CREDIT`` and an answer scores the harmonic mean of
    gold coverage (each gold slot's nearest prediction) and prediction precision (each
    prediction's nearest gold slot), so extra wrong tags cost as much as missing ones.
    """
    if expect_abstain:
        return 1.0 if not predicted else FALSE_ANSWER_PENALTY
    if not predicted:
        return ABSTAIN_CREDIT
    if not slots:
        return 1.0
    coverage = sum(max(_slot_closeness(p, slot) for p in predicted) for slot in slots) / len(slots)
    precision = sum(max(_slot_closeness(p, slot) for slot in slots) for p in predicted) / len(predicted)
    if coverage + precision == 0:
        return 0.0
    return round(2 * coverage * precision / (coverage + precision), 4)


def ranked_candidates(
    result: Any,
    tree: SoulTreeView,
    *,
    depth: int = RANKING_DEPTH,
) -> tuple[list[PathKey], str]:
    """The classifier's ranked candidate paths, best first, and where the ranking came from.

    The returned tags come first (primary, then ``secondary``). The rest is read from the trace:
    the last step with a tree-wide ranking scope (``"global"``) when there is one, else every
    step's node scores from the deepest level up (``"tree_walk"``: the chosen leaf's siblings
    before its parent's siblings). ``"returned"`` means the trace carried no node scores.
    """
    ranked: list[PathKey] = []
    seen: set[PathKey] = set()

    def push(key: PathKey) -> None:
        if key[1] and key not in seen:
            seen.add(key)
            ranked.append(key)

    if result.method != "needs_context" and result.path:
        push(_key(result.category, result.path))
        for extra in getattr(result, "secondary", None) or ():
            if getattr(extra, "path", None):
                push(_key(extra.category, extra.path))

    def node_keys(scores: Mapping[str, float]) -> list[PathKey]:
        keys = []
        for node_id, _score in sorted(scores.items(), key=lambda kv: (-float(kv[1]), kv[0])):
            node = tree.get_node(str(node_id))
            if node is not None:
                keys.append(_key(node.category, node.path))
        return keys

    trace = list(getattr(result, "trace", None) or ())
    global_steps = [s for s in trace if s.scope in GLOBAL_RANKING_SCOPES and s.scores]
    source = "returned"
    if global_steps:
        for key in node_keys(global_steps[-1].scores):
            push(key)
        source = "global"
    else:
        for step in sorted(trace, key=lambda s: -int(s.level)):
            keys = node_keys(step.scores or {})
            if keys:
                source = "tree_walk"
            for key in keys:
                push(key)
    return ranked[:depth], source


def ranking_metrics(
    ranked: Sequence[PathKey],
    slots: Sequence[set[PathKey]],
    *,
    cutoffs: Sequence[int] = RANK_CUTOFFS,
    ndcg_k: int = NDCG_K,
) -> dict[str, Any]:
    """Recall@k, reciprocal rank and nDCG@k of a ranking against the gold slots.

    A ranked path is relevant when it matches a slot not yet matched higher up, so each gold tag
    counts once and an accepted alternate stands in for its slot.
    """
    if not slots:
        return {}
    hit_rank: dict[int, int] = {}
    for rank, key in enumerate(ranked, 1):
        for idx, slot in enumerate(slots):
            if idx not in hit_rank and key in slot:
                hit_rank[idx] = rank
                break
    out: dict[str, Any] = {}
    for k in cutoffs:
        out[f"recall_at_{k}"] = round(sum(1 for r in hit_rank.values() if r <= k) / len(slots), 4)
    first = min(hit_rank.values(), default=None)
    out["reciprocal_rank"] = round(1.0 / first, 4) if first else 0.0
    out["rank_of_gold"] = first
    dcg = sum(1.0 / math.log2(r + 1) for r in hit_rank.values() if r <= ndcg_k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(slots), ndcg_k) + 1))
    out[f"ndcg_at_{ndcg_k}"] = round(dcg / idcg, 4) if idcg else 0.0
    return out


class GradedTally:
    """Accumulates graded closeness and ranking metrics over the cases of one run."""

    def __init__(self) -> None:
        self.scores: list[float] = []
        self.ranking_rows: list[dict[str, Any]] = []
        self.sources: dict[str, int] = {}

    def add(self, case: Mapping[str, Any], result: Any, tree: SoulTreeView) -> dict[str, Any]:
        """Grade one case; returns the per-case fields to merge into its diagnostics."""
        expect_abstain = bool(case.get("expect_abstain", False))
        slots = gold_slots(case)
        closeness = path_closeness(predicted_set(result), slots, expect_abstain=expect_abstain)
        self.scores.append(closeness)
        row: dict[str, Any] = {"closeness": closeness}
        if not expect_abstain and slots:
            ranked, source = ranked_candidates(result, tree)
            metrics = ranking_metrics(ranked, slots)
            self.ranking_rows.append(metrics)
            self.sources[source] = self.sources.get(source, 0) + 1
            row.update(
                rank_of_gold=metrics.get("rank_of_gold"),
                ranking_source=source,
                top_k=[{"category": c, "path": list(p)} for c, p in ranked[: max(RANK_CUTOFFS)]],
            )
        return row

    def summary(self) -> dict[str, Any]:
        """Run-level means: ``graded_score``, ``recall_at_k``, ``mrr``, ``ndcg_at_k``."""
        out: dict[str, Any] = {
            "graded_score": round(sum(self.scores) / len(self.scores), 4) if self.scores else None,
            "ranked_cases": len(self.ranking_rows),
            "ranking_sources": dict(sorted(self.sources.items())),
        }
        rows = self.ranking_rows
        for k in RANK_CUTOFFS:
            name = f"recall_at_{k}"
            out[name] = round(sum(r[name] for r in rows) / len(rows), 4) if rows else None
        out["mrr"] = round(sum(r["reciprocal_rank"] for r in rows) / len(rows), 4) if rows else None
        name = f"ndcg_at_{NDCG_K}"
        out[name] = round(sum(r[name] for r in rows) / len(rows), 4) if rows else None
        return out


def evaluate(
    classifier: SoulTreeClassifier,
    tree: SoulTreeView | None = None,
    cases: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate a SoulTreeClassifier against a labeled benchmark dataset.

    Reports root accuracy, exact path accuracy, abstention accuracy, the wrong-answer rate
    (answered but wrong, which is worse than abstaining), set precision/recall/F1 over all tag
    paths, a per-root confusion table, expected calibration error, average candidates evaluated,
    context reduction, the graded closeness score with Recall@k / MRR / nDCG over the candidate
    ranking (see ``GradedTally``), and per-case diagnostics.
    """
    tree = tree or SoulTreeView.load_default()
    dataset = list(cases) if cases is not None else load_benchmark()

    classifiable_total = 0
    root_correct = 0
    exact_correct = 0
    strict_exact_correct = 0
    abstain_total = 0
    abstain_correct = 0
    overall_correct = 0
    wrong_answers = 0
    total_candidates_evaluated = 0
    tp = fp = fn = 0
    confusion: dict[str, dict[str, int]] = {}
    calibration: list[tuple[float, bool]] = []
    diagnostics: list[dict[str, Any]] = []
    graded = GradedTally()

    for idx, case in enumerate(dataset, 1):
        case_id = str(case.get("id") or f"case-{idx:02d}")
        title = str(case["title"])
        description = str(case.get("description") or "")
        hint = case.get("hint")
        expect_abstain = bool(case.get("expect_abstain", False))
        expected = expected_set(case)
        expected_category = case.get("expected_category")
        expected_path = list(case.get("expected_path") or [])
        if not expected_category and expected:
            expected_category = sorted(expected)[0][0]
        accepted_paths = [list(p) for p in case.get("accepted_paths") or []]
        if expected_path and expected_path not in accepted_paths:
            accepted_paths.insert(0, expected_path)
        accepted_keys = {_key(expected_category, p) for p in accepted_paths} | expected

        result = classifier.classify(
            title=title,
            description=description,
            hint=hint,
            tree=tree,
        )
        total_candidates_evaluated += result.candidates_evaluated
        did_abstain = result.method == "needs_context" or not result.path
        predicted = predicted_set(result)
        primary_key = _key(result.category, result.path)
        if primary_key in predicted and primary_key in accepted_keys and primary_key not in expected:
            # An accepted alternate stands in for the expected primary path.
            primary_expected = _key(expected_category, expected_path)
            predicted = (predicted - {primary_key}) | {primary_expected}

        tp += len(predicted & expected)
        fp += len(predicted - expected)
        fn += len(expected - predicted)

        if expect_abstain:
            abstain_total += 1
            abstain_ok = did_abstain
            if abstain_ok:
                abstain_correct += 1
                overall_correct += 1
            else:
                wrong_answers += 1
            root_ok = None
            exact_ok = None
            strict_exact_ok = None
            passed = abstain_ok
            expected_roots = {UNCLASSIFIED}
        else:
            classifiable_total += 1
            expected_roots = {cat for cat, _ in expected} or {str(expected_category)}
            root_ok = (not did_abstain) and (result.category in expected_roots)
            exact_ok = root_ok and (
                (not accepted_keys and bool(result.path)) or (primary_key in accepted_keys)
            )
            strict_exact_ok = (not did_abstain) and (
                (not expected and bool(result.path)) or (predicted == expected)
            )
            if root_ok:
                root_correct += 1
            if exact_ok:
                exact_correct += 1
                overall_correct += 1
            elif not did_abstain:
                wrong_answers += 1
            if strict_exact_ok:
                strict_exact_correct += 1
            abstain_ok = None
            passed = exact_ok

        got_root = UNCLASSIFIED if did_abstain else result.category
        for exp_root in sorted(expected_roots):
            row = confusion.setdefault(exp_root, {})
            row[got_root] = row.get(got_root, 0) + 1
        if not did_abstain:
            calibration.append((max(0.0, min(1.0, float(result.confidence))), bool(passed)))

        diagnostics.append(
            {
                "id": case_id,
                "title": title,
                "description": description,
                "hint": hint,
                "expect_abstain": expect_abstain,
                "expected_category": expected_category,
                "expected_path": expected_path,
                "expected_paths": [{"category": c, "path": list(p)} for c, p in sorted(expected)],
                "predicted_category": result.category,
                "predicted_path": list(result.path),
                "predicted_paths": [{"category": c, "path": list(p)} for c, p in sorted(predicted)],
                "predicted_node_id": result.node_id,
                "method": result.method,
                "confidence": result.confidence,
                "abstain_reason": result.abstain_reason,
                "candidates_evaluated": result.candidates_evaluated,
                "root_ok": root_ok,
                "exact_ok": exact_ok,
                "strict_exact_ok": strict_exact_ok,
                "abstain_ok": abstain_ok,
                "passed": passed,
                **graded.add(case, result, tree),
            }
        )

    total_cases = len(dataset)
    avg_candidates = (total_candidates_evaluated / total_cases) if total_cases else 0.0
    total_nodes = tree.total_nodes
    context_reduction = (
        max(0.0, 1.0 - (avg_candidates / total_nodes)) if total_nodes > 0 else 0.0
    )
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return {
        "tree_name": tree.name,
        "classifier_name": getattr(classifier, "name", type(classifier).__name__),
        "total_cases": total_cases,
        "classifiable_cases": classifiable_total,
        "abstain_cases": abstain_total,
        "root_accuracy": round(root_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "exact_path_accuracy": round(exact_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "strict_exact_match": round(strict_exact_correct / classifiable_total, 4) if classifiable_total else 1.0,
        "abstention_accuracy": round(abstain_correct / abstain_total, 4) if abstain_total else 1.0,
        "overall_accuracy": round(overall_correct / total_cases, 4) if total_cases else 1.0,
        "wrong_answer_rate": round(wrong_answers / total_cases, 4) if total_cases else 0.0,
        "path_precision": round(precision, 4),
        "path_recall": round(recall, 4),
        "path_f1": round(f1, 4),
        "expected_calibration_error": expected_calibration_error(calibration),
        "answered_cases": len(calibration),
        "root_confusion": confusion,
        "avg_candidates_evaluated": round(avg_candidates, 2),
        "total_tree_nodes": total_nodes,
        "context_reduction_ratio": round(context_reduction, 4),
        **graded.summary(),
        "cases": diagnostics,
    }


def seed_cases_from_tasks(tasks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn ``atma task list --json`` output into benchmark cases.

    A task whose classification method is ``manual`` is gold: its tag paths become
    ``expected_paths``. Every other task is emitted with ``needs_label: true`` and its current
    paths under ``current_paths``, for a person (or a teacher model, then a person) to label.
    """
    cases: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for task in tasks:
        title = str(task.get("title") or "").strip()
        description = str(task.get("description") or "").strip()
        if not title or (title.lower(), description.lower()) in seen:
            continue
        seen.add((title.lower(), description.lower()))
        cls = task.get("classification") or {}
        paths: list[dict[str, Any]] = []
        # The classification snapshot holds full paths; task_tags rows only carry a tag name.
        for item in cls.get("paths") or []:
            if isinstance(item, dict) and item.get("path"):
                paths.append({"category": item.get("category"), "path": list(item["path"])})
        if not paths and cls.get("path"):
            paths.append({"category": cls.get("assigned_category") or task.get("category"), "path": list(cls["path"])})
        if not paths:
            for tag in task.get("tags") or []:
                if isinstance(tag, dict) and tag.get("name"):
                    paths.append({"category": tag.get("category") or task.get("category"),
                                  "path": [tag["name"]], "partial": True})
        case: dict[str, Any] = {
            "id": f"task-{task.get('id')}",
            "title": title,
            "description": description,
            "source": "atma-task",
        }
        if cls.get("method") == "manual" and paths and not any(p.get("partial") for p in paths):
            case["expected_paths"] = paths
            case["expected_category"] = paths[0]["category"]
            case["expected_path"] = paths[0]["path"]
        else:
            case["needs_label"] = True
            case["current_paths"] = paths
            case["current_method"] = cls.get("method")
        cases.append(case)
    return cases


def _norm_text(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def _case_text_key(case: Mapping[str, Any]) -> tuple[str, str]:
    return (_norm_text(case.get("title")), _norm_text(case.get("description")))


def seed_curated_from_live(
    feedback_rows: Sequence[dict[str, Any]] = (),
    tasks: Sequence[dict[str, Any]] = (),
    *,
    existing: Sequence[Mapping[str, Any]] = (),
    split: str = "holdout",
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """New gold cases from live usage, to append to the curated benchmark's holdout split.

    Sources: owner feedback rows (``atma task feedback --json``, the latest row per task wins)
    and manually tagged tasks (``atma task list --json`` through ``seed_cases_from_tasks``).
    Feedback wins when both cover a task. Cases that only correct the root, still need a label,
    or repeat the text of a case in ``existing`` (pass every benchmark you evaluate on) are
    dropped. Returns the new cases and per-reason counts.

    The distillation pipeline also trains on owner feedback, so pass the benchmark these cases
    land in to ``atma-distill --exclude`` to keep the holdout unseen.
    """
    from .distill import cases_from_feedback

    seen = {_case_text_key(c) for c in existing}
    stats = {"feedback": 0, "tasks": 0, "added": 0, "duplicate": 0, "unlabeled": 0}
    added: list[dict[str, Any]] = []
    sources = (
        ("live-feedback", cases_from_feedback(list(feedback_rows)) if feedback_rows else []),
        ("live-manual-tag", seed_cases_from_tasks(list(tasks)) if tasks else []),
    )
    for source, cases in sources:
        for case in cases:
            stats["feedback" if source == "live-feedback" else "tasks"] += 1
            if case.get("needs_label") or not case.get("expected_paths"):
                stats["unlabeled"] += 1
                continue
            key = _case_text_key(case)
            if key in seen:
                stats["duplicate"] += 1
                continue
            seen.add(key)
            case_id = str(case.get("id") or f"live-{len(added) + 1}")
            new_case = {
                "id": case_id if case_id.startswith("live-") else f"live-{case_id}",
                "title": case["title"],
                "description": case.get("description") or "",
                "expected_category": case["expected_category"],
                "expected_path": list(case["expected_path"]),
                "expect_abstain": False,
                "split": split,
                "source": source,
            }
            if len(case["expected_paths"]) > 1:
                new_case["expected_paths"] = [
                    {"category": p["category"], "path": list(p["path"])} for p in case["expected_paths"]
                ]
            added.append(new_case)
            stats["added"] += 1
    return added, stats


def _parse_iso_timestamp(value: Any) -> datetime:
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.min.replace(tzinfo=timezone.utc)


def _is_marked_trained(snapshot: Mapping[str, Any]) -> bool:
    manifest = snapshot.get("trained_manifest")
    return isinstance(manifest, Mapping) and bool(manifest.get("marked_trained"))


def _snapshot_sort_key(path: Path, snapshot: Mapping[str, Any]) -> tuple[datetime, datetime, str]:
    manifest = snapshot.get("trained_manifest")
    manifest_ts = None
    if isinstance(manifest, Mapping):
        manifest_ts = manifest.get("created_at") or manifest.get("marked_at")
    return (
        _parse_iso_timestamp(snapshot.get("created_at")),
        _parse_iso_timestamp(manifest_ts),
        path.name,
    )


def load_latest_trained_snapshot(
    snapshots_dir: str | Path | None = None,
    *,
    nlp_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Load the trained Soul Tree snapshot defining the model's known node set.

    When ``nlp_dir`` contains a ``manifest.json`` with a ``tree_hash`` that matches a
    snapshot's ``structure_hash``, that matching snapshot is returned (preferring one
    marked trained). Otherwise, returns the most recent snapshot in ``snapshots_dir``
    with ``trained_manifest.marked_trained == True``.
    """
    snap_dir = Path(snapshots_dir).expanduser() if snapshots_dir is not None else DEFAULT_SNAPSHOTS_DIR
    if not snap_dir.is_dir():
        raise FileNotFoundError(f"Soul Tree snapshots directory not found: {snap_dir}")

    snapshots: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(snap_dir.glob("*.json")):
        if path.name == "latest.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "nodes" in data and "structure_hash" in data:
            snapshots.append((path, data))

    if nlp_dir is not None:
        manifest_path = Path(nlp_dir).expanduser() / "manifest.json"
        if manifest_path.is_file():
            try:
                raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw_manifest = None
            tree_hash = (
                str(raw_manifest.get("tree_hash") or "").strip()
                if isinstance(raw_manifest, Mapping)
                else ""
            )
            if tree_hash:
                matching = [
                    (path, snap)
                    for path, snap in snapshots
                    if str(snap.get("structure_hash") or "") == tree_hash
                ]
                if matching:
                    matching.sort(
                        key=lambda item: (1 if _is_marked_trained(item[1]) else 0, _snapshot_sort_key(*item)),
                        reverse=True,
                    )
                    return matching[0][1]

    trained = [(path, snap) for path, snap in snapshots if _is_marked_trained(snap)]
    if not trained:
        raise FileNotFoundError(
            f"No trained Soul Tree snapshot (trained_manifest.marked_trained=true) found in {snap_dir}"
        )
    trained.sort(key=lambda item: _snapshot_sort_key(*item), reverse=True)
    return trained[0][1]


def trained_node_ids_from_snapshot(snapshot: Mapping[str, Any]) -> frozenset[str]:
    """Return the set of Soul Tree node IDs present in a trained snapshot."""
    nodes = snapshot.get("nodes")
    if isinstance(nodes, Mapping):
        return frozenset(str(node_id) for node_id in nodes.keys())
    if isinstance(nodes, Sequence) and not isinstance(nodes, (str, bytes)):
        ids: set[str] = set()
        for item in nodes:
            if isinstance(item, Mapping) and item.get("id"):
                ids.add(str(item["id"]))
            elif isinstance(item, str) and item:
                ids.add(item)
        return frozenset(ids)
    raise ValueError("Snapshot must contain a 'nodes' mapping or sequence.")


def split_cases_by_trained_nodes(
    cases: Sequence[dict[str, Any]],
    trained_node_ids: Iterable[str],
    *,
    tree: SoulTreeView | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition benchmark cases into ``(trained_cases, untrained_cases)``.

    A case belongs to ``trained_cases`` when it expects abstention (OOD/abstention
    regressions remain gated during expansion) OR every expected path resolves to a node
    ID present in ``trained_node_ids``. Cases targeting any newly expanded node not in
    ``trained_node_ids`` go to ``untrained_cases``.
    """
    tree = tree or SoulTreeView.load_default()
    trained_ids = {str(nid) for nid in trained_node_ids}

    trained_cases: list[dict[str, Any]] = []
    untrained_cases: list[dict[str, Any]] = []
    for case in cases:
        if bool(case.get("expect_abstain", False)):
            trained_cases.append(case)
            continue
        expected = expected_set(case)
        if not expected:
            untrained_cases.append(case)
            continue
        all_trained = True
        for category, path in expected:
            node = tree.find_by_path(category, list(path))
            if node is None or node.id not in trained_ids:
                all_trained = False
                break
        if all_trained:
            trained_cases.append(case)
        else:
            untrained_cases.append(case)
    return trained_cases, untrained_cases


def _trained_ancestor(
    answer: Mapping[str, Any], tree: SoulTreeView, trained_ids: frozenset[str],
) -> TreeNode | None:
    """Project a new label onto the first known node, never past a known sub-branch."""
    node = tree.get_node(answer["predicted_node_id"])
    if (not node or node.id in trained_ids or node.category != answer["predicted_category"]
            or node.path != tuple(answer["predicted_path"])):
        return None
    while node.parent:
        parent = tree.get_node(node.parent)
        if not parent or parent.category != node.category or parent.path != node.path[:-1]:
            return None
        if parent.id in trained_ids:
            return parent
        node = parent
    return None


def evaluate_trained_split(
    classifier: SoulTreeClassifier,
    *,
    cases: Sequence[dict[str, Any]],
    trained_node_ids: Iterable[str],
    tree: SoulTreeView | None = None,
    snapshot_tag: str | None = None,
) -> dict[str, Any]:
    """Evaluate a classifier separately on trained-node cases vs newly expanded untrained-node cases."""
    tree = tree or SoulTreeView.load_default()
    trained_id_set = frozenset(str(nid) for nid in trained_node_ids)
    trained_cases, untrained_cases = split_cases_by_trained_nodes(
        cases, trained_id_set, tree=tree
    )
    trained_report = evaluate(classifier, tree=tree, cases=trained_cases)
    untrained_report = evaluate(classifier, tree=tree, cases=untrained_cases)

    # Grade expansion separately. Exact metrics, calibration, and the full holdout keep
    # the actual prediction, including errors between nodes already in the snapshot.
    wrong = descendants = 0
    for case, answer in zip(trained_cases, trained_report["cases"]):
        if answer["passed"] or not answer["predicted_paths"]:
            continue
        ancestor = _trained_ancestor(answer, tree, trained_id_set)
        if ancestor and any((ancestor.category, ancestor.path) in slot for slot in gold_slots(case)):
            answer["trained_ancestor"] = ancestor.id
            descendants += 1
        else:
            wrong += 1
    untrained_node_count = sum(1 for node in tree.nodes if node.id not in trained_id_set)
    tree_node_count = tree.total_nodes
    untrained_node_ratio = (
        round(untrained_node_count / tree_node_count, 4) if tree_node_count else 0.0
    )
    return {
        "new_descendant_answers": descendants,
        "regression_wrong_answer_rate": wrong / len(trained_cases) if trained_cases else None,
        "snapshot_tag": snapshot_tag,
        "trained_node_count": len(trained_id_set),
        "tree_node_count": tree_node_count,
        "untrained_node_count": untrained_node_count,
        "untrained_node_ratio": untrained_node_ratio,
        "total_cases": len(cases),
        "trained_case_count": len(trained_cases),
        "untrained_case_count": len(untrained_cases),
        "trained_coverage": (
            round(trained_report["answered_cases"] / len(trained_cases), 4)
            if trained_cases
            else None
        ),
        "untrained_coverage": (
            round(untrained_report["answered_cases"] / len(untrained_cases), 4)
            if untrained_cases
            else None
        ),
        "trained": trained_report,
        "untrained": untrained_report,
    }


def check_expansion_regression_gate(
    split_report: Mapping[str, Any],
    *,
    max_wrong_answer_rate: float = 0.07,
    min_answered_ratio: float = 0.90,
    min_answered_cases: int = 0,
    max_untrained_wrong_answer_rate: float | None = None,
    max_untrained_node_ratio: float | None = None,
) -> list[str]:
    """Enforce regression thresholds on trained nodes, with optional expansion-staleness guardrails.

    By default, untrained nodes are report-only during active Soul Tree expansion. Pass
    ``max_untrained_wrong_answer_rate`` or ``max_untrained_node_ratio`` to enforce an upper bound
    that signals expansion mode must end with a Tier 2 retrain and absolute holdout gate.

    Returns a list of failure messages (empty when the expansion gate passes).
    """
    trained = split_report["trained"]
    total = int(trained.get("total_cases") or 0)
    answered = int(trained.get("answered_cases") or 0)
    failures: list[str] = []
    if total <= 0:
        failures.append("Trained-node benchmark split is empty; cannot enforce regression gate.")
        return failures
    # Old saved reports predate projection. Their exact error rate is conservative.
    wrong_rate = float(split_report.get("regression_wrong_answer_rate", trained["wrong_answer_rate"]))
    if answered < min_answered_cases:
        failures.append(
            f"Trained-node answered_cases={answered} < minimum {min_answered_cases}"
        )
    coverage = answered / total
    if coverage < min_answered_ratio:
        failures.append(
            f"Trained-node coverage={coverage:.4f} ({answered}/{total}) < minimum {min_answered_ratio:.2f}"
        )
    if not 0 <= wrong_rate <= max_wrong_answer_rate:
        failures.append(
            f"Trained-node wrong_answer_rate={wrong_rate:.4f} outside [0, {max_wrong_answer_rate:.2f}]"
        )
    if max_untrained_node_ratio is not None:
        node_ratio = float(split_report.get("untrained_node_ratio") or 0.0)
        if node_ratio > max_untrained_node_ratio:
            failures.append(
                f"Expansion staleness exceeded: untrained_node_ratio={node_ratio:.4f} > "
                f"{max_untrained_node_ratio:.2f}; run a Tier 2 retrain and absolute holdout gate."
            )
    if max_untrained_wrong_answer_rate is not None:
        untrained = split_report.get("untrained") or {}
        if int(untrained.get("total_cases") or 0) > 0:
            u_wrong = float(untrained.get("wrong_answer_rate") or 0.0)
            if u_wrong > max_untrained_wrong_answer_rate:
                failures.append(
                    f"Untrained-node wrong_answer_rate={u_wrong:.4f} > "
                    f"{max_untrained_wrong_answer_rate:.2f}; run a Tier 2 retrain and absolute holdout gate."
                )
    return failures


def format_trained_split_summary(split_report: Mapping[str, Any]) -> str:
    """Render a concise multi-line report comparing trained (gated) vs untrained (report-only) slices."""
    tag = split_report.get("snapshot_tag") or "unknown"
    node_count = split_report.get("trained_node_count", 0)
    tree_nodes = split_report.get("tree_node_count")
    untrained_nodes = split_report.get("untrained_node_count")
    untrained_ratio = split_report.get("untrained_node_ratio")
    staleness = ""
    if tree_nodes is not None and untrained_nodes is not None and untrained_ratio is not None:
        staleness = f", untrained_nodes={untrained_nodes}/{tree_nodes} ({untrained_ratio:.1%})"
    trained = split_report["trained"]
    untrained = split_report["untrained"]
    t_cov = split_report.get("trained_coverage")
    u_cov = split_report.get("untrained_coverage")
    t_cov_str = f"{t_cov:.1%}" if t_cov is not None else "n/a"
    u_cov_str = f"{u_cov:.1%}" if u_cov is not None else "n/a"
    lines = [
        f"Real benchmark expansion split (trained snapshot={tag}, nodes={node_count}{staleness}):",
        (
            f"  Trained (gated):         cases={trained['total_cases']}, "
            f"answered={trained['answered_cases']} ({t_cov_str}), "
            f"exact={trained['exact_path_accuracy']:.1%}, "
            f"exact_wrong={trained['wrong_answer_rate']:.2%}, "
            f"new_descendants={split_report['new_descendant_answers']}, "
            f"regression_wrong={split_report['regression_wrong_answer_rate']:.2%}"
            if trained["total_cases"] else "  Trained (gated): cases=0"
        ),
        (
            f"  Untrained (report-only): cases={untrained['total_cases']}, "
            f"answered={untrained['answered_cases']} ({u_cov_str}), "
            f"exact={untrained['exact_path_accuracy']:.1%}, "
            f"wrong_rate={untrained['wrong_answer_rate']:.2%}"
            if untrained["total_cases"]
            else "  Untrained (report-only): cases=0 (all benchmark nodes present in trained snapshot)"
        ),
    ]
    return "\n".join(lines)

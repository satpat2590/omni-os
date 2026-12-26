"""Build training data for a small decision model that classifies tasks onto the Soul Tree.

The model answers exactly the requests :class:`DecisionModelScorer` makes at inference: one Jev
``choice`` question per tree level, whose options are that level's nodes plus ``abstain``. To keep
training and serving identical, rows are produced by a teacher-forced walk: the real
``HierarchicalClassifier`` and ``DecisionModelScorer`` run against a recording client that answers
each request from the case's gold paths. Every recorded request becomes a row::

    {"state": {...}, "questions": {"branch": {...}}, "gold": {"branch": {"probabilities": {...}}},
     "case_id", "source", "weight", "split"}

which is the ``{state, questions, gold}`` shape a Laya/Jev fine-tune reads. ``abstain`` has
level-specific semantics: at Level 0 (``scope == "roots"``) it means the task needs context
(vague, observer-only, or negated); at Level >= 1 it means STOP HERE at the current parent
category rather than forcing a narrower child. Multi-tag tasks (cross-root OR same-root) split
probability evenly at their divergence scope and walk every gold branch.

Sources, in order of trust: owner feedback (``classification_feedback``), reviewed cases (a
benchmark-format file), and teacher-generated cases. ``teacher_requests`` writes one generation
request per Soul Tree node for a strong model to answer with new cases in the benchmark format.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from utils.router import HISTORY_ONLY_KINDS

from .backends import DecisionModelScorer
from .base import SoulTreeView
from .eval import expected_set, load_benchmark
from .hierarchical import HierarchicalClassifier

ABSTAIN = "abstain"
SOURCE_WEIGHT = {"feedback": 3.0, "reviewed": 2.0, "teacher": 1.0}


class _GoldClient:
    """A Jev client stand-in that answers each level from the gold paths and records the request."""

    enabled = True

    def __init__(self, tree: SoulTreeView, gold: set[tuple[str, tuple[str, ...]]], root_only: str | None):
        self.tree = tree
        self.records: list[dict[str, Any]] = []
        self.root_only = root_only
        # Ordered unique child node ids on every gold path, keyed by parent scope (root name or parent node id).
        # Supports cross-root AND same-root multi-tag paths without silently dropping sibling targets.
        self.next_by_scope: dict[str, list[str]] = {}
        self.terminal_scopes: set[str] = set()
        self.roots: list[str] = []
        for category, path in sorted(gold):
            if category not in self.roots:
                self.roots.append(category)
            parent_scope = category
            for depth in range(1, len(path) + 1):
                node = tree.find_by_path(category, list(path[:depth]))
                if node is None:
                    raise ValueError(f"path not in the Soul Tree: {category}/{'/'.join(path)}")
                targets = self.next_by_scope.setdefault(parent_scope, [])
                if node.id not in targets:
                    targets.append(node.id)
                parent_scope = node.id
            self.terminal_scopes.add(parent_scope)
        if root_only and root_only not in self.roots:
            self.roots.append(root_only)

    def decide(self, state: dict[str, Any], questions: dict[str, Any]) -> dict[str, Any]:
        keys = list(questions["branch"]["criteria"].keys())
        scope = state.get("scope")
        if scope == "roots":
            chosen = [r for r in self.roots if r in keys]
            probs = {k: 0.0 for k in keys}
            if chosen:
                for r in chosen:
                    probs[r] = 1.0 / len(chosen)
            else:
                probs[ABSTAIN] = 1.0
        elif self.root_only:
            # Only the root is known (a category correction): record nothing below it.
            return {"branch": {"probabilities": {k: (1.0 if k == ABSTAIN else 0.0) for k in keys}}}
        else:
            scope_key = str(scope)
            targets = [t for t in self.next_by_scope.get(scope_key, []) if t in keys]
            if scope_key in self.terminal_scopes and ABSTAIN in keys and targets:
                targets = [*targets, ABSTAIN]
            probs = {k: 0.0 for k in keys}
            if targets:
                for target in targets:
                    probs[target] = 1.0 / len(targets)
            else:
                probs[ABSTAIN] = 1.0
        self.records.append({"state": state, "questions": questions,
                             "gold": {"branch": {"probabilities": probs}}})
        return {"branch": {"probabilities": probs}}


def _walker(client: _GoldClient) -> HierarchicalClassifier:
    # Thresholds only need to follow one-hot or even-split gold across cross-root or same-root branches.
    return HierarchicalClassifier(
        DecisionModelScorer(client=client),
        enable_catalog_fastpath=False,
        multi_root=True,
        multi_min_score=0.0,
        root_threshold=0.2,
        child_threshold=0.25,
        root_probe_margin=1.0,
        tie_margin=0.0,
        abstain_threshold=0.51,
    )


def rows_for_case(case: dict[str, Any], tree: SoulTreeView, *, source: str = "teacher") -> list[dict[str, Any]]:
    """Training rows for one case (a benchmark-format dict)."""
    gold = expected_set(case)
    root_only = case.get("root_only")
    if not gold and not case.get("expect_abstain") and not root_only:
        return []
    client = _GoldClient(tree, gold, root_only)
    _walker(client).classify(title=str(case["title"]), description=str(case.get("description") or ""), tree=tree)
    weight = float(case.get("weight") or SOURCE_WEIGHT.get(source, 1.0))
    return [dict(rec, case_id=str(case.get("id") or case["title"]), source=source, weight=weight)
            for rec in client.records]


def _norm(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def split_of(case: dict[str, Any], holdout: float) -> str:
    """A stable train/eval split by case text, so a task never lands on both sides."""
    key = f"{_norm(case.get('title'))}|{_norm(case.get('description'))}".encode()
    bucket = int(hashlib.sha256(key).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "eval" if bucket < holdout else "train"


def build_rows(
    sources: Iterable[tuple[str, Sequence[dict[str, Any]]]],
    tree: SoulTreeView,
    *,
    holdout: float = 0.15,
    exclude: Sequence[dict[str, Any]] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rows from every (source, cases) pair, deduplicated by text with the most trusted source winning.

    Cases whose text appears in ``exclude`` (the evaluation benchmark) are dropped, so the
    benchmark keeps measuring generalization.
    """
    banned = {(_norm(c.get("title")), _norm(c.get("description"))) for c in exclude}
    chosen: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    stats: dict[str, Any] = {"cases": 0, "excluded": 0, "skipped": 0, "rows": 0, "by_source": {}, "errors": []}
    for source, cases in sources:
        for case in cases:
            if case.get("needs_label"):
                stats["skipped"] += 1
                continue
            key = (_norm(case.get("title")), _norm(case.get("description")))
            if key in banned:
                stats["excluded"] += 1
                continue
            prior = chosen.get(key)
            if prior is None or SOURCE_WEIGHT.get(source, 1.0) > SOURCE_WEIGHT.get(prior[0], 1.0):
                chosen[key] = (source, case)
    rows: list[dict[str, Any]] = []
    for source, case in chosen.values():
        try:
            case_rows = rows_for_case(case, tree, source=source)
        except ValueError as exc:
            stats["errors"].append(f"{case.get('id') or case.get('title')}: {exc}")
            continue
        split = split_of(case, holdout)
        for row in case_rows:
            row["split"] = split
        rows.extend(case_rows)
        stats["cases"] += 1
        stats["by_source"][source] = stats["by_source"].get(source, 0) + 1
    stats["rows"] = len(rows)
    stats["train_rows"] = sum(1 for r in rows if r["split"] == "train")
    stats["eval_rows"] = stats["rows"] - stats["train_rows"]
    return rows, stats


def cases_from_feedback(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Owner feedback rows (``atma task feedback --json``) as cases; the latest row per task wins."""
    latest: dict[Any, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: (str(r.get("created_at") or ""), r.get("id") or 0)):
        latest[row["task_id"]] = row
    cases = []
    for row in latest.values():
        if row.get("kind") in HISTORY_ONLY_KINDS:
            continue  # the latest change was Atma's or a cleared node: no owner label for this task
        paths = [p for p in row.get("corrected_paths") or [] if p.get("path")]
        case: dict[str, Any] = {"id": f"feedback-{row['task_id']}", "title": row["title"],
                                "description": row.get("description") or ""}
        if paths:
            case["expected_paths"] = [{"category": p["category"], "path": list(p["path"])} for p in paths]
            case["expected_category"] = paths[0]["category"]
            case["expected_path"] = list(paths[0]["path"])
        elif row.get("corrected_category"):
            case["root_only"] = row["corrected_category"]
        else:
            continue
        cases.append(case)
    return cases


# Branches whose tasks frequently carry a second cross-root tag (for example technical interview
# coding drills that advance both CS algorithms and career interview prep, or freelance engineering
# deliverables). Keyed by node-id prefix.
TWO_TAG_PAIRS: dict[str, str] = {
    "mental/computer-science/algorithms": "financial/income-and-career/career-and-interviews",
    "financial/income-and-career/career-and-interviews": "mental/computer-science/algorithms",
    "mental/computer-science/software-engineering": "financial/income-and-career/freelance-and-consulting-admin",
    "financial/income-and-career/freelance-and-consulting-admin": "mental/computer-science/software-engineering",
}


def _pair_for(node_id: str, pairs: dict[str, str]) -> str | None:
    for prefix, other in pairs.items():
        if node_id == prefix or node_id.startswith(prefix + "/"):
            return other
    return None


def teacher_requests(
    tree: SoulTreeView, per_node: int = 40, pairs: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """One generation request per node: new task phrasings, sibling hard negatives, abstentions.

    Nodes under a ``pairs`` prefix also ask for two-tag tasks that belong both here and in the
    paired branch, so the distilled model learns the two-tag shape and not one tag or the other.
    """
    pairs = TWO_TAG_PAIRS if pairs is None else pairs
    by_id = {n.id: (c, n) for c in tree.roots for n in tree.descendants_of(c)}
    requests = []
    for category in tree.roots:
        for node in tree.descendants_of(category):
            pair_id = _pair_for(node.id, pairs)
            pair = by_id.get(pair_id) if pair_id else None
            two_tag = ""
            if pair:
                pair_cat, pair_node = pair
                pair_kids = [n.name for n in tree.descendants_of(pair_cat) if n.id.startswith(pair_node.id + "/")]
                two_tag = (
                    f" A task that spans both domains belongs here and under "
                    f"'{' > '.join([pair_cat, *pair_node.path])}'"
                    + (f" (or its most specific fitting node: {', '.join(pair_kids)})" if pair_kids else "")
                    + ": give both paths, this node's first. Make at least a third of the tasks such two-tag "
                    "tasks; keep the rest single-tag (belonging solely to this node)."
                )
            siblings = [n for n in tree.children_of(category, node.parent) if n.id != node.id]
            children = tree.children_of(category, node.id)
            boundary_cues = ""
            if node.includes:
                boundary_cues += f" Includes: {'; '.join(node.includes)}."
            if node.excludes:
                boundary_cues += f" Excludes: {'; '.join(node.excludes)}."
            requests.append({
                "node_id": node.id,
                "category": category,
                "path": list(node.path),
                "name": node.name,
                "description": node.description,
                "outcome": node.outcome,
                "examples": list(node.examples),
                "includes": list(node.includes),
                "excludes": list(node.excludes),
                "siblings": [{"name": s.name, "description": s.description} for s in siblings],
                "children": [{"name": c.name, "description": c.description} for c in children],
                "count": per_node,
                "instructions": (
                    f"Write {per_node} distinct tasks a person might type into a to-do app that belong exactly at "
                    f"'{' > '.join([category, *node.path])}'"
                    + (" and not in any of its children (so the classifier should stop at this parent node rather than forcing a narrower child)" if children else "")
                    + "."
                    + boundary_cues
                    + two_tag
                    + " Vary length, tone and detail: terse lowercase titles, typos, optional one-line "
                    "descriptions, first person. Do not copy the examples. Then write 5 near-miss tasks that "
                    "belong to a sibling instead (label them with that sibling's path) and 3 tasks that mention "
                    "this topic but should abstain at the root (expect_abstain=true: observing someone else, "
                    "negated, or too vague / needs_context). Answer as "
                    "JSON: {\"cases\": [{\"title\", \"description\", \"expected_paths\": [{\"category\", "
                    "\"path\"}] | null, \"expect_abstain\": bool}]}. Use path names exactly as given."
                ),
            })
    return requests


def validate_distill_rows(
    rows: Sequence[dict[str, Any]],
    tree: SoulTreeView,
    *,
    prob_tol: float = 1e-4,
) -> list[str]:
    """Validate distilled decision-model rows for probability normalization, tree validity, and split leakage."""
    errors: list[str] = []
    valid_ids = {n.id for n in tree.nodes} | set(tree.roots) | {ABSTAIN}
    train_texts: set[tuple[str, str]] = set()
    eval_texts: set[tuple[str, str]] = set()
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"row[{idx}]: expected object.")
            continue
        state = row.get("state") or {}
        questions = row.get("questions") or {}
        gold = row.get("gold") or {}
        branch_q = (questions.get("branch") or {}).get("criteria") or {}
        probs = ((gold.get("branch") or {}).get("probabilities")) or {}
        if not probs or not isinstance(probs, dict):
            errors.append(f"row[{idx}]: missing gold.branch.probabilities mapping.")
            continue
        total = 0.0
        for key, raw_p in probs.items():
            if key not in valid_ids:
                errors.append(f"row[{idx}]: gold option {key!r} is not in the Soul Tree or 'abstain'.")
            if branch_q and key not in branch_q:
                errors.append(f"row[{idx}]: gold option {key!r} is missing from question criteria.")
            try:
                val = float(raw_p)
            except (TypeError, ValueError):
                errors.append(f"row[{idx}]: non-numeric probability for {key!r}: {raw_p!r}.")
                continue
            if val < -prob_tol or val > 1.0 + prob_tol:
                errors.append(f"row[{idx}]: probability out of [0, 1] for {key!r}: {val}.")
            total += val
        if abs(total - 1.0) > prob_tol:
            errors.append(f"row[{idx}]: gold probabilities sum to {total:.6f}, expected 1.0.")
        title_key = _norm(state.get("title") or state.get("task") or row.get("title") or "")
        desc_key = _norm(state.get("description") or row.get("description") or "")
        text_key = (title_key, desc_key)
        if title_key:
            split = str(row.get("split") or "train")
            if split == "eval":
                eval_texts.add(text_key)
            else:
                train_texts.add(text_key)
    leaked = train_texts & eval_texts
    if leaked:
        errors.append(f"train/eval leakage detected: {len(leaked)} duplicate task text(s) appear in both splits.")
    return errors


def check_laya_promotion_gate(
    metrics: dict[str, Any],
    *,
    min_exact: float = 0.80,
    max_wrong_rate: float = 0.16,
    min_auto_precision: float = 0.90,
    max_ece: float = 0.15,
) -> list[str]:
    """Check real-benchmark promotion thresholds for a calibrated laya-atma decision model."""
    failures: list[str] = []
    exact = metrics.get("exact_path_accuracy", metrics.get("exact"))
    wrong = metrics.get("wrong_answer_rate", metrics.get("wrong"))
    precision = metrics.get("auto_tag_precision", metrics.get("auto_precision"))
    ece = metrics.get("ece")
    if exact is None:
        failures.append("missing metric: exact_path_accuracy")
    elif float(exact) < min_exact:
        failures.append(f"exact_path_accuracy={float(exact):.4f} < {min_exact:.2f}")
    if wrong is None:
        failures.append("missing metric: wrong_answer_rate")
    elif float(wrong) > max_wrong_rate:
        failures.append(f"wrong_answer_rate={float(wrong):.4f} > {max_wrong_rate:.2f}")
    if precision is None:
        failures.append("missing metric: auto_tag_precision")
    elif float(precision) < min_auto_precision:
        failures.append(f"auto_tag_precision={float(precision):.4f} < {min_auto_precision:.2f}")
    if ece is None:
        failures.append("missing metric: ece")
    elif float(ece) > max_ece:
        failures.append(f"ece={float(ece):.4f} > {max_ece:.2f}")
    return failures


def _write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _load_cases(path: str) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith(".jsonl"):
        out = []
        for line in text.splitlines():
            if line.strip():
                item = json.loads(line)
                out.extend(item["cases"] if isinstance(item, dict) and "cases" in item else [item])
        return out
    return load_benchmark(path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="atma-distill", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="Write per-level decision-model training rows.")
    b.add_argument("--teacher", action="append", default=[], help="Teacher-generated cases (.json or .jsonl).")
    b.add_argument("--reviewed", action="append", default=[], help="Owner-reviewed cases (benchmark format).")
    b.add_argument("--feedback", default=None, help="`atma task feedback --json` output.")
    b.add_argument("--exclude", action="append", default=[], help="Benchmark(s) to keep out of training.")
    b.add_argument("--tree", default=None, help="Soul Tree YAML (default: the configured tree).")
    b.add_argument("--holdout", type=float, default=0.15, help="Fraction of cases held out as split=eval.")
    b.add_argument("--out", required=True, help="Output .jsonl (one row per line).")

    t = sub.add_parser("teacher-prompts", help="Write one case-generation request per Soul Tree node.")
    t.add_argument("--tree", default=None)
    t.add_argument("--per-node", type=int, default=40)
    t.add_argument("--out", required=True)

    v = sub.add_parser("validate", help="Validate distilled .jsonl rows against the Soul Tree and check leakage.")
    v.add_argument("--rows", required=True, help="Distilled rows .jsonl file.")
    v.add_argument("--tree", default=None, help="Soul Tree YAML (default: the configured tree).")

    g = sub.add_parser("gate", help="Check calibrated laya-atma benchmark metrics against promotion thresholds.")
    g.add_argument("--metrics", required=True, help="JSON file holding benchmark evaluation metrics.")
    g.add_argument("--min-exact", type=float, default=0.80)
    g.add_argument("--max-wrong-rate", type=float, default=0.16)
    g.add_argument("--min-auto-precision", type=float, default=0.90)
    g.add_argument("--max-ece", type=float, default=0.15)

    args = parser.parse_args(argv)
    if args.cmd == "gate":
        metrics = json.loads(Path(args.metrics).read_text(encoding="utf-8"))
        failures = check_laya_promotion_gate(
            metrics,
            min_exact=args.min_exact,
            max_wrong_rate=args.max_wrong_rate,
            min_auto_precision=args.min_auto_precision,
            max_ece=args.max_ece,
        )
        print(json.dumps({"passed": not failures, "failures": failures}, indent=2))
        return 0 if not failures else 1
    tree = SoulTreeView.load_default(args.tree)
    if args.cmd == "validate":
        loaded_rows = [json.loads(line) for line in Path(args.rows).read_text(encoding="utf-8").splitlines() if line.strip()]
        errors = validate_distill_rows(loaded_rows, tree)
        print(json.dumps({"ok": not errors, "rows": len(loaded_rows), "errors": errors}, indent=2))
        return 0 if not errors else 1
    if args.cmd == "teacher-prompts":
        reqs = teacher_requests(tree, args.per_node)
        _write_jsonl(Path(args.out), reqs)
        print(json.dumps({"requests": len(reqs), "out": args.out}))
        return 0

    sources: list[tuple[str, list[dict[str, Any]]]] = []
    if args.feedback:
        sources.append(("feedback", cases_from_feedback(json.loads(Path(args.feedback).read_text()))))
    for path in args.reviewed:
        sources.append(("reviewed", _load_cases(path)))
    for path in args.teacher:
        sources.append(("teacher", _load_cases(path)))
    exclude = [c for path in args.exclude for c in load_benchmark(path)]
    rows, stats = build_rows(sources, tree, holdout=args.holdout, exclude=exclude)
    _write_jsonl(Path(args.out), rows)
    stats["out"] = args.out
    print(json.dumps(stats, indent=2))
    return 1 if stats["errors"] and not rows else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""CLI entrypoint for swappable hierarchical Atma classification."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .base import SoulTreeView, describe_classifiers, get_classifier
from .calibration import (
    CalibratedClassifier,
    DEFAULT_TARGET_PRECISION,
    Calibration,
    cross_validate,
    fit_platt,
    points_from_report,
    recommend_min_confidence,
)
from .eval import (
    NDCG_K,
    evaluate,
    load_benchmark,
    load_benchmarks,
    resolve_benchmark_path,
    seed_cases_from_tasks,
    seed_curated_from_live,
)
from .hierarchical import remap_tasks


def _print_json(payload: object) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _cmd_classify(args: argparse.Namespace) -> int:
    tree = SoulTreeView.load_default(args.tree)
    kwargs = {}
    if args.nlp_dir:
        kwargs["nlp_dir"] = args.nlp_dir
    classifier = get_classifier(args.backend, **kwargs)
    result = classifier.classify(
        title=args.title,
        description=args.description or "",
        hint=args.hint,
        tree=tree,
    )
    if args.json:
        _print_json(result.to_dict())
        return 0

    path_str = " / ".join(result.path) if result.path else "(abstained)"
    print(f"Category:   {result.category}")
    print(f"Path:       {path_str}")
    print(f"Node ID:    {result.node_id or '-'}")
    print(f"Confidence: {result.confidence:.3f}")
    print(f"Method:     {result.method}")
    if result.abstain_reason:
        print(f"Abstain:    {result.abstain_reason}")
    print(f"Evaluated:  {result.candidates_evaluated} / {tree.total_nodes} nodes ({tree.name})")
    for step in result.trace:
        print(
            f"  [L{step.level}] scope={step.scope} candidates={step.candidates_count} "
            f"chosen={step.chosen or '-'} score={step.score:.3f} ({step.reason})"
        )
    return 0


def _eval_classifier(args: argparse.Namespace):
    kwargs = {}
    if args.nlp_dir:
        kwargs["nlp_dir"] = args.nlp_dir
    if getattr(args, "multi_root", False):
        # As the router runs it (ATMA_CLASSIFIER_MULTI_ROOT=1): a task may carry two tags.
        kwargs["multi_root"] = True
    return get_classifier(args.backend, **kwargs)


def _eval_cases(args: argparse.Namespace):
    return load_benchmarks(args.benchmark) if args.benchmark else None


def _cmd_eval(args: argparse.Namespace) -> int:
    tree = SoulTreeView.load_default(args.tree)
    classifier = _eval_classifier(args)
    if args.calibration:
        classifier = CalibratedClassifier(classifier, Calibration.load(args.calibration))
    report = evaluate(classifier, tree=tree, cases=_eval_cases(args))
    if args.json:
        _print_json(report)
        return 0

    print(f"Odin backend:       {report['classifier_name']}")
    print(f"Soul Tree:          {report['tree_name']} ({report['total_tree_nodes']} nodes)")
    print(f"Cases:              {report['total_cases']} ({report['classifiable_cases']} classifiable, {report['abstain_cases']} abstain)")
    print(f"Root Accuracy:      {report['root_accuracy']:.1%}")
    print(f"Exact Path Acc:     {report['exact_path_accuracy']:.1%}")
    print(f"Strict Exact Match: {report['strict_exact_match']:.1%}")
    print(f"Abstention Acc:     {report['abstention_accuracy']:.1%}")
    print(f"Overall Accuracy:   {report['overall_accuracy']:.1%}")
    print(f"Wrong Answers:      {report['wrong_answer_rate']:.1%} (answered but wrong)")
    print(
        f"Tag Paths P/R/F1:   {report['path_precision']:.1%} / {report['path_recall']:.1%} / "
        f"{report['path_f1']:.1%}"
    )
    ece = report["expected_calibration_error"]
    print(f"Calibration (ECE):  {'-' if ece is None else f'{ece:.3f}'} over {report['answered_cases']} answered")

    def _num(value: object, pct: bool = False) -> str:
        if value is None:
            return "-"
        return f"{value:.1%}" if pct else f"{value:.3f}"

    print(f"Graded Score:       {_num(report['graded_score'])} (1 = exact, 0 = wrong root, <0 = answered an abstain case)")
    sources = ", ".join(f"{k}={v}" for k, v in report["ranking_sources"].items()) or "-"
    print(
        f"Ranking R@1/3/5:    {_num(report['recall_at_1'], True)} / {_num(report['recall_at_3'], True)} / "
        f"{_num(report['recall_at_5'], True)}  MRR {_num(report['mrr'])}  "
        f"nDCG@{NDCG_K} {_num(report[f'ndcg_at_{NDCG_K}'])} ({sources})"
    )
    print("Root confusion (expected -> predicted):")
    for exp_root, row in sorted(report["root_confusion"].items()):
        cells = ", ".join(f"{k}={v}" for k, v in sorted(row.items(), key=lambda kv: -kv[1]))
        print(f"  {exp_root:<13} {cells}")
    print(
        f"Avg Candidates:     {report['avg_candidates_evaluated']:.2f} / {report['total_tree_nodes']} "
        f"(context reduction {report['context_reduction_ratio']:.1%})"
    )
    failures = [c for c in report["cases"] if not c["passed"]]
    if failures:
        print(f"\nFailed cases ({len(failures)}):")
        for item in failures:
            exp = "ABSTAIN" if item["expect_abstain"] else f"{item['expected_category']}/{'/'.join(item['expected_path'])}"
            got = "ABSTAIN" if item["method"] == "needs_context" else f"{item['predicted_category']}/{'/'.join(item['predicted_path'])}"
            print(f"  - {item['id']}: expected {exp}, got {got} ({item['title']})")
    return 0


def _cmd_calibrate(args: argparse.Namespace) -> int:
    tree = SoulTreeView.load_default(args.tree)
    scorer = args.scorer or args.backend
    report = evaluate(_eval_classifier(args), tree=tree, cases=_eval_cases(args))
    points = points_from_report(report, scorer)
    a, b = fit_platt(points)
    gate, fine = recommend_min_confidence(points, target_precision=args.target_precision,
                                          total_cases=report["total_cases"], folds=args.folds)
    cv = cross_validate(points, total_cases=report["total_cases"], folds=args.folds)
    calibration = Calibration(a=a, b=b, scorer=scorer, model=args.model or "", cases=len(points),
                              source=str(args.benchmark or "benchmark.json"), min_confidence=gate)
    if args.out:
        calibration.save(args.out)
    payload = {"calibration": calibration.to_dict(), "cross_validation": cv,
               "target_precision": args.target_precision, "out": args.out}
    if args.json:
        _print_json(payload)
        return 0
    print(f"Fitted on:          {len(points)} answered {scorer} cases of {report['total_cases']}")
    print(f"Platt map:          a={a:.3f} b={b:.3f}")
    print(f"ECE raw -> held-out:{cv['raw_ece']:.3f} -> {cv['heldout_ece']:.3f} "
          f"({cv['folds']}-fold x {cv['repeats']})")
    print("Gate      raw auto/wrong   held-out auto/wrong  precision")
    for raw, held in zip(cv["raw_gate"], cv["heldout_gate"]):
        prec = "-" if held["precision"] is None else f"{held['precision']:.0%}"
        print(f"  >={raw['threshold']:<5} {raw['auto_tagged']:>5} / {raw['wrong']:<5}"
              f"      {held['auto_tagged']:>6} / {held['wrong']:<5}    {prec}")
    print(f"Recommended gate:   {'-' if gate is None else gate} "
          f"(lowest with held-out precision >= {args.target_precision:.0%} on enough cases)")
    if args.out:
        print(f"Wrote:              {args.out}")
    return 0


def _cmd_seed_benchmark(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.tasks_json).read_text(encoding="utf-8"))
    tasks = raw["tasks"] if isinstance(raw, dict) and isinstance(raw.get("tasks"), list) else raw
    if not isinstance(tasks, list):
        raise ValueError("Tasks JSON must be a list of task objects or {'tasks': [...]}.")
    cases = seed_cases_from_tasks(tasks)
    payload = {
        "version": 1,
        "name": args.name,
        "review_status": "draft: label every case with needs_label before using it as gold",
        "cases": cases,
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        gold = sum(1 for c in cases if "expected_paths" in c)
        print(f"wrote {len(cases)} cases ({gold} gold from manual tags) to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def _read_rows(path: str | None, key: str) -> list[dict]:
    if not path:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = raw[key] if isinstance(raw, dict) and isinstance(raw.get(key), list) else raw
    if not isinstance(rows, list):
        raise ValueError(f"{path} must be a JSON list or an object with a {key!r} list.")
    return rows


def _cmd_seed_curated(args: argparse.Namespace) -> int:
    if not args.feedback and not args.tasks_json:
        raise ValueError("Pass --feedback and/or --tasks-json.")
    target = resolve_benchmark_path(args.into)
    doc = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("cases"), list):
        raise ValueError(f"{target} must be an object with a 'cases' list.")
    existing = list(doc["cases"])
    for other in args.dedupe_against or ():
        existing.extend(load_benchmark(other))
    added, stats = seed_curated_from_live(
        _read_rows(args.feedback, "feedback"),
        _read_rows(args.tasks_json, "tasks"),
        existing=existing,
        split=args.split,
    )
    if not args.dry_run and added:
        doc["cases"].extend(added)
        target.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    payload = {"into": str(target), "dry_run": bool(args.dry_run), "stats": stats, "added": added}
    if args.json:
        _print_json(payload)
        return 0
    verb = "would add" if args.dry_run else "added"
    print(
        f"{verb} {stats['added']} live cases to {target} (split={args.split}); skipped "
        f"{stats['duplicate']} duplicates and {stats['unlabeled']} without full tag paths"
    )
    for case in added:
        print(f"  + {case['id']}: {case['title']} -> {case['expected_category']}/{'/'.join(case['expected_path'])}")
    return 0


def _cmd_backends(args: argparse.Namespace) -> int:
    items = describe_classifiers()
    if args.json:
        _print_json({"backends": items})
        return 0
    for item in items:
        print(f"{item['name']:<14} {item['description']}")
    return 0


def _cmd_remap(args: argparse.Namespace) -> int:
    tree = SoulTreeView.load_default(args.tree)
    classifier = get_classifier(args.backend)
    raw = json.loads(Path(args.tasks_json).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("tasks"), list):
        tasks = raw["tasks"]
    elif isinstance(raw, list):
        tasks = raw
    else:
        raise ValueError("Tasks JSON must be a list of task objects or {'tasks': [...]}.")

    proposals = remap_tasks(tasks, tree, classifier, preserve_hint=args.preserve_hint)
    payload = {
        "tree_name": tree.name,
        "classifier_name": getattr(classifier, "name", args.backend),
        "total_tasks": len(proposals),
        "changed_tasks": sum(1 for p in proposals if p["changed"]),
        "proposals": proposals,
    }
    if args.json:
        _print_json(payload)
        return 0

    print(
        f"Dry-run remap onto '{tree.name}' using {payload['classifier_name']}: "
        f"{payload['changed_tasks']}/{payload['total_tasks']} changed"
    )
    for item in proposals:
        prev = f"{item['previous']['category'] or '-'}/{'/'.join(item['previous']['path'])}"
        prop = (
            f"{item['proposed']['category']}/{'/'.join(item['proposed']['path'])}"
            if item["proposed"]["path"]
            else f"{item['proposed']['category']} (abstain: {item['proposed']['abstain_reason']})"
        )
        marker = "*" if item["changed"] else "="
        print(f"  [{marker}] #{item['task_id']} ({item['status'] or '-'}) {item['title']}: {prev} -> {prop}")
    return 0


def _cmd_dharma_eval(args: argparse.Namespace) -> int:
    """Score task/routine/errand decisions through live capture routing (governance.preview)."""
    from .eval_dharma import evaluate, load_cases

    report = evaluate(load_cases(args.benchmark, split=args.split))
    if args.json:
        _print_json(report)
        return 0
    for row in report["rows"]:
        if not row["ok"] or row.get("schedule_ok") is False:
            print(f"  [miss] {row['id']}: expected {row['expected']}, got {row['kind']} ({row['method']})  {row['title']}")
    keys = ("total", "kind_accuracy", "errand_precision", "errand_recall", "growth_as_errand",
            "waiting_as_errand", "growth_waiting", "schedule_accuracy", "category_accuracy")
    for key in keys:
        print(f"{key:20} {report[key]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atma-classify",
        description="Odin maps Dharma entries onto the Soul Tree using a choice of backends.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_cls = sub.add_parser("classify", help="Classify a single task against a Soul Tree.")
    p_cls.add_argument("--title", required=True, help="Task title.")
    p_cls.add_argument("--description", default="", help="Optional task description.")
    p_cls.add_argument("--hint", default=None, help="Optional root category hint.")
    p_cls.add_argument("--backend", default="local", help="Backend name (local|decision|llm) or module:Class.")
    p_cls.add_argument("--tree", default=None, help="Path to a Soul Tree YAML file.")
    p_cls.add_argument("--nlp-dir", default=None, help="Optional local ONNX NLP model directory.")
    p_cls.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_cls.set_defaults(func=_cmd_classify)

    p_eval = sub.add_parser("eval", help="Run the offline evaluation benchmark.")
    p_eval.add_argument("--backend", default="local", help="Backend name or module:Class.")
    p_eval.add_argument("--tree", default=None, help="Path to a Soul Tree YAML file.")
    p_eval.add_argument("--benchmark", default=None,
                        help="Benchmark JSON path or alias ('real', 'curated'); comma-separate several to combine.")
    p_eval.add_argument("--nlp-dir", default=None, help="Optional local ONNX NLP model directory.")
    p_eval.add_argument("--multi-root", action="store_true", help="Allow two tags, as the router does.")
    p_eval.add_argument("--calibration", default=None, help="Apply a fitted calibration JSON (see calibrate).")
    p_eval.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_eval.set_defaults(func=_cmd_eval)

    p_cal = sub.add_parser("calibrate", help="Fit a confidence calibration on labeled real tasks.")
    p_cal.add_argument("--backend", default="decision", help="Backend name or module:Class.")
    p_cal.add_argument("--scorer", default=None, help="Scorer whose results the map applies to (default: --backend).")
    p_cal.add_argument("--model", default=None, help="Model the fit belongs to, recorded in the file (e.g. laya-atma).")
    p_cal.add_argument("--tree", default=None, help="Path to a Soul Tree YAML file.")
    p_cal.add_argument("--benchmark", default="real", help="Labeled cases to fit on ('real' = benchmark_real.json).")
    p_cal.add_argument("--nlp-dir", default=None, help="Optional local ONNX NLP model directory.")
    p_cal.add_argument("--multi-root", action="store_true", help="Allow two tags, as the router does.")
    p_cal.add_argument("--folds", type=int, default=5, help="Cross-validation folds for the held-out report.")
    p_cal.add_argument("--target-precision", type=float, default=DEFAULT_TARGET_PRECISION,
                       help="Held-out precision the recommended gate must reach.")
    p_cal.add_argument("--out", default=None, help="Write the calibration JSON here.")
    p_cal.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_cal.set_defaults(func=_cmd_calibrate)

    p_seed = sub.add_parser("seed-benchmark", help="Turn `atma task list --json` output into benchmark cases.")
    p_seed.add_argument("--tasks-json", required=True, help="Path to the exported tasks JSON.")
    p_seed.add_argument("--out", default=None, help="Write the benchmark here instead of stdout.")
    p_seed.add_argument("--name", default="atma-tasks", help="Benchmark name.")
    p_seed.set_defaults(func=_cmd_seed_benchmark)

    p_live = sub.add_parser(
        "seed-curated",
        help="Append owner feedback and hand-tagged tasks to the curated benchmark's holdout split.",
    )
    p_live.add_argument("--feedback", default=None, help="`atma task feedback --json` output.")
    p_live.add_argument("--tasks-json", default=None, help="`atma task list --json` output (manual tags are gold).")
    p_live.add_argument("--into", default="curated", help="Benchmark to append to (default: curated).")
    p_live.add_argument("--dedupe-against", nargs="*", default=["real"],
                        help="Other benchmarks whose titles must not be repeated (default: real).")
    p_live.add_argument("--split", default="holdout", help="Split for the new cases (default: holdout).")
    p_live.add_argument("--dry-run", action="store_true", help="Show what would be added without writing.")
    p_live.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_live.set_defaults(func=_cmd_seed_curated)

    p_back = sub.add_parser("backends", help="List available Odin backends.")
    p_back.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_back.set_defaults(func=_cmd_backends)

    p_remap = sub.add_parser("remap", help="Dry-run remap tasks onto an alternate Soul Tree.")
    p_remap.add_argument("--tasks-json", required=True, help="Path to JSON file containing tasks.")
    p_remap.add_argument("--tree", required=True, help="Path to target Soul Tree YAML file.")
    p_remap.add_argument("--backend", default="local", help="Backend name or module:Class.")
    p_remap.add_argument("--preserve-hint", action="store_true", help="Keep previous category as root hint if present in target tree.")
    p_remap.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_remap.set_defaults(func=_cmd_remap)

    p_dh = sub.add_parser("dharma-eval", help="Score task/routine/errand decisions through live capture routing.")
    p_dh.add_argument("--benchmark", default=None, help="Dharma benchmark JSON (default: benchmark_dharma.json).")
    p_dh.add_argument("--split", default="all", help="dev_cal, holdout or all (default).")
    p_dh.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_dh.set_defaults(func=_cmd_dharma_eval)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        if getattr(args, "json", False):
            _print_json({"error": str(exc)})
        else:
            print(f"atma-classify: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

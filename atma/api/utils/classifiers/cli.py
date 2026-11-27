"""CLI entrypoint for swappable hierarchical Atma classification."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .base import SoulTreeView, describe_classifiers, get_classifier
from .eval import REAL_BENCHMARK_PATH, evaluate, load_benchmark, seed_cases_from_tasks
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


def _cmd_eval(args: argparse.Namespace) -> int:
    tree = SoulTreeView.load_default(args.tree)
    kwargs = {}
    if args.nlp_dir:
        kwargs["nlp_dir"] = args.nlp_dir
    classifier = get_classifier(args.backend, **kwargs)
    benchmark = REAL_BENCHMARK_PATH if args.benchmark == "real" else args.benchmark
    cases = load_benchmark(benchmark) if benchmark else None
    report = evaluate(classifier, tree=tree, cases=cases)
    if args.json:
        _print_json(report)
        return 0

    print(f"Classifier:         {report['classifier_name']}")
    print(f"Soul Tree:          {report['tree_name']} ({report['total_tree_nodes']} nodes)")
    print(f"Cases:              {report['total_cases']} ({report['classifiable_cases']} classifiable, {report['abstain_cases']} abstain)")
    print(f"Root Accuracy:      {report['root_accuracy']:.1%}")
    print(f"Exact Path Acc:     {report['exact_path_accuracy']:.1%}")
    print(f"Abstention Acc:     {report['abstention_accuracy']:.1%}")
    print(f"Overall Accuracy:   {report['overall_accuracy']:.1%}")
    print(f"Wrong Answers:      {report['wrong_answer_rate']:.1%} (answered but wrong)")
    print(
        f"Tag Paths P/R/F1:   {report['path_precision']:.1%} / {report['path_recall']:.1%} / "
        f"{report['path_f1']:.1%}"
    )
    ece = report["expected_calibration_error"]
    print(f"Calibration (ECE):  {'-' if ece is None else f'{ece:.3f}'} over {report['answered_cases']} answered")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atma-classify",
        description="Swappable two-stage hierarchical Soul Tree classifier for Atma.",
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
    p_eval.add_argument("--benchmark", default=None, help="Path to benchmark JSON file, or 'real' for benchmark_real.json.")
    p_eval.add_argument("--nlp-dir", default=None, help="Optional local ONNX NLP model directory.")
    p_eval.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_eval.set_defaults(func=_cmd_eval)

    p_seed = sub.add_parser("seed-benchmark", help="Turn `atma task list --json` output into benchmark cases.")
    p_seed.add_argument("--tasks-json", required=True, help="Path to the exported tasks JSON.")
    p_seed.add_argument("--out", default=None, help="Write the benchmark here instead of stdout.")
    p_seed.add_argument("--name", default="atma-tasks", help="Benchmark name.")
    p_seed.set_defaults(func=_cmd_seed_benchmark)

    p_back = sub.add_parser("backends", help="List available classifier backends.")
    p_back.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_back.set_defaults(func=_cmd_backends)

    p_remap = sub.add_parser("remap", help="Dry-run remap tasks onto an alternate Soul Tree.")
    p_remap.add_argument("--tasks-json", required=True, help="Path to JSON file containing tasks.")
    p_remap.add_argument("--tree", required=True, help="Path to target Soul Tree YAML file.")
    p_remap.add_argument("--backend", default="local", help="Backend name or module:Class.")
    p_remap.add_argument("--preserve-hint", action="store_true", help="Keep previous category as root hint if present in target tree.")
    p_remap.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_remap.set_defaults(func=_cmd_remap)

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

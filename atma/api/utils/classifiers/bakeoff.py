"""Head-to-head bake-off benchmark harness for Atma Soul Tree classifiers.

Runs multiple ``SoulTreeClassifier`` contenders identically on the same Soul Tree and
labeled benchmark JSON (respecting optional ``split`` filters like ``dev_cal`` vs
``holdout``), computing:
- Strict Full-Set Exact Match (``predicted_set == expected_set`` across ALL cases)
- Multi-Path Set Precision / Recall / F1
- Two-Tag Recall (and Two-Tag Full-Pair Exact Match)
- Auto-Tag Precision at confidence gate (EXPLICITLY including abstain false positives!)
- Coverage at gate & Wrong-Answer Rate above gate
- Abstention Accuracy & Abstain False Positives
- Expected Calibration Error (ECE, including abstain false positives as wrong!)
- p50 / p95 / mean latency in milliseconds

Emits a clean GitHub-flavored Markdown comparison table and full JSON report.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from .base import SoulTreeClassifier, SoulTreeView, get_classifier
from .eval import (
    NDCG_K,
    GradedTally,
    expected_calibration_error,
    expected_set,
    load_benchmarks,
    predicted_set,
    resolve_benchmark_path,
)


def _register_all_classifiers() -> None:
    """Ensure built-in, OMNI-40, and OMNI-45 classifier backends are registered in the global registry."""
    # Imports trigger module-level register_classifier(...) calls cleanly.
    from . import coarse_to_fine, dual_system, flat_discriminative, hierarchical, runtime  # noqa: F401


@dataclass(frozen=True)
class BakeoffContender:
    """One named classifier participating in a head-to-head bake-off."""

    label: str
    classifier: SoulTreeClassifier
    spec: str = ""


def filter_cases_by_split(
    cases: Sequence[Mapping[str, Any]],
    split: str | None = None,
) -> list[dict[str, Any]]:
    """Filter benchmark cases by optional ``split`` field (for example ``dev_cal`` or ``holdout``)."""
    if not split:
        return [dict(c) for c in cases]
    target = split.strip().lower()
    return [
        dict(c)
        for c in cases
        if str(c.get("split") or "").strip().lower() == target
    ]


def _percentile_ms(latencies_ms: Sequence[float], q: float) -> float:
    if not latencies_ms:
        return 0.0
    return round(float(np.percentile(np.asarray(latencies_ms, dtype=np.float64), q)), 3)


def evaluate_contender(
    contender: BakeoffContender,
    *,
    tree: SoulTreeView,
    cases: Sequence[Mapping[str, Any]],
    gate: float = 0.80,
) -> dict[str, Any]:
    """Run one contender on ``cases`` and compute full bake-off metrics."""
    total_cases = len(cases)
    strict_exact_hits = 0
    tp = fp = fn = 0

    two_tag_cases = 0
    two_tag_tp = 0
    two_tag_expected_total = 0
    two_tag_exact = 0

    abstain_cases = 0
    abstain_correct = 0
    abstain_fp_total = 0
    abstain_fp_at_gate = 0

    classifiable_cases = 0
    auto_tagged_total = 0
    auto_tagged_correct = 0
    auto_tagged_wrong = 0

    calibration_points: list[tuple[float, bool]] = []
    latencies_ms: list[float] = []
    per_case: list[dict[str, Any]] = []
    graded = GradedTally()

    for idx, case in enumerate(cases, 1):
        case_id = str(case.get("id") or f"case-{idx:03d}")
        title = str(case["title"])
        description = str(case.get("description") or "")
        hint = case.get("hint")
        expect_abstain = bool(case.get("expect_abstain", False))
        expected = expected_set(dict(case))

        # Respect accepted_paths for single-tag exact matching when present.
        exp_cat = case.get("expected_category")
        if not exp_cat and expected:
            exp_cat = sorted(expected)[0][0]
        accepted_keys = set(expected)
        for alt in case.get("accepted_paths") or ():
            if alt:
                accepted_keys.add((str(exp_cat or ""), tuple(str(p) for p in alt)))

        t0 = time.perf_counter()
        result = contender.classifier.classify(
            title=title,
            description=description,
            hint=hint,
            tree=tree,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(elapsed_ms)

        did_abstain = result.method == "needs_context" or not result.path
        predicted = predicted_set(result)
        conf = max(0.0, min(1.0, float(result.confidence)))

        # If a single-tag case matched an explicitly accepted alternate path, normalize for set scoring.
        if (
            not expect_abstain
            and len(expected) == 1
            and len(predicted) == 1
            and next(iter(predicted)) in accepted_keys
        ):
            predicted_norm = set(expected)
        else:
            predicted_norm = predicted

        tp += len(predicted_norm & expected)
        fp += len(predicted_norm - expected)
        fn += len(expected - predicted_norm)

        full_set_exact = predicted_norm == expected
        if full_set_exact:
            strict_exact_hits += 1

        if expect_abstain:
            abstain_cases += 1
            if did_abstain:
                abstain_correct += 1
            else:
                abstain_fp_total += 1
        else:
            classifiable_cases += 1
            if len(expected) >= 2:
                two_tag_cases += 1
                two_tag_expected_total += len(expected)
                two_tag_tp += len(predicted_norm & expected)
                if full_set_exact:
                    two_tag_exact += 1

        # Answered cases feed calibration (INCLUDING abstain false positives as ok=False!).
        if not did_abstain:
            calibration_points.append((conf, bool(full_set_exact)))

        # Auto-tag gate evaluation: STRICTLY includes abstain false positives!
        is_auto_tagged = (not did_abstain) and (conf >= gate)
        if is_auto_tagged:
            auto_tagged_total += 1
            if expect_abstain:
                auto_tagged_wrong += 1
                abstain_fp_at_gate += 1
            elif full_set_exact:
                auto_tagged_correct += 1
            else:
                auto_tagged_wrong += 1

        per_case.append(
            {
                "id": case_id,
                "split": case.get("split"),
                "expect_abstain": expect_abstain,
                "expected": [{"category": c, "path": list(p)} for c, p in sorted(expected)],
                "predicted": [{"category": c, "path": list(p)} for c, p in sorted(predicted)],
                "confidence": round(conf, 4),
                "method": result.method,
                "abstain_reason": result.abstain_reason,
                "strict_exact": full_set_exact,
                "auto_tagged": is_auto_tagged,
                "latency_ms": round(elapsed_ms, 3),
                **graded.add(case, result, tree),
            }
        )

    set_precision = tp / (tp + fp) if (tp + fp) else 1.0
    set_recall = tp / (tp + fn) if (tp + fn) else 1.0
    set_f1 = (
        (2.0 * set_precision * set_recall / (set_precision + set_recall))
        if (set_precision + set_recall)
        else 0.0
    )
    two_tag_recall = (
        two_tag_tp / two_tag_expected_total if two_tag_expected_total else None
    )
    two_tag_exact_rate = (two_tag_exact / two_tag_cases) if two_tag_cases else None
    auto_tag_precision = (
        auto_tagged_correct / auto_tagged_total if auto_tagged_total else None
    )
    coverage_at_gate = auto_tagged_total / total_cases if total_cases else 0.0
    wrong_rate_at_gate = auto_tagged_wrong / total_cases if total_cases else 0.0
    abstain_accuracy = abstain_correct / abstain_cases if abstain_cases else None

    return {
        "label": contender.label,
        "classifier_name": getattr(contender.classifier, "name", type(contender.classifier).__name__),
        "spec": contender.spec,
        "total_cases": total_cases,
        "classifiable_cases": classifiable_cases,
        "abstain_cases": abstain_cases,
        "two_tag_cases": two_tag_cases,
        "gate": gate,
        "strict_exact_match": round(strict_exact_hits / total_cases, 4) if total_cases else 1.0,
        "set_precision": round(set_precision, 4),
        "set_recall": round(set_recall, 4),
        "set_f1": round(set_f1, 4),
        "two_tag_recall": round(two_tag_recall, 4) if two_tag_recall is not None else None,
        "two_tag_exact_match": round(two_tag_exact_rate, 4) if two_tag_exact_rate is not None else None,
        "auto_tag_precision": round(auto_tag_precision, 4) if auto_tag_precision is not None else None,
        "auto_tagged_count": auto_tagged_total,
        "auto_tagged_wrong": auto_tagged_wrong,
        "abstain_accuracy": round(abstain_accuracy, 4) if abstain_accuracy is not None else None,
        "abstain_false_positives": abstain_fp_total,
        "abstain_false_positives_at_gate": abstain_fp_at_gate,
        "coverage_at_gate": round(coverage_at_gate, 4),
        "wrong_answer_rate_at_gate": round(wrong_rate_at_gate, 4),
        "ece": expected_calibration_error(calibration_points),
        "answered_cases": len(calibration_points),
        "p50_ms": _percentile_ms(latencies_ms, 50),
        "p95_ms": _percentile_ms(latencies_ms, 95),
        "mean_ms": round(sum(latencies_ms) / len(latencies_ms), 3) if latencies_ms else 0.0,
        **graded.summary(),
        "cases": per_case,
    }


def run_bakeoff(
    contenders: Sequence[BakeoffContender],
    *,
    tree: SoulTreeView | None = None,
    cases: Sequence[Mapping[str, Any]] | None = None,
    benchmark_path: str | Path | None = None,
    split: str | None = None,
    gate: float = 0.80,
) -> dict[str, Any]:
    """Run all contenders head-to-head on the exact same benchmark cases and Soul Tree."""
    resolved_tree = tree or SoulTreeView.load_default()
    if cases is not None:
        raw_cases = list(cases)
        source_name = "in-memory"
    else:
        names = [p.strip() for p in str(benchmark_path or "default").split(",") if p.strip()]
        raw_cases = load_benchmarks(names)
        source_name = ",".join(str(resolve_benchmark_path(n)) for n in names)

    filtered = filter_cases_by_split(raw_cases, split=split)
    results = [
        evaluate_contender(contender, tree=resolved_tree, cases=filtered, gate=gate)
        for contender in contenders
    ]

    return {
        "tree_name": resolved_tree.name,
        "total_tree_nodes": resolved_tree.total_nodes,
        "benchmark_source": source_name,
        "split": split,
        "gate": float(gate),
        "total_cases": len(filtered),
        "results": results,
    }


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value * 100:.1f}%"


def _fmt_float(value: float | None, digits: int = 3) -> str:
    if value is None:
        return "-"
    return f"{value:.{digits}f}"


def render_markdown_table(report: Mapping[str, Any]) -> str:
    """Render a head-to-head bake-off report as a GitHub-flavored Markdown comparison table."""
    split_str = report.get("split") or "all"
    gate = float(report.get("gate", 0.80))
    header_lines = [
        f"### Atma Classifier Bake-Off (`{report.get('tree_name', '')}`, split=`{split_str}`, n={report.get('total_cases', 0)}, gate={gate:.2f})",
        "",
        f"| Contender | Graded | Strict Exact | Set P / R / F1 | R@1 / R@3 | MRR | nDCG@{NDCG_K} | 2-Tag Recall "
        "| Abstain Acc | Auto-Tag Prec | Coverage | Wrong@Gate | ECE | p50 / p95 ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    rows: list[str] = []
    for item in report.get("results") or ():
        prf = f"{_fmt_pct(item.get('set_precision'))} / {_fmt_pct(item.get('set_recall'))} / {_fmt_pct(item.get('set_f1'))}"
        lat = f"{_fmt_float(item.get('p50_ms'), 1)} / {_fmt_float(item.get('p95_ms'), 1)}"
        recall = f"{_fmt_pct(item.get('recall_at_1'))} / {_fmt_pct(item.get('recall_at_3'))}"
        rows.append(
            f"| {item['label']} "
            f"| {_fmt_float(item.get('graded_score'), 3)} "
            f"| {_fmt_pct(item.get('strict_exact_match'))} "
            f"| {prf} "
            f"| {recall} "
            f"| {_fmt_float(item.get('mrr'), 3)} "
            f"| {_fmt_float(item.get(f'ndcg_at_{NDCG_K}'), 3)} "
            f"| {_fmt_pct(item.get('two_tag_recall'))} "
            f"| {_fmt_pct(item.get('abstain_accuracy'))} "
            f"| {_fmt_pct(item.get('auto_tag_precision'))} "
            f"| {_fmt_pct(item.get('coverage_at_gate'))} "
            f"| {_fmt_pct(item.get('wrong_answer_rate_at_gate'))} "
            f"| {_fmt_float(item.get('ece'), 3)} "
            f"| {lat} |"
        )
    return "\n".join(header_lines + rows) + "\n"


def resolve_contender(spec: str, **kwargs: Any) -> BakeoffContender:
    """Resolve ``[label=]backend_spec`` into a ``BakeoffContender``.

    Also supports ``dual_system(<inner_backend>)`` / ``dual-system(<inner_backend>)``
    so any System-1 backend (e.g. ``onnx_flat`` or ``coarse_to_fine``) can be wrapped
    directly from the ``atma-bakeoff`` CLI.
    """
    _register_all_classifiers()
    raw = spec.strip()
    if "=" in raw:
        label, backend_spec = raw.split("=", 1)
        label = label.strip()
        backend_spec = backend_spec.strip()
    else:
        label = raw
        backend_spec = raw

    lowered = backend_spec.lower()
    for prefix in ("dual_system(", "dual-system("):
        if lowered.startswith(prefix) and backend_spec.endswith(")"):
            inner_spec = backend_spec[len(prefix) : -1].strip()
            inner = resolve_contender(inner_spec, **kwargs)
            from .dual_system import DualSystemClassifier

            return BakeoffContender(
                label=label,
                classifier=DualSystemClassifier(
                    system1=inner.classifier,
                    nlp_dir=kwargs.get("nlp_dir"),
                    device=str(kwargs.get("device") or "auto"),
                    name=label,
                ),
                spec=backend_spec,
            )

    # Pass the richest subset of kwargs accepted by the resolved backend (never silently
    # dropping --nlp-dir just because a backend does not accept --device, or vice versa).
    filtered_kwargs = {k: v for k, v in kwargs.items() if v is not None}
    attempts: list[dict[str, Any]] = [filtered_kwargs]
    if "device" in filtered_kwargs:
        attempts.append({k: v for k, v in filtered_kwargs.items() if k != "device"})
    if "nlp_dir" in filtered_kwargs:
        attempts.append({k: v for k, v in filtered_kwargs.items() if k != "nlp_dir"})
    attempts.append({})

    classifier: SoulTreeClassifier | None = None
    last_err: TypeError | None = None
    seen_keys: set[tuple[str, ...]] = set()
    for candidate_kwargs in attempts:
        sig = tuple(sorted(candidate_kwargs.keys()))
        if sig in seen_keys:
            continue
        seen_keys.add(sig)
        try:
            classifier = get_classifier(backend_spec, **candidate_kwargs)
            break
        except TypeError as exc:
            last_err = exc
    if classifier is None:
        assert last_err is not None
        raise last_err
    return BakeoffContender(label=label, classifier=classifier, spec=backend_spec)


# ---------------------------------------------------------------------------
# CLI entrypoint (invoked by scripts/atma-bakeoff)
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atma-bakeoff",
        description="Head-to-head benchmark harness for Atma Soul Tree classifiers.",
    )
    parser.add_argument(
        "--contenders",
        nargs="+",
        default=["local", "onnx-flat", "dual-system"],
        help="List of contenders as 'backend' or 'label=backend' (or module:Class).",
    )
    parser.add_argument(
        "--benchmark",
        default="default",
        help="Benchmark path or alias: 'default' (benchmark.json), 'real' (benchmark_real.json), "
        "'curated' (benchmark_curated.json); comma-separate several to run them together.",
    )
    parser.add_argument(
        "--split",
        default=None,
        help="Optional split filter (e.g. dev_cal or holdout).",
    )
    parser.add_argument("--tree", default=None, help="Path to Soul Tree YAML file.")
    parser.add_argument("--gate", type=float, default=0.80, help="Auto-tag confidence gate.")
    parser.add_argument("--nlp-dir", default=None, help="Optional local ONNX model directory.")
    parser.add_argument("--device", default="auto", help="Compute device target (auto|cpu|cuda|rocm|mps).")
    parser.add_argument("--out-json", default=None, help="Optional file path to write JSON report.")
    parser.add_argument("--out-md", default=None, help="Optional file path to write Markdown table.")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    tree = SoulTreeView.load_default(args.tree)
    expanded_specs: list[str] = []
    for item in args.contenders:
        for part in item.split(","):
            part = part.strip()
            if part:
                expanded_specs.append(part)

    try:
        contenders = [
            resolve_contender(spec, nlp_dir=args.nlp_dir, device=args.device)
            for spec in expanded_specs
        ]
        report = run_bakeoff(
            contenders,
            tree=tree,
            benchmark_path=args.benchmark,
            split=args.split,
            gate=args.gate,
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, indent=2))
        else:
            print(f"atma-bakeoff: {exc}", file=sys.stderr)
        return 1

    md_table = render_markdown_table(report)
    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    if args.out_md:
        Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_md).write_text(md_table, encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(md_table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Reproducible prototype-head refresh and multi-backend holdout evaluation (OMNI-129).

Fits ``PrototypeHeadTrainer`` strictly on the ``dev_cal`` split of a benchmark file,
writes the binary artifact (``manifest.json`` + ``prototypes.npz``) OUTSIDE git-tracked
directories, and evaluates holdout metrics across configured backends with SHA-256
fingerprints for the Soul Tree, benchmark input, and trained artifact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .base import ClassificationResult, DrillStep, SoulTreeView, get_classifier
from .eval import REAL_BENCHMARK_PATH, evaluate, load_benchmark
from .flat_discriminative import ONNXTextEncoder
from .flat_fusion import FlatFusionClassifier
from .hierarchical import HierarchicalClassifier
from .memory import HashingTextEncoder, format_input_text
from .runtime import compute_tree_hash
from .training import (
    PrototypeHeadModel,
    PrototypeHeadTrainer,
    TrainingConfig,
    TrainingExample,
    _extract_node_ids_from_record,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_ARTIFACT_DIR = REPO_ROOT / ".omni-local" / "models" / "prototype-head"


def _norm_text(title: str, description: str) -> tuple[str, str]:
    return (
        " ".join(str(title or "").casefold().split()),
        " ".join(str(description or "").casefold().split()),
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _portable_label(path: Path) -> str:
    """Return a neutral repo-relative label when under repo root, else basename only."""
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.name


def split_dev_cal_holdout(
    cases: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split cases strictly into ``dev_cal`` (fit) and ``holdout`` (eval), asserting zero text leakage."""
    dev_cal = [c for c in cases if str(c.get("split") or "") == "dev_cal"]
    holdout = [c for c in cases if str(c.get("split") or "") == "holdout"]
    if not dev_cal:
        raise ValueError("Benchmark has no 'dev_cal' cases to fit prototype head.")
    if not holdout:
        raise ValueError("Benchmark has no 'holdout' cases to evaluate.")
    dev_keys = {_norm_text(c.get("title", ""), c.get("description", "")) for c in dev_cal}
    hold_keys = {_norm_text(c.get("title", ""), c.get("description", "")) for c in holdout}
    overlap = dev_keys & hold_keys
    if overlap:
        raise ValueError(
            f"Benchmark leakage detected: {len(overlap)} identical (title, description) item(s) "
            "appear in both 'dev_cal' and 'holdout'."
        )
    return dev_cal, holdout


def _examples_from_cases(cases: Sequence[dict[str, Any]], tree: SoulTreeView) -> list[TrainingExample]:
    examples: list[TrainingExample] = []
    for rec in cases:
        title = str(rec.get("title") or "").strip()
        if not title:
            continue
        desc = str(rec.get("description") or "").strip()
        abstain = bool(rec.get("expect_abstain", False))
        node_ids = () if abstain else _extract_node_ids_from_record(rec, tree)
        if not abstain and not node_ids:
            continue
        examples.append(
            TrainingExample(
                title=title,
                description=desc,
                node_ids=node_ids,
                expect_abstain=abstain,
                split="dev_cal",
                source="benchmark:dev_cal",
            )
        )
    return examples


class PrototypeHeadClassifier:
    """Thin ``SoulTreeClassifier`` adapter over a fitted ``PrototypeHeadModel``."""

    name = "prototype_head"

    def __init__(self, model: PrototypeHeadModel, *, answer_threshold: float | None = None) -> None:
        self.model = model
        self.answer_threshold = (
            float(answer_threshold)
            if answer_threshold is not None
            else float(model.recommended_threshold)
        )

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        active_tree = tree or SoulTreeView.load_default()
        text = format_input_text(title, description)
        scores = self.model.predict_scores(text, tree=active_tree)
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        if hint:
            hinted = [item for item in ranked if active_tree.get_node(item[0]) and active_tree.get_node(item[0]).category == hint]
            if hinted:
                ranked = hinted
        if not ranked:
            return ClassificationResult(
                category="unclassified",
                path=[],
                node_id=None,
                confidence=0.0,
                method="needs_context",
                abstain_reason="empty_tree",
                tree_name=active_tree.name,
            )
        best_id, best_score = ranked[0]
        # Prefer the deepest node within a tiny margin of the best score (C-HMCNN coherence lifts parents)
        best_node = active_tree.get_node(best_id)
        if best_node is not None:
            for cand_id, cand_score in ranked[1:12]:
                cand_node = active_tree.get_node(cand_id)
                if cand_node is None:
                    continue
                if cand_score >= best_score - 1e-4 and cand_id.startswith(best_node.id + "/"):
                    best_id, best_score, best_node = cand_id, cand_score, cand_node
        trace = [
            DrillStep(
                level=0,
                scope="prototype_head",
                candidates_count=len(ranked),
                chosen=best_id if best_score >= self.answer_threshold else None,
                score=round(float(best_score), 4),
                scores={k: round(float(v), 4) for k, v in ranked[:5]},
                reason="prototype_head" if best_score >= self.answer_threshold else "low_confidence",
            )
        ]
        if best_node is None or best_score < self.answer_threshold:
            return ClassificationResult(
                category="unclassified",
                path=[],
                node_id=None,
                confidence=round(float(best_score), 4),
                method="needs_context",
                trace=trace,
                abstain_reason="low_confidence",
                candidates_evaluated=len(ranked),
                tree_name=active_tree.name,
            )
        return ClassificationResult(
            category=best_node.category,
            path=list(best_node.path),
            node_id=best_node.id,
            confidence=round(float(best_score), 4),
            method="prototype_head",
            trace=trace,
            candidates_evaluated=len(ranked),
            tree_name=active_tree.name,
        )


def _summarize_eval(report: Mapping[str, Any]) -> dict[str, Any]:
    total = int(report.get("total_cases") or 0)
    answered = int(report.get("answered_cases") or 0)
    ece = report.get("expected_calibration_error")
    if ece is None:
        ece = report.get("ece")
    return {
        "total_cases": total,
        "answered_cases": answered,
        "answered_ratio": round(answered / total, 4) if total else 0.0,
        "exact_path_accuracy": round(float(report.get("exact_path_accuracy") or 0.0), 4),
        "strict_exact_match": round(float(report.get("strict_exact_match") or 0.0), 4),
        "wrong_answer_rate": round(float(report.get("wrong_answer_rate") or 0.0), 4),
        "path_precision": round(float(report.get("path_precision") or 0.0), 4),
        "path_recall": round(float(report.get("path_recall") or 0.0), 4),
        "path_f1": round(float(report.get("path_f1") or report.get("mean_path_f1") or 0.0), 4),
        "expected_calibration_error": round(float(ece or 0.0), 4) if ece is not None else None,
    }


def refresh_and_benchmark(
    *,
    tree_path: str | Path | None = None,
    benchmark_path: str | Path = REAL_BENCHMARK_PATH,
    output_dir: str | Path | None = None,
    nlp_dir: str | Path | None = None,
    backends: Sequence[str] = ("prototype_head", "flat_fusion", "onnx_flat", "local", "hashing_flat_fusion"),
    config: TrainingConfig | None = None,
) -> dict[str, Any]:
    """Fit prototype head on ``dev_cal``, save artifacts outside git, and compare backends on ``holdout``."""
    tree = SoulTreeView.load_default(tree_path)
    bench_file = Path(benchmark_path)
    cases = load_benchmark(bench_file)
    dev_cal, holdout = split_dev_cal_holdout(cases)
    train_examples = _examples_from_cases(dev_cal, tree)

    default_store = os.environ.get("ATMA_ODIN_ARTIFACT_STORE", "").strip()
    out_dir = Path(output_dir) if output_dir else (Path(default_store) / "prototype-head" if default_store else DEFAULT_ARTIFACT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    ndir = Path(nlp_dir) if nlp_dir else None
    has_onnx = ndir is not None and (ndir / "encoder.onnx").is_file()
    shared_encoder = ONNXTextEncoder(ndir) if has_onnx else HashingTextEncoder(dim=384)
    encoder_label = "onnx:all-MiniLM-L6-v2" if has_onnx else "hashing-384"

    trainer = PrototypeHeadTrainer(encoder=shared_encoder, nlp_dir=ndir if has_onnx else None, encoder_name=encoder_label)
    cfg = config or TrainingConfig(device="auto", calibrate_head=True)
    result = trainer.train(tree, train_examples, out_dir, config=cfg)

    manifest_file = out_dir / "manifest.json"
    weights_file = out_dir / "prototypes.npz"
    model = PrototypeHeadModel.load(out_dir, encoder=shared_encoder)

    backend_results: dict[str, dict[str, Any]] = {}
    for name in backends:
        if name == "prototype_head":
            clf: Any = PrototypeHeadClassifier(model)
        elif name == "flat_fusion":
            clf = FlatFusionClassifier(nlp_dir=str(ndir) if has_onnx else None)
        elif name == "hashing_flat_fusion":
            clf = FlatFusionClassifier(nlp_dir=None)
        elif name == "onnx_flat":
            if not has_onnx:
                backend_results[name] = {"skipped": True, "reason": "no_onnx_nlp_dir"}
                continue
            clf = get_classifier("onnx_flat", nlp_dir=str(ndir))
        elif name == "local":
            clf = HierarchicalClassifier("local", nlp_dir=str(ndir) if has_onnx else None)
        else:
            backend_results[name] = {"skipped": True, "reason": f"unknown_backend:{name}"}
            continue
        ev = evaluate(clf, tree=tree, cases=holdout)
        backend_results[name] = _summarize_eval(ev)

    return {
        "tree_name": tree.name,
        "tree_version": tree.version,
        "tree_node_count": tree.total_nodes,
        "tree_hash": compute_tree_hash(tree),
        "benchmark": _portable_label(bench_file),
        "benchmark_sha256": _sha256_file(bench_file),
        "split": {
            "fit_split": "dev_cal",
            "fit_cases": len(dev_cal),
            "fit_examples": len(train_examples),
            "eval_split": "holdout",
            "eval_cases": len(holdout),
            "text_overlap": 0,
        },
        "encoder": encoder_label,
        "artifact": {
            "model_id": result.manifest.model_id,
            "manifest_sha256": _sha256_file(manifest_file) if manifest_file.is_file() else "",
            "weights_sha256": _sha256_file(weights_file) if weights_file.is_file() else "",
            "recommended_threshold": round(float(model.recommended_threshold), 4),
            "device": result.device.kind,
        },
        "holdout_backends": backend_results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="atma-prototype-refresh",
        description="Fit PrototypeHeadTrainer on dev_cal only and evaluate holdout across Odin backends.",
    )
    parser.add_argument("--tree", default=None, help="Soul Tree index YAML or pack dir.")
    parser.add_argument("--benchmark", default=str(REAL_BENCHMARK_PATH), help="Benchmark JSON path.")
    parser.add_argument("--output-dir", default=None, help="Artifact output dir (outside git).")
    parser.add_argument("--nlp-dir", default=None, help="Directory holding encoder.onnx and tokenizer.json.")
    parser.add_argument("--report-out", default=None, help="Optional JSON report path.")
    parser.add_argument("--epochs", type=int, default=120)
    args = parser.parse_args(argv)

    report = refresh_and_benchmark(
        tree_path=args.tree,
        benchmark_path=args.benchmark,
        output_dir=args.output_dir,
        nlp_dir=args.nlp_dir,
        config=TrainingConfig(device="auto", epochs=args.epochs, calibrate_head=True),
    )
    rendered = json.dumps(report, indent=2) + "\n"
    if args.report_out:
        dest = Path(args.report_out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

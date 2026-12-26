"""Tests for reproducible prototype-head refresh and holdout isolation (OMNI-129)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from utils.classifiers.base import SoulTreeView
from utils.classifiers.prototype_refresh import (
    refresh_and_benchmark,
    split_dev_cal_holdout,
)


def test_split_dev_cal_holdout_rejects_leakage() -> None:
    cases = [
        {"title": "Run 5k", "description": "", "split": "dev_cal"},
        {"title": "run  5k", "description": "", "split": "holdout"},
    ]
    with pytest.raises(ValueError, match="leakage"):
        split_dev_cal_holdout(cases)


def test_refresh_and_benchmark_writes_portable_report(tmp_path: Path) -> None:
    tree = SoulTreeView.load_default()
    bench = tmp_path / "bench.json"
    cases = [
        {
            "id": "d1",
            "title": "Practice hiragana reading drill",
            "description": "",
            "expected_category": "mental",
            "expected_path": ["Languages", "Japanese", "Hiragana"],
            "expect_abstain": False,
            "split": "dev_cal",
        },
        {
            "id": "d2",
            "title": "Do barbell squats at gym",
            "description": "",
            "expected_category": "physical",
            "expected_path": ["Strength Training", "Squats"],
            "expect_abstain": False,
            "split": "dev_cal",
        },
        {
            "id": "h1",
            "title": "Review Japanese hiragana characters",
            "description": "",
            "expected_category": "mental",
            "expected_path": ["Languages", "Japanese", "Hiragana"],
            "expect_abstain": False,
            "split": "holdout",
        },
        {
            "id": "h2",
            "title": "Heavy back squats session",
            "description": "",
            "expected_category": "physical",
            "expected_path": ["Strength Training", "Squats"],
            "expect_abstain": False,
            "split": "holdout",
        },
    ]
    bench.write_text(json.dumps({"cases": cases}), encoding="utf-8")

    out_dir = tmp_path / "artifacts"
    report = refresh_and_benchmark(
        benchmark_path=bench,
        output_dir=out_dir,
        nlp_dir=None,
        backends=("prototype_head", "hashing_flat_fusion", "onnx_flat"),
    )
    assert report["tree_node_count"] == tree.total_nodes
    assert report["split"]["fit_split"] == "dev_cal"
    assert report["split"]["eval_split"] == "holdout"
    assert report["split"]["text_overlap"] == 0
    assert (out_dir / "manifest.json").is_file()
    assert (out_dir / "prototypes.npz").is_file()
    assert len(report["artifact"]["manifest_sha256"]) == 64
    assert len(report["artifact"]["weights_sha256"]) == 64
    assert report["holdout_backends"]["onnx_flat"]["skipped"] is True
    assert "exact_path_accuracy" in report["holdout_backends"]["prototype_head"]
    assert "exact_path_accuracy" in report["holdout_backends"]["hashing_flat_fusion"]
    # Report must never leak local user home paths.
    rendered = json.dumps(report)
    assert "/Users/" not in rendered and "/home/" not in rendered

"""Deterministic tests for the Dharma cohort replay release gate."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dharma_cohort  # noqa: E402


CASES = [
    {
        "id": "feedback-1",
        "title": "Bake sourdough",
        "expected_category": "physical",
        "expected_path": ["Culinary Arts", "Baking and Pastry"],
    },
    {
        "id": "manual-2",
        "title": "Practice scales",
        "expected_category": "mental",
        "expected_path": ["Music"],
    },
]


def test_owner_confirmed_cases_prefer_latest_feedback():
    cases = dharma_cohort.owner_confirmed_cases(
        feedback=[
            {"id": 1, "task_id": 7, "kind": "manual", "title": "Bake sourdough",
             "corrected_paths": [{"category": "physical", "path": ["Culinary Arts"]}],
             "created_at": "2026-01-01"},
            {"id": 2, "task_id": 7, "kind": "manual", "title": "Bake sourdough",
             "corrected_paths": [{"category": "physical", "path": ["Culinary Arts", "Baking and Pastry"]}],
             "created_at": "2026-01-02"},
            {"id": 3, "task_id": 8, "kind": "resuggest", "title": "Ignore history",
             "corrected_paths": [{"category": "mental", "path": ["Music"]}],
             "created_at": "2026-01-03"},
        ],
        tasks=[
            {"id": 7, "title": "Bake sourdough", "manual": True,
             "expected_category": "physical", "expected_path": ["Culinary Arts"]},
            {"id": 9, "title": "Practice scales", "classification": {"method": "manual"},
             "expected_category": "mental", "expected_path": ["Music"]},
        ],
    )
    by_id = {case["task_id"]: case for case in cases}
    assert by_id[7]["expected_path"] == ["Culinary Arts", "Baking and Pastry"]
    assert 8 not in by_id
    assert by_id[9]["source"] == "manual"


def test_zero_regressions_pass_when_candidate_keeps_owner_labels():
    def predict(case):
        return {"category": case["expected_category"], "path": case["expected_path"]}

    report = dharma_cohort.replay(CASES, predict, incumbent=predict)
    assert report["passed"] is True
    assert dharma_cohort.gate(report)["regressions"] == 0


def test_regression_fails_the_release_gate():
    def incumbent(case):
        return {"category": case["expected_category"], "path": case["expected_path"]}

    def candidate(case):
        if case["id"] == "feedback-1":
            return {"category": "mental", "path": ["Music"]}
        return incumbent(case)

    report = dharma_cohort.replay(CASES, candidate, incumbent=incumbent)
    assert report["passed"] is False
    assert report["regressions"] == 1
    with pytest.raises(ValueError, match="Dharma cohort replay failed"):
        dharma_cohort.gate(report)

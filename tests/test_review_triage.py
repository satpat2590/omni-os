"""Deterministic tests for cheap decision-model review triage."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import review_triage  # noqa: E402


def test_docs_only_needs_no_review():
    result = review_triage.triage(["docs/GARDENER.md"], lines_changed=12)
    assert result["outcome"] == "no_review_needed"
    assert result["forced"] is False


def test_structural_and_classifier_changes_force_review():
    structural = review_triage.triage(["atma/soul_tree/omni_soul_tree.yaml"], lines_changed=4)
    classifier = review_triage.triage(["atma/api/utils/classifiers/flat_fusion.py"], lines_changed=4)
    assert structural["outcome"] == "review_required"
    assert classifier["outcome"] == "review_required"
    assert structural["forced"] is True
    assert classifier["forced"] is True


def test_decision_model_cannot_downgrade_forced_review():
    result = review_triage.triage(
        ["atma/soul_tree/snapshots/pack-9.9.9.json"],
        lines_changed=2,
        decide=lambda _state: "no_review_needed",
    )
    assert result["outcome"] == "review_required"
    assert "cannot downgrade" in " ".join(result["reasons"])


def test_decision_model_can_escalate_recommended_review():
    result = review_triage.triage(
        ["scripts/soul_tree_pi_loop.py"],
        lines_changed=20,
        decide=lambda _state: "review_required",
    )
    assert result["outcome"] == "review_required"
    assert result["model"] == "review_required"


def test_mixed_paths_recommend_review():
    result = review_triage.triage(["scripts/soul_tree_pi_loop.py", "docs/GARDENER.md"], lines_changed=20)
    assert result["outcome"] == "review_recommended"

"""Confidence calibration fitted on real tasks, and the router applying it (OMNI-37)."""

import json
import math
import random

import pytest

from utils import router
from utils.classifiers import ClassificationResult, SoulTreeView
from utils.classifiers import cli
from utils.classifiers.calibration import (
    CalibratedClassifier,
    Calibration,
    cross_validate,
    fit_platt,
    points_from_report,
    recommend_min_confidence,
)


def _overconfident(n=400, seed=3):
    """Raw scores near 0.97 that are right far less often than they claim, like laya-atma's."""
    rng = random.Random(seed)
    pts = []
    for _ in range(n):
        z = rng.gauss(0.0, 1.5)
        truth = 1.0 / (1.0 + math.exp(-z))
        raw = 1.0 / (1.0 + math.exp(-(2.0 * z + 3.0)))  # the model's own, too sharp and shifted up
        pts.append((raw, rng.random() < truth))
    return pts


def _result(conf, method="hierarchical:decision", secondary_conf=None):
    extra = ()
    if secondary_conf is not None:
        extra = (ClassificationResult(category="financial", path=["Income and Career"], node_id="f/ic",
                                      confidence=secondary_conf, method=method),)
    return ClassificationResult(category="mental", path=["Writing"], node_id="m/w", confidence=conf,
                                method=method, secondary=extra)


class _Fixed:
    name = "hierarchical:decision"

    def __init__(self, result):
        self.result = result

    def classify(self, *, title, description="", hint=None, tree=None):
        return self.result


def test_fit_recovers_a_known_distortion():
    a, b = fit_platt(_overconfident())
    # truth logit = (raw logit - 3) / 2, so a ~ 0.5 and b ~ -1.5
    assert a == pytest.approx(0.5, abs=0.12)
    assert b == pytest.approx(-1.5, abs=0.35)


def test_fit_with_no_points_is_the_identity():
    assert fit_platt([]) == (1.0, 0.0)
    cal = Calibration(a=1.0, b=0.0, scorer="decision")
    assert cal.apply(0.8) == pytest.approx(0.8, abs=1e-6)


def test_the_map_is_monotone_so_the_winning_tag_never_changes():
    cal = Calibration(a=1.3, b=-2.4, scorer="decision")
    raw = [0.5, 0.7, 0.9, 0.95, 0.97, 0.99]
    out = [cal.apply(p) for p in raw]
    assert out == sorted(out)
    assert cal.apply(0.97) < 0.97


def test_calibrated_classifier_remaps_primary_and_secondary():
    cal = Calibration(a=1.3, b=-2.4, scorer="decision")
    res = CalibratedClassifier(_Fixed(_result(0.97, secondary_conf=0.9)), cal).classify(title="x")
    assert res.confidence == pytest.approx(cal.apply(0.97))
    assert res.secondary[0].confidence == pytest.approx(cal.apply(0.9))
    assert res.path == ["Writing"]


@pytest.mark.parametrize("method", ["hierarchical:local", "catalog", "needs_context"])
def test_fallback_and_catalog_results_keep_their_own_confidence(method):
    cal = Calibration(a=1.3, b=-2.4, scorer="decision")
    res = CalibratedClassifier(_Fixed(_result(0.97, method=method)), cal).classify(title="x")
    assert res.confidence == 0.97


def test_cross_validation_improves_held_out_calibration_and_recommends_a_gate():
    pts = _overconfident()
    cv = cross_validate(pts, repeats=3)
    assert cv["heldout_ece"] < cv["raw_ece"]
    gate, _ = recommend_min_confidence(pts, target_precision=0.85, repeats=3)
    assert gate is not None
    # At the recommended gate, the raw scores alone would have tagged far more, far less precisely.
    raw = [ok for p, ok in pts if p >= gate]
    assert sum(raw) / len(raw) < 0.85


def test_a_gate_resting_on_a_handful_of_cases_is_not_recommended():
    # Right only at the very top, where two cases sit: no gate tags enough to be trusted.
    pts = [(0.99, True), (0.99, True)] + [(0.6 + 0.003 * i, i % 2 == 0) for i in range(60)]
    gate, _ = recommend_min_confidence(pts, target_precision=0.95, repeats=2)
    assert gate is None


def test_cross_validation_needs_enough_cases():
    with pytest.raises(ValueError):
        cross_validate([(0.9, True)] * 5)


def test_points_from_report_keeps_answered_cases_of_the_fitted_scorer():
    report = {"cases": [
        {"predicted_path": ["A"], "confidence": 0.9, "exact_ok": True, "method": "hierarchical:decision"},
        {"predicted_path": ["A"], "confidence": 0.8, "exact_ok": False, "method": "hierarchical:local"},
        {"predicted_path": [], "confidence": 0.0, "exact_ok": False, "method": "needs_context"},
        {"predicted_path": ["A"], "confidence": 1.0, "exact_ok": True, "method": "catalog"},
    ]}
    assert points_from_report(report, "decision") == [(0.9, True)]
    assert len(points_from_report(report)) == 3


def test_points_from_report_includes_answered_expect_abstain_as_false_positives():
    report = {"cases": [
        # Correctly abstained -> not answered, excluded from answered points
        {"predicted_path": [], "confidence": 0.0, "expect_abstain": True, "exact_ok": None, "method": "needs_context"},
        # Wrongly answered on expect_abstain -> MUST be included as false positive (y=False)!
        {"predicted_path": ["Writing"], "confidence": 0.94, "expect_abstain": True, "exact_ok": None, "method": "hierarchical:decision"},
        {"predicted_path": ["Bills"], "confidence": 0.91, "expect_abstain": False, "exact_ok": True, "method": "hierarchical:decision"},
    ]}
    pts = points_from_report(report, "decision")
    assert pts == [(0.94, False), (0.91, True)]

    # Verify abstain false positives at high confidence lower held-out precision and block the gate.
    clean_pts = [(0.90 + 0.002 * (i % 5), True) for i in range(30)]
    polluted_pts = clean_pts + [(0.90 + 0.002 * (i % 5), False) for i in range(15)]
    gate_clean, _ = recommend_min_confidence(clean_pts, target_precision=0.90, repeats=3)
    gate_polluted, _ = recommend_min_confidence(polluted_pts, target_precision=0.90, repeats=3)
    assert gate_clean is not None
    assert gate_polluted is None


def test_calibration_round_trips(tmp_path):
    cal = Calibration(a=1.29, b=-2.45, scorer="decision", model="laya-atma", cases=98, min_confidence=0.9)
    cal.save(tmp_path / "c.json")
    assert Calibration.load(tmp_path / "c.json") == cal
    with pytest.raises(ValueError):
        Calibration.from_dict({"method": "isotonic", "a": 1, "b": 0, "scorer": "decision"})


@pytest.fixture
def clean_router(monkeypatch):
    for name in ("ATMA_CLASSIFIER", "ATMA_CLASSIFIER_BACKEND", "ATMA_AUTOTAG_MIN_CONFIDENCE",
                 "ATMA_CLASSIFIER_CALIBRATION"):
        monkeypatch.delenv(name, raising=False)
    router.reset()
    yield
    router.reset()


def test_router_applies_the_calibration_and_its_gate(tmp_path, monkeypatch, clean_router):
    path = tmp_path / "c.json"
    Calibration(a=1.3, b=-2.4, scorer="decision", min_confidence=0.9).save(path)
    monkeypatch.setenv("ATMA_CLASSIFIER_BACKEND", "decision")
    monkeypatch.setenv("ATMA_CLASSIFIER_CALIBRATION", str(path))
    assert router.min_confidence() == 0.9
    monkeypatch.setenv("ATMA_AUTOTAG_MIN_CONFIDENCE", "0.7")
    assert router.min_confidence() == 0.7  # an explicit gate wins

    import utils.classifiers as classifiers
    monkeypatch.setattr(classifiers, "HierarchicalClassifier", lambda *a, **k: _Fixed(_result(0.97)))
    classifier, _ = router._load()
    assert isinstance(classifier, CalibratedClassifier)
    route = router.route("write the newsletter")
    assert route.confidence == pytest.approx(Calibration(a=1.3, b=-2.4, scorer="decision").apply(0.97), abs=1e-4)


def test_router_ignores_a_calibration_fitted_for_another_backend(tmp_path, monkeypatch, clean_router, capsys):
    path = tmp_path / "c.json"
    Calibration(a=1.3, b=-2.4, scorer="decision", min_confidence=0.9).save(path)
    monkeypatch.setenv("ATMA_CLASSIFIER_CALIBRATION", str(path))  # backend stays local
    assert router.calibration() is None
    assert router.min_confidence() == router.DEFAULT_MIN_CONFIDENCE
    assert "ignored" in capsys.readouterr().out


def test_cli_calibrate_and_eval_with_calibration(tmp_path, capsys):
    out = tmp_path / "cal.json"
    assert cli.main(["calibrate", "--backend", "local", "--benchmark", "real", "--folds", "3",
                     "--model", "offline", "--out", str(out), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    saved = json.loads(out.read_text())
    assert saved["scorer"] == "local" and saved["model"] == "offline" and saved["cases"] > 20
    assert payload["cross_validation"]["folds"] == 3
    assert cli.main(["eval", "--backend", "local", "--benchmark", "real", "--multi-root",
                     "--calibration", str(out), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total_cases"] == payload["cross_validation"]["total_cases"]

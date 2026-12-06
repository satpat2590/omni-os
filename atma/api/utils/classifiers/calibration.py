"""Confidence calibration for Soul Tree classifiers, fitted on real tasks.

A decision model distilled from teacher-written tasks learns its confidence on that synthetic
text and is overconfident on how the owner actually phrases tasks. The auto-tag gate
(``ATMA_AUTOTAG_MIN_CONFIDENCE``) only means something if a confidence of 0.9 is right about
nine times in ten, so the final confidence is remapped with a two-parameter Platt fit on real
labeled cases (the real benchmark, later classification feedback):

    p' = sigmoid(a * logit(p) + b)

The map is monotone, so it never changes which tag wins, only how sure the result says it is.
It applies only to results the fitted scorer produced: a fallback to the offline scorer, or a
catalog match, keeps its own confidence.

    atma-classify calibrate --backend decision --benchmark real --multi-root --out calibration.json
    ATMA_CLASSIFIER_CALIBRATION=calibration.json   # the router then applies it
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, Sequence

from .base import ClassificationResult, SoulTreeView

_EPS = 1e-4
DEFAULT_THRESHOLDS = (0.5, 0.65, 0.8, 0.9, 0.95)


def _logit(p: float) -> float:
    p = min(1.0 - _EPS, max(_EPS, float(p)))
    return math.log(p / (1.0 - p))


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def fit_platt(points: Sequence[tuple[float, bool]], *, l2: float = 1e-2, iters: int = 100) -> tuple[float, float]:
    """Fit (a, b) by Newton's method on log loss, with a small ridge pull towards the identity map.

    The ridge (on a - 1 and b) keeps a fit on a few dozen cases from running away when one side
    is perfectly separated; with no points the identity map (1, 0) comes back.
    """
    pts = [(_logit(p), 1.0 if ok else 0.0) for p, ok in points]
    a, b = 1.0, 0.0
    if not pts:
        return a, b

    def loss(a_: float, b_: float) -> float:
        total = 0.5 * l2 * ((a_ - 1.0) ** 2 + b_ ** 2)
        for x, y in pts:
            z = a_ * x + b_
            # log(1 + e^z) - y*z, computed without overflow
            total += (z if z > 0 else 0.0) + math.log1p(math.exp(-abs(z))) - y * z
        return total

    current = loss(a, b)
    for _ in range(iters):
        ga, gb = l2 * (a - 1.0), l2 * b
        haa, hab, hbb = l2, 0.0, l2
        for x, y in pts:
            q = _sigmoid(a * x + b)
            r = q - y
            w = q * (1.0 - q)
            ga += r * x
            gb += r
            haa += w * x * x
            hab += w * x
            hbb += w
        det = haa * hbb - hab * hab
        if det <= 1e-12:
            break
        da = (hbb * ga - hab * gb) / det
        db = (haa * gb - hab * ga) / det
        # Backtracking: a full Newton step overshoots when scores saturate near 0 or 1.
        step = 1.0
        while step > 1e-6:
            trial = loss(a - step * da, b - step * db)
            if trial <= current:
                break
            step *= 0.5
        else:
            break
        a, b, current = a - step * da, b - step * db, trial
        if abs(step * da) < 1e-9 and abs(step * db) < 1e-9:
            break
    return a, b


@dataclass(frozen=True)
class Calibration:
    a: float
    b: float
    scorer: str
    model: str = ""
    cases: int = 0
    source: str = ""
    # The auto-tag gate this fit supports (held-out precision at or above the target), if any.
    min_confidence: float | None = None

    def apply(self, confidence: float) -> float:
        return _sigmoid(self.a * _logit(confidence) + self.b)

    def applies_to(self, result: ClassificationResult) -> bool:
        return (
            result.method == f"hierarchical:{self.scorer}"
            or result.method == self.scorer
            or result.method.startswith(f"{self.scorer}:")
        )

    def to_dict(self) -> dict[str, Any]:
        return {"method": "platt", "a": self.a, "b": self.b, "scorer": self.scorer, "model": self.model,
                "cases": self.cases, "source": self.source, "min_confidence": self.min_confidence}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Calibration":
        if data.get("method", "platt") != "platt":
            raise ValueError(f"unsupported calibration method: {data.get('method')!r}")
        return cls(a=float(data["a"]), b=float(data["b"]), scorer=str(data["scorer"]),
                   model=str(data.get("model") or ""), cases=int(data.get("cases") or 0),
                   source=str(data.get("source") or ""),
                   min_confidence=None if data.get("min_confidence") is None else float(data["min_confidence"]))

    @classmethod
    def load(cls, path: str | Path) -> "Calibration":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")


class CalibratedClassifier:
    """Wraps a classifier and remaps the confidence of results its fitted scorer produced."""

    def __init__(self, inner: Any, calibration: Calibration):
        self.inner = inner
        self.calibration = calibration
        self.name = getattr(inner, "name", type(inner).__name__)

    def __getattr__(self, item: str) -> Any:
        return getattr(self.inner, item)

    def _remap(self, result: ClassificationResult) -> ClassificationResult:
        if not result.path or not self.calibration.applies_to(result):
            return result
        secondary = tuple(
            replace(s, confidence=self.calibration.apply(s.confidence))
            if s.path and self.calibration.applies_to(s)
            else s
            for s in result.secondary
        )
        return replace(result, confidence=self.calibration.apply(result.confidence), secondary=secondary)

    def classify(self, title: str, description: str = "", hint: str | None = None,
                 tree: SoulTreeView | None = None) -> ClassificationResult:
        return self._remap(self.inner.classify(title=title, description=description, hint=hint, tree=tree))


def points_from_report(report: dict[str, Any], scorer: str | None = None) -> list[tuple[float, bool]]:
    """(confidence, right) for every answered case of an eval report, including abstain false positives.

    Answering on an ``expect_abstain`` case is a false positive (``ok=False``) and MUST enter
    Platt fitting and the held-out precision gate. With ``scorer``, only cases that scorer
    answered are included: those are the ones the fit will remap.
    """
    out = []
    for case in report.get("cases") or []:
        if not case.get("predicted_path"):
            continue
        if scorer and case.get("method") != f"hierarchical:{scorer}":
            continue
        ok = False if case.get("expect_abstain") else bool(case.get("exact_ok"))
        out.append((float(case.get("confidence") or 0.0), ok))
    return out


def _ece(points: Iterable[tuple[float, bool]], bins: int = 10) -> float | None:
    pts = list(points)
    if not pts:
        return None
    total = 0.0
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        cell = [(p, ok) for p, ok in pts if lo <= p < hi or (i == bins - 1 and p == 1.0)]
        if cell:
            conf = sum(p for p, _ in cell) / len(cell)
            acc = sum(1 for _, ok in cell if ok) / len(cell)
            total += len(cell) / len(pts) * abs(conf - acc)
    return total


def gate_table(points: Sequence[tuple[float, bool]], total_cases: int,
               thresholds: Sequence[float] = DEFAULT_THRESHOLDS) -> list[dict[str, Any]]:
    """For each threshold: how many tasks would auto-tag, how many of those wrongly."""
    rows = []
    for th in thresholds:
        tagged = [(p, ok) for p, ok in points if p >= th]
        wrong = sum(1 for _, ok in tagged if not ok)
        rows.append({"threshold": th, "auto_tagged": len(tagged), "wrong": wrong,
                     "coverage": len(tagged) / total_cases if total_cases else 0.0,
                     "precision": (len(tagged) - wrong) / len(tagged) if tagged else None})
    return rows


def cross_validate(points: Sequence[tuple[float, bool]], *, folds: int = 5, repeats: int = 20, seed: int = 0,
                   total_cases: int | None = None,
                   thresholds: Sequence[float] = DEFAULT_THRESHOLDS) -> dict[str, Any]:
    """Held-out view of the fit: each point is remapped by a fit that never saw it.

    Repeated k-fold; per-threshold counts are averaged over repeats, so they read as "out of
    ``total_cases`` tasks, about this many would auto-tag and this many of those would be wrong".
    """
    pts = list(points)
    total = total_cases or len(pts)
    if len(pts) < folds * 2:
        raise ValueError(f"need at least {folds * 2} answered cases to cross-validate, got {len(pts)}")
    rng = random.Random(seed)
    raw_ece = _ece(pts)
    eces, tables = [], []
    for _ in range(repeats):
        order = list(range(len(pts)))
        rng.shuffle(order)
        held: list[tuple[float, bool]] = []
        for k in range(folds):
            test = set(order[k::folds])
            a, b = fit_platt([pts[i] for i in order if i not in test])
            held.extend((_sigmoid(a * _logit(pts[i][0]) + b), pts[i][1]) for i in test)
        eces.append(_ece(held))
        tables.append(gate_table(held, total, thresholds))
    avg = []
    for j, th in enumerate(thresholds):
        tagged = sum(t[j]["auto_tagged"] for t in tables) / repeats
        wrong = sum(t[j]["wrong"] for t in tables) / repeats
        avg.append({"threshold": th, "auto_tagged": round(tagged, 1), "wrong": round(wrong, 1),
                    "coverage": tagged / total if total else 0.0,
                    "precision": (tagged - wrong) / tagged if tagged else None})
    return {"answered": len(pts), "total_cases": total, "folds": folds, "repeats": repeats,
            "raw_ece": raw_ece, "heldout_ece": sum(eces) / len(eces),
            "raw_gate": gate_table(pts, total, thresholds), "heldout_gate": avg}


DEFAULT_TARGET_PRECISION = 0.93

# Default Platt calibration parameters fitted strictly on benchmark_real.json (split="dev_cal")
# with the neural coarse-to-fine raw selection policy — ZERO holdout split leakage.
DEFAULT_CALIBRATIONS: dict[str, Calibration] = {
    "coarse_to_fine:onnx": Calibration(
        a=1.6062595318,
        b=1.8255477951,
        scorer="coarse_to_fine:onnx",
        model="all-MiniLM-L6-v2+nli-deberta-v3-xsmall",
        cases=129,
        source="benchmark_real.json:dev_cal; raw gate=0.42, margin=0.04",
        min_confidence=0.70,
    ),
    "coarse_to_fine": Calibration(
        a=1.6062595318,
        b=1.8255477951,
        scorer="coarse_to_fine",
        model="all-MiniLM-L6-v2+nli-deberta-v3-xsmall",
        cases=129,
        source="benchmark_real.json:dev_cal; raw gate=0.42, margin=0.04",
        min_confidence=0.70,
    ),
}


def default_calibration_for(scorer: str) -> Calibration | None:
    """Return bundled dev_cal-fitted Platt calibration for ``scorer``, if available."""
    key = (scorer or "").strip().lower()
    if not key:
        return None
    if key in DEFAULT_CALIBRATIONS:
        return DEFAULT_CALIBRATIONS[key]
    if ":" in key:
        prefix = key.split(":", 1)[0]
        return DEFAULT_CALIBRATIONS.get(prefix)
    return None


def recommend_min_confidence(points: Sequence[tuple[float, bool]], *,
                             target_precision: float = DEFAULT_TARGET_PRECISION,
                             total_cases: int | None = None, min_tagged: float | None = None,
                             **cv_kwargs: Any) -> tuple[float | None, dict[str, Any]]:
    """The lowest auto-tag gate whose held-out precision reaches ``target_precision``.

    A gate must also auto-tag at least ``min_tagged`` cases (default: 10% of the answered ones,
    and never fewer than 5): near the top of the scale a gate tags two or three tasks, and their
    precision says nothing. None when no gate qualifies. Returns (gate, the fine-grained
    cross-validation it was read from).
    """
    grid = tuple(round(0.5 + 0.01 * i, 2) for i in range(50))
    cv = cross_validate(points, total_cases=total_cases, thresholds=grid, **cv_kwargs)
    floor = max(5.0, 0.1 * len(points)) if min_tagged is None else float(min_tagged)
    for row in cv["heldout_gate"]:
        if row["auto_tagged"] >= floor and row["precision"] is not None and row["precision"] >= target_precision:
            return row["threshold"], cv
    return None, cv

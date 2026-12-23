#!/usr/bin/env python3
"""Fit and report flat-fusion confidence for a Soul Tree and benchmark.

    scripts/fit_flat_fusion.py            # fit on dev_cal, print the policy values to paste
    scripts/fit_flat_fusion.py --report   # score the current policy on dev_cal and holdout

Only ``dev_cal`` cases are used for fitting. ``--report`` is the only thing that reads ``holdout``.
Run it with the Atma API interpreter; set ATMA_NLP_DIR when the encoder is not in the default cache.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "atma" / "api"), str(ROOT / "lib" / "src"), str(ROOT)]

from atma.soul_tree.audit import _resolve_nlp_dir  # noqa: E402
from utils.classifiers.base import SoulTreeView  # noqa: E402
from utils.classifiers.decider import LocalDecider  # noqa: E402
from utils.classifiers.eval import gold_slots  # noqa: E402
from utils.classifiers.flat_fusion import FlatFusionClassifier  # noqa: E402

BENCH = ROOT / "atma/api/utils/classifiers/benchmark_real.json"


def inside(node, slots) -> bool:
    """The node is an expected one, or a more specific node under it."""
    return any(node.category == cat and tuple(node.path[: len(path)]) == tuple(path)
               for slot in slots for cat, path in slot)


def fit(rows) -> tuple[np.ndarray, float]:
    x = np.array([[1.0, r[0], r[1]] for r in rows])
    y = np.array([r[2] for r in rows], dtype=float)
    w = np.zeros(3)
    for _ in range(100):
        p = 1 / (1 + np.exp(-x @ w))
        step = np.linalg.solve(x.T @ (x * (p * (1 - p))[:, None]) + 1e-3 * np.eye(3), x.T @ (y - p) - 1e-3 * w)
        w += step
        if abs(step).max() < 1e-9:
            break
    return w, float(np.mean((1 / (1 + np.exp(-x @ w)) - y) ** 2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--benchmark", type=Path, default=BENCH)
    parser.add_argument("--tree", default=None)
    parser.add_argument("--no-model", action="store_true", help="Fit or report the hashed-word mode.")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--ids", type=Path, help="With --report: a benchmark file; its case ids are reported apart.")
    args = parser.parse_args()
    cases = json.loads(args.benchmark.read_text())["cases"]
    tree = SoulTreeView.load_default(args.tree)
    model = FlatFusionClassifier(nlp_dir=None if args.no_model else _resolve_nlp_dir(), decider=LocalDecider.from_env())

    if not args.report:
        rows = []
        for case in (c for c in cases if c.get("split") == "dev_cal"):
            ranked, gap = model.rank(case["title"], case.get("description") or "", tree)
            slots = gold_slots(case)
            rows.append((ranked[0][1], gap, bool(slots) and inside(ranked[0][0], slots)))
        w, brier = fit(rows)
        print(json.dumps({"cases": len(rows), "bias": round(w[0], 3), "score": round(w[1], 3), "gap": round(w[2], 3),
                          "brier": round(brier, 4)}))
        return 0

    apart = {c["id"] for c in json.loads(args.ids.read_text())["cases"]} if args.ids else set()
    gate = float(os.environ.get("ATMA_AUTOTAG_MIN_CONFIDENCE") or 0.65)
    model.index(tree)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda c: model.classify(c["title"], c.get("description") or "", tree=tree), cases))
    groups: dict[str, list] = {}
    for case, result in zip(cases, results):
        name = f"{case.get('split')}{'/listed' if case['id'] in apart else '/rest' if apart else ''}"
        groups.setdefault(name, []).append((gold_slots(case), result))
    for name, rows in sorted(groups.items()):
        scored = [(s, r, tree.get_node(r.node_id) if r.node_id else None) for s, r in rows]
        real = [x for x in scored if x[0]]
        n = len(real)
        linked = [x for x in real if x[2] is not None and x[1].confidence >= gate]
        tag_ok = [x for x in linked if inside(x[2], x[0])]
        shown = [x for x in real if any(inside(tree.get_node(i), x[0])
                                        for step in x[1].trace for i in list(step.scores)[:3])]
        abstain = [x for x in scored if not x[0]]
        decided = sum(x[1].method.endswith(":decider") or x[1].abstain_reason == "decider_none" for x in scored)
        print(f"{name:18} n={n} linked={100*len(linked)/n:.1f}% right={100*len(tag_ok)/n:.1f}% "
              f"wrong={100*(len(linked)-len(tag_ok))/n:.1f}% right_in_top3={100*len(shown)/n:.1f}% "
              f"abstain={sum(x[2] is None or x[1].confidence < gate for x in abstain)}/{len(abstain)} asked={decided}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

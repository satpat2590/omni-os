"""Score capture's Dharma decisions: task, routine, errand, or waiting for the owner.

The classifier benchmarks (``eval.py``) score Soul Tree paths. This one scores what Dharma stores,
through the same ``governance.preview`` that capture uses, on ``benchmark_dharma.json``. The number
that matters most is ``growth_as_errand``: growth filed as an errand silently loses its points, so
it must stay at zero.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Sequence

DHARMA_BENCHMARK_PATH = Path(__file__).with_name("benchmark_dharma.json")
GROWTH_KINDS = ("task", "routine")


def load_cases(path: str | Path | None = None, *, split: str | None = None) -> list[dict[str, Any]]:
    cases = json.loads(Path(path or DHARMA_BENCHMARK_PATH).read_text(encoding="utf-8"))["cases"]
    return [c for c in cases if split in (None, "all") or c.get("split") == split]


def predicted_kind(preview: dict[str, Any]) -> str:
    """The kind capture would store, with untagged growth reported as needs_context."""
    kind = preview.get("kind") or "task"
    if kind == "errand":
        return "errand"
    if not preview.get("auto"):
        # Not tagged: Dharma stores it as a task that waits for context. A schedule still counts.
        return "routine" if preview.get("schedule") else "needs_context"
    return kind


def evaluate(cases: Sequence[dict[str, Any]], preview: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    if preview is None:
        from .. import governance

        def preview(title, description):
            return governance.preview(title, description, None, resolve_tags=False)

    rows = []
    for case in cases:
        got = preview(case["title"], case.get("description") or "")
        kind = predicted_kind(got)
        expected = case["expected_kind"]
        top = got["suggestions"][0] if got.get("auto") and got.get("suggestions") else None
        row = dict(id=case["id"], title=case["title"], expected=expected, kind=kind,
                   method=got.get("method"), schedule=got.get("schedule"),
                   path=[top["category"], *top["path"]] if top else None)
        row["ok"] = kind == expected
        if expected == "routine" or case.get("expected_routine"):
            want = case.get("expected_routine") or {}
            sched = got.get("schedule") or {}
            row["schedule_ok"] = sched.get("kind") == want.get("kind") and sched.get("count") == want.get("count")
        if case.get("expected_category") and top:
            row["category_ok"] = top["category"] == case["expected_category"]
            if case.get("expected_path"):
                row["path_ok"] = list(top["path"]) == list(case["expected_path"])
        rows.append(row)

    def count(pred: Callable[[dict[str, Any]], bool]) -> int:
        return sum(1 for r in rows if pred(r))

    errand_expected = count(lambda r: r["expected"] == "errand")
    errand_predicted = count(lambda r: r["kind"] == "errand")
    errand_hit = count(lambda r: r["expected"] == "errand" and r["kind"] == "errand")
    scheduled = [r for r in rows if "schedule_ok" in r]
    tagged = [r for r in rows if "category_ok" in r]
    return dict(
        total=len(rows),
        kind_accuracy=round(count(lambda r: r["ok"]) / len(rows), 4) if rows else 0.0,
        errand_precision=round(errand_hit / errand_predicted, 4) if errand_predicted else None,
        errand_recall=round(errand_hit / errand_expected, 4) if errand_expected else None,
        growth_as_errand=count(lambda r: r["expected"] in GROWTH_KINDS and r["kind"] == "errand"),
        waiting_as_errand=count(lambda r: r["expected"] == "needs_context" and r["kind"] == "errand"),
        growth_waiting=count(lambda r: r["expected"] in GROWTH_KINDS and r["kind"] == "needs_context"),
        schedule_accuracy=round(sum(r["schedule_ok"] for r in scheduled) / len(scheduled), 4) if scheduled else None,
        category_accuracy=round(sum(r["category_ok"] for r in tagged) / len(tagged), 4) if tagged else None,
        rows=rows,
    )

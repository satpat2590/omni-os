#!/usr/bin/env python3
"""Dharma cohort replay release gate.

Replays owner-confirmed labels against a candidate classifier. A release fails
when any label the incumbent matched is missed by the candidate. The gate never
rewrites tags.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Callable, Mapping, Sequence

HISTORY_ONLY = {"resuggest", "cleared"}
PredictFn = Callable[[Mapping[str, Any]], Any]


def _norm_path(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(part for part in value.replace(">", "/").split("/") if part.strip())
    if isinstance(value, Mapping):
        category = str(value.get("category") or "")
        path = value.get("path") or []
        parts = [category] if category else []
        parts.extend(str(part) for part in path)
        return tuple(part for part in parts if part)
    if isinstance(value, (list, tuple)):
        if value and isinstance(value[0], Mapping):
            return _norm_path(value[0])
        return tuple(str(part) for part in value if str(part).strip())
    return (str(value),)


def gold_label(case: Mapping[str, Any]) -> tuple[str, ...]:
    if case.get("expected_paths"):
        return _norm_path(case["expected_paths"])
    if case.get("expected_path") or case.get("expected_category"):
        return _norm_path({
            "category": case.get("expected_category"),
            "path": case.get("expected_path") or [],
        })
    if case.get("corrected_paths"):
        return _norm_path(case["corrected_paths"])
    return _norm_path(case.get("label") or case.get("expected"))


def predicted_label(prediction: Any) -> tuple[str, ...]:
    if prediction is None:
        return ()
    if isinstance(prediction, Mapping):
        if prediction.get("abstain") or prediction.get("status") == "unresolved":
            return ()
        if prediction.get("paths"):
            return _norm_path(prediction["paths"])
        return _norm_path(prediction)
    return _norm_path(prediction)


def matches(prediction: Any, gold: tuple[str, ...]) -> bool:
    got = predicted_label(prediction)
    if not gold:
        return not got
    return got == gold or (len(got) >= len(gold) and got[: len(gold)] == gold) or (
        len(gold) >= len(got) and gold[: len(got)] == got and bool(got)
    )


def owner_confirmed_cases(
    feedback: Sequence[Mapping[str, Any]] = (),
    tasks: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Latest owner feedback wins; manual tasks fill gaps. History-only rows are skipped."""
    latest: dict[Any, Mapping[str, Any]] = {}
    for row in sorted(feedback, key=lambda item: (str(item.get("created_at") or ""), item.get("id") or 0)):
        latest[row.get("task_id")] = row
    cases: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for row in latest.values():
        if row.get("kind") in HISTORY_ONLY:
            continue
        gold = gold_label(row)
        title = str(row.get("title") or "").strip()
        if not title or not gold:
            continue
        cases.append({
            "id": f"feedback-{row.get('task_id')}",
            "task_id": row.get("task_id"),
            "title": title,
            "description": str(row.get("description") or ""),
            "expected_category": gold[0] if gold else "",
            "expected_path": list(gold[1:]),
            "source": "owner_feedback",
        })
        seen.add(row.get("task_id"))
    for task in tasks:
        if task.get("id") in seen:
            continue
        classification = task.get("classification") or {}
        if classification.get("method") != "manual" and not task.get("manual"):
            continue
        gold = gold_label(task) or gold_label(classification)
        title = str(task.get("title") or "").strip()
        if not title or not gold:
            continue
        cases.append({
            "id": f"manual-{task.get('id')}",
            "task_id": task.get("id"),
            "title": title,
            "description": str(task.get("description") or ""),
            "expected_category": gold[0] if gold else "",
            "expected_path": list(gold[1:]),
            "source": "manual",
        })
    return cases


def replay(
    cases: Sequence[Mapping[str, Any]],
    candidate: PredictFn,
    incumbent: PredictFn | None = None,
) -> dict[str, Any]:
    rows = []
    regressions = []
    for case in cases:
        gold = gold_label(case)
        cand = candidate(case)
        inc = incumbent(case) if incumbent is not None else gold
        cand_ok = matches(cand, gold)
        inc_ok = matches(inc, gold)
        row = {
            "id": case.get("id"),
            "title": case.get("title"),
            "gold": list(gold),
            "candidate": list(predicted_label(cand)),
            "incumbent": list(predicted_label(inc)),
            "candidate_ok": cand_ok,
            "incumbent_ok": inc_ok,
            "regression": bool(inc_ok and not cand_ok),
        }
        rows.append(row)
        if row["regression"]:
            regressions.append(row)
    return {
        "cases": len(rows),
        "regressions": len(regressions),
        "passed": len(regressions) == 0,
        "rows": rows,
        "failed": regressions,
        "read_only": True,
    }


def gate(report: Mapping[str, Any]) -> dict[str, Any]:
    if not report.get("passed") or int(report.get("regressions") or 0) != 0:
        failed = report.get("failed") or []
        detail = ", ".join(str(row.get("id") or row.get("title")) for row in failed[:8])
        raise ValueError(
            f"Dharma cohort replay failed: {report.get('regressions')} regression(s)"
            + (f" ({detail})" if detail else "")
        )
    return {
        "cases": report.get("cases", 0),
        "regressions": 0,
        "passed": True,
    }


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "cases" in raw:
        return list(raw["cases"])
    if isinstance(raw, list):
        return list(raw)
    raise ValueError(f"Expected cohort cases in {path}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", required=True, help="Owner-confirmed cohort JSON")
    parser.add_argument("--candidate", required=True, help="Candidate predictions JSON keyed by case id")
    parser.add_argument("--incumbent", default=None, help="Incumbent predictions JSON keyed by case id")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    cases = load_cases(args.cohort)
    candidate_map = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    incumbent_map = json.loads(Path(args.incumbent).read_text(encoding="utf-8")) if args.incumbent else None

    def lookup(table):
        return lambda case: table.get(str(case.get("id")), table.get(case.get("title")))

    report = replay(cases, lookup(candidate_map), lookup(incumbent_map) if incumbent_map is not None else None)
    try:
        gate(report)
        code = 0
    except ValueError as exc:
        report["error"] = str(exc)
        code = 1
    if args.json:
        json.dump(report, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"cohort {report['cases']} cases, {report['regressions']} regressions")
        if report.get("error"):
            print(report["error"], file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

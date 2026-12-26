#!/usr/bin/env python3
"""Scheduled Pi tester + curation loop for Soul Tree triage.

Reads the Soul Tree dev config, reviews unclassified and below-gate UAT tasks
plus owner feedback, optionally runs probe-suite over the curated and real
benchmarks, deduplicates proposed cards, and writes a curator handoff.

The loop is read-only against Dharma: it never rewrites tags. Tests inject
fixtures so the planner stays deterministic and offline.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

import yaml

HOME = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = HOME / ".pi" / "soul-tree-dev.yaml"
LOCAL_CONFIG = HOME / ".pi" / "soul-tree-dev.local.yaml"
HANDOFF_ROLE = "curator"
OPEN_STATUSES = {"backlog", "ready", "in_progress", "review", "blocked"}


def _normalize_title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").casefold()))


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load the Soul Tree Pi dev config. Local override wins when present."""
    if path is None:
        env = (os.environ.get("OMNI_SOUL_TREE_DEV_CONFIG") or "").strip()
        if env:
            path = Path(env)
        elif LOCAL_CONFIG.is_file():
            path = LOCAL_CONFIG
        else:
            path = DEFAULT_CONFIG
    target = Path(path)
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Soul Tree dev config must be a mapping: {target}")
    review = dict(raw.get("review") or {})
    benchmarks = dict(raw.get("benchmarks") or {})
    probe = dict(raw.get("probe") or {})
    config = {
        "version": int(raw.get("version") or 1),
        "schedule": str(raw.get("schedule") or "every 6h"),
        "review": {
            "unclassified": bool(review.get("unclassified", True)),
            "below_gate": bool(review.get("below_gate", True)),
            "owner_feedback": bool(review.get("owner_feedback", True)),
            "below_gate_confidence": float(review.get("below_gate_confidence", 0.65)),
            "uat_limit": int(review.get("uat_limit", 50)),
        },
        "benchmarks": {
            "curated": str(benchmarks.get("curated") or "atma/api/utils/classifiers/benchmark_curated.json"),
            "real": str(benchmarks.get("real") or "atma/api/utils/classifiers/benchmark_real.json"),
        },
        "probe": {
            "backends": list(probe.get("backends") or ["instant", "flat_fusion", "local"]),
            "create_card": bool(probe.get("create_card", False)),
        },
        "dedupe": bool(raw.get("dedupe", True)),
        "handoff": str(raw.get("handoff") or HANDOFF_ROLE),
        "path": str(target),
    }
    if config["handoff"] != HANDOFF_ROLE:
        raise ValueError("handoff must be curator")
    if not 0.0 <= config["review"]["below_gate_confidence"] <= 1.0:
        raise ValueError("below_gate_confidence must be between 0 and 1")
    return config


def _confidence(task: Mapping[str, Any]) -> float | None:
    classification = task.get("classification") or {}
    value = classification.get("confidence", task.get("confidence"))
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_unclassified(task: Mapping[str, Any]) -> bool:
    tags = task.get("tags") or task.get("links") or []
    category = str(task.get("category") or "").strip().lower()
    if category == "errand" or str(task.get("kind") or "").lower() == "errand":
        return False
    return not tags and category in ("", "unclassified", "none")


def _is_below_gate(task: Mapping[str, Any], threshold: float) -> bool:
    if _is_unclassified(task):
        return False
    classification = task.get("classification") or {}
    if classification.get("method") == "manual":
        return False
    confidence = _confidence(task)
    if confidence is None:
        return False
    auto = classification.get("auto")
    if auto is False:
        return True
    return confidence < threshold


def collect_review_queue(
    tasks: Sequence[Mapping[str, Any]],
    feedback: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Build the tester review queue from UAT tasks and owner feedback."""
    review = config["review"]
    limit = max(1, int(review["uat_limit"]))
    queue: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(item: dict[str, Any]) -> None:
        key = _normalize_title_key(str(item.get("title") or ""))
        if not key or key in seen:
            return
        seen.add(key)
        queue.append(item)

    for task in tasks:
        title = str(task.get("title") or "").strip()
        if not title:
            continue
        reasons: list[str] = []
        if review["unclassified"] and _is_unclassified(task):
            reasons.append("unclassified")
        if review["below_gate"] and _is_below_gate(task, float(review["below_gate_confidence"])):
            reasons.append("below_gate")
        if reasons:
            add({
                "source": "uat",
                "task_id": task.get("id"),
                "title": title,
                "description": str(task.get("description") or ""),
                "reasons": reasons,
                "manual": bool((task.get("classification") or {}).get("method") == "manual"),
            })
        if len(queue) >= limit:
            break

    if review["owner_feedback"]:
        latest: dict[Any, Mapping[str, Any]] = {}
        for row in feedback:
            latest[row.get("task_id")] = row
        for row in latest.values():
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            add({
                "source": "owner_feedback",
                "task_id": row.get("task_id"),
                "title": title,
                "description": str(row.get("description") or ""),
                "reasons": ["owner_feedback"],
                "manual": True,
            })
    return queue[:limit]


def propose_card(item: Mapping[str, Any]) -> dict[str, Any]:
    title = f"Triage: {item['title']}"
    reasons = ",".join(item.get("reasons") or [])
    return {
        "title": title[:70],
        "domain": "soul-tree",
        "labels": ["triage"],
        "metadata": {
            "probe_signature": _normalize_title_key(str(item.get("title") or "")),
            "source": item.get("source"),
            "reasons": reasons,
            "task_id": item.get("task_id"),
        },
        "handoff": HANDOFF_ROLE,
    }


def find_duplicate(cards: Sequence[Mapping[str, Any]], proposed: Mapping[str, Any]) -> dict[str, Any] | None:
    title_key = _normalize_title_key(str(proposed.get("title") or ""))
    signature = str((proposed.get("metadata") or {}).get("probe_signature") or "")
    for card in cards:
        if str(card.get("status") or "").lower() not in OPEN_STATUSES and str(card.get("status") or ""):
            if str(card.get("status") or "").lower() in {"done", "dropped"}:
                continue
        meta = card.get("metadata") if isinstance(card.get("metadata"), Mapping) else {}
        if signature and str(meta.get("probe_signature") or "") == signature:
            return dict(card)
        if title_key and _normalize_title_key(str(card.get("title") or "")) == title_key:
            return dict(card)
    return None


def dedupe_cards(
    proposed: Sequence[Mapping[str, Any]],
    existing: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    kept: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    known = [dict(card) for card in existing]
    for card in proposed:
        match = find_duplicate(known, card)
        if match is not None:
            duplicates.append({"proposed": dict(card), "existing": match})
            continue
        kept.append(dict(card))
        known.append(dict(card, status=card.get("status") or "ready"))
    return {"new": kept, "duplicates": duplicates}


def load_json_list(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return _as_row_list(raw, source=str(path))


def _as_row_list(raw: Any, *, source: str) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [row for row in raw if isinstance(row, dict)]
    if isinstance(raw, dict):
        for key in ("tasks", "cases", "rows", "feedback", "cards"):
            if isinstance(raw.get(key), list):
                return [row for row in raw[key] if isinstance(row, dict)]
    raise ValueError(f"Expected a JSON list: {source}")


def _run_json(argv: Sequence[str], runner: Callable[..., str] | None = None) -> Any:
    if runner is not None:
        raw = runner(list(argv))
    else:
        result = subprocess.run(list(argv), cwd=HOME, text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError(f"{argv[0]} failed: {(result.stdout + result.stderr)[-1200:]}")
        raw = result.stdout
    return json.loads(raw or "[]")


def load_live_tasks(runner: Callable[..., str] | None = None) -> list[dict[str, Any]]:
    """Read-only Dharma task list used when --tasks is omitted."""
    atma = str(HOME / "atma" / "bin" / "atma")
    return _as_row_list(_run_json([atma, "task", "list", "--json"], runner), source="atma task list")


def load_live_feedback(runner: Callable[..., str] | None = None) -> list[dict[str, Any]]:
    atma = str(HOME / "atma" / "bin" / "atma")
    return _as_row_list(_run_json([atma, "task", "feedback", "--json"], runner), source="atma task feedback")


def load_live_cards(runner: Callable[..., str] | None = None) -> list[dict[str, Any]]:
    board = str(HOME / "core" / "bin" / "omni-board")
    return _as_row_list(_run_json([board, "list", "--json"], runner), source="omni-board list")


def load_live_audit(runner: Callable[..., str] | None = None) -> dict[str, Any]:
    """Read-only Dharma audit aggregates. Never rewrites tags."""
    atma = str(HOME / "atma" / "bin" / "atma")
    payload = _run_json([atma, "soul-tree", "dharma-audit", "--json"], runner)
    return payload if isinstance(payload, dict) else {"read_only": True}


def load_live_inputs(runner: Callable[..., str] | None = None) -> dict[str, Any]:
    return {
        "tasks": load_live_tasks(runner),
        "feedback": load_live_feedback(runner),
        "cards": load_live_cards(runner),
        "audit": load_live_audit(runner),
        "source": "live",
    }


def run_probe_suites(config: Mapping[str, Any], runner=None) -> dict[str, Any]:
    """Run probe-suite over curated and real benchmarks. ``runner`` is injectable."""
    results = {}
    for name, rel in config["benchmarks"].items():
        path = HOME / rel if not Path(rel).is_absolute() else Path(rel)
        if runner is not None:
            results[name] = runner(name, path, config)
            continue
        if not path.is_file():
            results[name] = {"skipped": True, "reason": "missing", "path": str(path)}
            continue
        sys.path[:0] = [str(HOME), str(HOME / "atma"), str(HOME / "atma" / "api"), str(HOME / "lib" / "src")]
        from atma.soul_tree.probe import probe_suite  # local import keeps --help cheap

        backends = ",".join(config["probe"]["backends"])
        results[name] = probe_suite(path, backends=backends, create_card=False)
    return results


def plan_loop(
    *,
    config: Mapping[str, Any] | None = None,
    tasks: Sequence[Mapping[str, Any]] = (),
    feedback: Sequence[Mapping[str, Any]] = (),
    existing_cards: Sequence[Mapping[str, Any]] = (),
    probe_results: Mapping[str, Any] | None = None,
    audit: Mapping[str, Any] | None = None,
    source: str = "fixture",
) -> dict[str, Any]:
    cfg = dict(config or load_config())
    queue = collect_review_queue(tasks, feedback, cfg)
    proposed = [propose_card(item) for item in queue]
    cards = dedupe_cards(proposed, existing_cards) if cfg.get("dedupe", True) else {
        "new": proposed, "duplicates": [],
    }
    return {
        "config": {k: v for k, v in cfg.items() if k != "path"} | {"path": cfg.get("path")},
        "queue": queue,
        "cards": cards,
        "probe": dict(probe_results or {}),
        "audit": dict(audit or {}),
        "source": source,
        "handoff": {
            "role": cfg.get("handoff") or HANDOFF_ROLE,
            "cards": cards["new"],
            "note": "Tester loop hands unclassified, below-gate, and owner-feedback items to the curator. No tree or tag writes.",
        },
        "read_only": True,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=None, help="Soul Tree Pi dev config path")
    parser.add_argument("--tasks", default=None, help="UAT tasks JSON fixture")
    parser.add_argument("--feedback", default=None, help="Owner feedback JSON fixture")
    parser.add_argument("--cards", default=None, help="Existing board cards JSON fixture")
    parser.add_argument("--live", action="store_true", help="Load tasks, feedback, cards, and Dharma audit from live read-only CLIs")
    parser.add_argument("--probe", action="store_true", help="Run probe-suite over curated and real benchmarks")
    parser.add_argument("--json", action="store_true", help="Emit the plan as JSON")
    parser.add_argument("--out", default=None, help="Write the curator handoff JSON here")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    probe_results = run_probe_suites(config) if args.probe else {}
    fixture_mode = any([args.tasks, args.feedback, args.cards]) and not args.live
    if fixture_mode:
        tasks = load_json_list(args.tasks)
        feedback = load_json_list(args.feedback)
        cards = load_json_list(args.cards)
        audit = {}
        source = "fixture"
    else:
        live = load_live_inputs()
        tasks, feedback, cards, audit = live["tasks"], live["feedback"], live["cards"], live["audit"]
        source = "live"
    plan = plan_loop(
        config=config,
        tasks=tasks,
        feedback=feedback,
        existing_cards=cards,
        probe_results=probe_results,
        audit=audit,
        source=source,
    )
    rendered = json.dumps(plan, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        Path(args.out).write_text(rendered, encoding="utf-8")
    if args.json or not args.out:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

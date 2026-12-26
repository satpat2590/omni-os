"""Deterministic tests for the Soul Tree Pi tester + curation loop."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import soul_tree_pi_loop as loop  # noqa: E402


def test_load_config_defaults_and_handoff():
    config = loop.load_config(ROOT / ".pi" / "soul-tree-dev.yaml")
    assert config["schedule"] == "every 6h"
    assert config["review"]["unclassified"] is True
    assert config["review"]["below_gate"] is True
    assert config["review"]["owner_feedback"] is True
    assert config["benchmarks"]["curated"].endswith("benchmark_curated.json")
    assert config["benchmarks"]["real"].endswith("benchmark_real.json")
    assert config["dedupe"] is True
    assert config["handoff"] == "curator"


def test_review_queue_unclassified_below_gate_and_feedback():
    config = loop.load_config(ROOT / ".pi" / "soul-tree-dev.yaml")
    tasks = [
        {"id": 1, "title": "Cut dovetail joints", "category": "unclassified", "tags": []},
        {"id": 2, "title": "Run 5k tempo", "category": "physical", "tags": ["running"],
         "classification": {"confidence": 0.40, "method": "flat_fusion"}},
        {"id": 3, "title": "Read a chapter", "category": "mental", "tags": ["reading"],
         "classification": {"confidence": 0.91, "method": "flat_fusion"}},
        {"id": 4, "title": "Buy soap", "category": "errand", "tags": [], "kind": "errand"},
        {"id": 5, "title": "Hand tagged yoga", "category": "physical", "tags": ["yoga"],
         "classification": {"confidence": 0.20, "method": "manual"}},
    ]
    feedback = [
        {"task_id": 9, "title": "Owner said this is baking", "created_at": "2026-01-01"},
        {"task_id": 9, "title": "Owner said this is baking", "created_at": "2026-01-02"},
    ]
    queue = loop.collect_review_queue(tasks, feedback, config)
    titles = [item["title"] for item in queue]
    assert titles == [
        "Cut dovetail joints",
        "Run 5k tempo",
        "Owner said this is baking",
    ]
    assert queue[0]["reasons"] == ["unclassified"]
    assert queue[1]["reasons"] == ["below_gate"]
    assert queue[2]["source"] == "owner_feedback"
    assert all(item.get("manual") is not True or item["source"] == "owner_feedback" for item in queue)


def test_dedupe_cards_by_signature_and_title():
    proposed = [
        loop.propose_card({"title": "Cut dovetail joints", "source": "uat", "reasons": ["unclassified"], "task_id": 1}),
        loop.propose_card({"title": "Run 5k tempo", "source": "uat", "reasons": ["below_gate"], "task_id": 2}),
    ]
    existing = [{
        "id": 12,
        "title": "Triage: Cut dovetail joints",
        "status": "ready",
        "metadata": {"probe_signature": "cut dovetail joints"},
    }]
    result = loop.dedupe_cards(proposed, existing)
    assert len(result["duplicates"]) == 1
    assert result["duplicates"][0]["existing"]["id"] == 12
    assert [card["title"] for card in result["new"]] == ["Triage: Run 5k tempo"]


def test_plan_loop_is_read_only_and_hands_off_to_curator(tmp_path):
    config = loop.load_config(ROOT / ".pi" / "soul-tree-dev.yaml")
    plan = loop.plan_loop(
        config=config,
        tasks=[{"id": 1, "title": "Cut dovetail joints", "category": "", "tags": []}],
        feedback=[],
        existing_cards=[],
        probe_results={"curated": {"passed": 3}, "real": {"passed": 8}},
    )
    assert plan["read_only"] is True
    assert plan["handoff"]["role"] == "curator"
    assert plan["cards"]["new"][0]["handoff"] == "curator"
    out = tmp_path / "handoff.json"
    assert loop.main(["--config", str(ROOT / ".pi" / "soul-tree-dev.yaml"),
                      "--tasks", str(_write(tmp_path / "tasks.json", [
                          {"id": 1, "title": "Cut dovetail joints", "tags": []},
                      ])),
                      "--json", "--out", str(out)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["handoff"]["role"] == "curator"
    assert written["source"] == "fixture"


def test_live_loaders_use_read_only_atma_and_board_clis():
    calls = []

    def runner(argv):
        calls.append(argv)
        joined = " ".join(argv)
        if "dharma-audit" in joined:
            return json.dumps({"read_only": True, "total_scanned": 2, "counts": {"untagged": 1}})
        if "feedback" in joined:
            return json.dumps([{"task_id": 9, "title": "Owner said this is baking"}])
        if "omni-board" in joined or argv[0].endswith("omni-board"):
            return json.dumps([{"id": 12, "title": "Triage: Cut dovetail joints", "status": "ready"}])
        return json.dumps([{"id": 1, "title": "Cut dovetail joints", "category": "", "tags": []}])

    live = loop.load_live_inputs(runner)
    assert live["source"] == "live"
    assert live["tasks"][0]["title"] == "Cut dovetail joints"
    assert live["feedback"][0]["task_id"] == 9
    assert live["cards"][0]["id"] == 12
    assert live["audit"]["counts"]["untagged"] == 1
    joined = [" ".join(call) for call in calls]
    assert any("task list --json" in item for item in joined)
    assert any("task feedback --json" in item for item in joined)
    assert any("dharma-audit --json" in item for item in joined)
    assert any("list --json" in item for item in joined)


def test_plan_loop_live_source_builds_queue_from_loaded_rows():
    config = loop.load_config(ROOT / ".pi" / "soul-tree-dev.yaml")
    plan = loop.plan_loop(
        config=config,
        tasks=[{"id": 1, "title": "Cut dovetail joints", "category": "", "tags": []}],
        feedback=[{"task_id": 9, "title": "Owner said this is baking"}],
        existing_cards=[{"id": 12, "title": "Triage: Cut dovetail joints", "status": "ready",
                         "metadata": {"probe_signature": "cut dovetail joints"}}],
        audit={"read_only": True, "counts": {"untagged": 1}},
        source="live",
    )
    assert plan["source"] == "live"
    assert plan["audit"]["counts"]["untagged"] == 1
    assert plan["cards"]["duplicates"]
    assert plan["handoff"]["cards"][0]["title"] == "Triage: Owner said this is baking"


def test_main_loads_live_inputs_when_fixtures_are_omitted(monkeypatch, tmp_path):
    monkeypatch.setattr(loop, "load_live_inputs", lambda runner=None: {
        "tasks": [{"id": 1, "title": "Cut dovetail joints", "tags": []}],
        "feedback": [],
        "cards": [],
        "audit": {"read_only": True, "total_scanned": 1},
        "source": "live",
    })
    out = tmp_path / "live.json"
    assert loop.main(["--config", str(ROOT / ".pi" / "soul-tree-dev.yaml"),
                      "--json", "--out", str(out)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["source"] == "live"
    assert written["queue"][0]["title"] == "Cut dovetail joints"
    assert written["audit"]["total_scanned"] == 1


def _write(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path

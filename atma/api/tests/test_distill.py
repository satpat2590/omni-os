"""Distillation rows for a local Soul Tree decision model, and the keyless local Jev provider (OMNI-34)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from utils.classifiers import DecisionModelScorer, SoulTreeView
from utils.classifiers.backends import local_provider
from utils.classifiers.distill import (
    ABSTAIN,
    build_rows,
    cases_from_feedback,
    rows_for_case,
    split_of,
    teacher_requests,
)
from utils.classifiers.eval import REAL_BENCHMARK_PATH, load_benchmark
from utils.classifiers.hierarchical import _build_child_choices, _build_root_choices

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def tree():
    return SoulTreeView.load_default()


def _gold(row):
    return {k: v for k, v in row["gold"]["branch"]["probabilities"].items() if v}


class _Capture:
    enabled = True

    def __init__(self):
        self.calls = []

    def decide(self, state, questions):
        self.calls.append((state, questions))
        return None


def test_rows_are_exactly_the_requests_the_scorer_sends(tree):
    case = {"id": "h", "title": "learn hiragana", "expected_category": "mental",
            "expected_path": ["Languages", "Japanese", "Hiragana"]}
    rows = rows_for_case(case, tree)
    # Independently build the scorer's own root and first-level requests.
    capture = _Capture()
    scorer = DecisionModelScorer(client=capture)
    scorer.score_choices("learn hiragana", _build_root_choices(tree), context={"level": 0, "scope": "roots"})
    scorer.score_choices("learn hiragana", _build_child_choices(tree, "mental", None),
                         context={"level": 1, "scope": "mental", "parent": None})
    assert (rows[0]["state"], rows[0]["questions"]) == capture.calls[0]
    assert (rows[1]["state"], rows[1]["questions"]) == capture.calls[1]
    for row in rows:
        probs = row["gold"]["branch"]["probabilities"]
        assert set(probs) == set(row["questions"]["branch"]["criteria"])
        assert abs(sum(probs.values()) - 1.0) < 1e-9


def test_a_path_walks_each_level_and_stops_where_the_path_ends(tree):
    hira = rows_for_case({"id": "h", "title": "learn hiragana", "expected_category": "mental",
                          "expected_path": ["Languages", "Japanese", "Hiragana"]}, tree)
    assert [_gold(r) for r in hira] == [
        {"mental": 1.0}, {"mental/languages": 1.0}, {"mental/languages/japanese": 1.0},
        {"mental/languages/japanese/hiragana": 1.0},
    ]  # Hiragana has no children, so no "stop here" row
    stop = rows_for_case({"id": "s", "title": "lift", "expected_category": "physical",
                          "expected_path": ["Strength Training"]}, tree)
    assert [_gold(r) for r in stop] == [{"physical": 1.0}, {"physical/strength-training": 1.0}, {ABSTAIN: 1.0}]


def test_two_tags_split_the_root_and_walk_both_branches(tree):
    rows = rows_for_case({"id": "v", "title": "timed mock coding interview solving graph dp", "expected_paths": [
        {"category": "mental", "path": ["Computer Science", "Algorithms"]},
        {"category": "financial", "path": ["Income and Career", "Career and Interviews"]},
    ]}, tree)
    assert _gold(rows[0]) == {"mental": 0.5, "financial": 0.5}
    golds = [_gold(r) for r in rows[1:]]
    assert {"financial/income-and-career/career-and-interviews": 1.0} in golds
    assert {"mental/computer-science/algorithms": 1.0} in golds


def test_same_root_two_tags_split_at_shared_parent_without_dropping_either_branch(tree):
    rows = rows_for_case({"id": "sr", "title": "refactor async python service tests", "expected_paths": [
        {"category": "mental", "path": ["Computer Science", "Python"]},
        {"category": "mental", "path": ["Computer Science", "Software Engineering", "Debugging and Testing"]},
    ]}, tree)
    by_scope = {r["state"]["scope"]: _gold(r) for r in rows}
    assert by_scope["roots"] == {"mental": 1.0}
    assert by_scope["mental"] == {"mental/computer-science": 1.0}
    assert by_scope["mental/computer-science"] == {
        "mental/computer-science/python": 0.5,
        "mental/computer-science/software-engineering": 0.5,
    }
    assert by_scope["mental/computer-science/software-engineering"] == {
        "mental/computer-science/software-engineering/debugging-and-testing": 1.0,
    }
    # Verify level-specific abstain semantics are present in distilled rows.
    root_row = next(r for r in rows if r["state"]["scope"] == "roots")
    child_row = next(r for r in rows if r["state"]["scope"] == "mental/computer-science")
    assert "needs_context" in root_row["questions"]["branch"]["criteria"][ABSTAIN]
    assert "STOP HERE" in child_row["questions"]["branch"]["criteria"][ABSTAIN]
    assert "Computer Science" in child_row["questions"]["branch"]["criteria"][ABSTAIN]


def test_abstain_and_root_only_cases(tree):
    abstain = rows_for_case({"id": "x", "title": "watch my friend's band", "expect_abstain": True}, tree)
    assert [_gold(r) for r in abstain] == [{ABSTAIN: 1.0}]
    root_only = rows_for_case({"id": "c", "title": "the thing for work", "root_only": "financial"}, tree)
    assert [_gold(r) for r in root_only] == [{"financial": 1.0}]


def test_build_rows_excludes_the_benchmark_prefers_trusted_sources_and_splits_stably(tree):
    bench = load_benchmark(REAL_BENCHMARK_PATH)
    teacher = [
        {"id": "t1", "title": "Pay the gas bill", "expected_category": "financial", "expected_path": ["Bills and Obligations"]},
        {"id": "t2", "title": bench[0]["title"], "description": bench[0]["description"],
         "expected_category": "mental", "expected_path": ["Writing"]},
        {"id": "t3", "title": "needs a label", "needs_label": True},
        {"id": "t4", "title": "bad path", "expected_category": "mental", "expected_path": ["Nope"]},
    ]
    feedback = [{"id": "f1", "title": "pay the gas bill", "expected_category": "financial",
                 "expected_path": ["Budgeting and Cashflow"]}]
    rows, stats = build_rows([("teacher", teacher), ("feedback", feedback)], tree, exclude=bench)
    assert stats["excluded"] == 1 and stats["skipped"] == 1 and len(stats["errors"]) == 1
    # The owner's label for the same text wins over the teacher's.
    gas = [r for r in rows if r["case_id"] == "f1"]
    assert _gold(gas[1]) == {"financial/budgeting-and-cashflow": 1.0} and gas[0]["weight"] == 3.0
    # The branch has children now, so the last question is whether to go deeper: the label says no.
    assert _gold(gas[2]) == {"abstain": 1.0} and len(gas) == 3
    assert not [r for r in rows if r["case_id"] in ("t1", "t2")]
    assert split_of({"title": "A b", "description": ""}, 0.5) == split_of({"title": "a  B"}, 0.5)


def test_cases_from_feedback_keeps_the_latest_choice_per_task():
    rows = [
        {"id": 1, "task_id": 7, "title": "x", "description": "", "created_at": "2026-11-27T10:00:00",
         "corrected_paths": [{"category": "mental", "path": ["Learning"]}], "corrected_category": "mental"},
        {"id": 2, "task_id": 7, "title": "x", "description": "", "created_at": "2026-11-27T11:00:00",
         "corrected_paths": [{"category": "mental", "path": ["Writing"]}], "corrected_category": "mental"},
        {"id": 3, "task_id": 8, "title": "y", "description": None, "created_at": "2026-11-27T11:00:00",
         "corrected_paths": [], "corrected_category": "social"},
    ]
    cases = {c["id"]: c for c in cases_from_feedback(rows)}
    assert cases["feedback-7"]["expected_path"] == ["Writing"]
    assert cases["feedback-8"]["root_only"] == "social"


def test_teacher_requests_cover_every_node(tree):
    reqs = teacher_requests(tree, per_node=10)
    assert len(reqs) == tree.total_nodes
    se = next(r for r in reqs if r["node_id"] == "mental/computer-science/software-engineering")
    assert se["children"] and "not in any of its children" in se["instructions"]
    assert all(r["count"] == 10 for r in reqs)


def test_teacher_requests_ask_for_two_tags_on_paired_branches(tree):
    reqs = {r["node_id"]: r for r in teacher_requests(tree, per_node=10)}
    arch = reqs["mental/computer-science/software-engineering/architecture"]["instructions"]
    assert "financial > Income and Career > Freelance and Consulting Admin" in arch and "both paths" in arch
    fc = reqs["financial/income-and-career/freelance-and-consulting-admin"]["instructions"]
    assert "mental > Computer Science > Software Engineering" in fc and "Debugging and Testing" in fc
    algo = reqs["mental/computer-science/algorithms"]["instructions"]
    assert "financial > Income and Career > Career and Interviews" in algo and "both paths" in algo
    assert "both paths" not in reqs["physical/endurance"]["instructions"]
    assert all("both paths" not in r["instructions"] for r in teacher_requests(tree, per_node=10, pairs={}))


def test_local_provider_is_keyless_loopback_only(monkeypatch):
    for name in ("ATMA_JEV_LOCAL_URL", "ATMA_JEV_LOCAL_MODEL", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert local_provider() is None
    assert DecisionModelScorer().client.enabled is False  # no keys, no local model

    monkeypatch.setenv("ATMA_JEV_LOCAL_URL", "http://127.0.0.1:8426")
    provider = local_provider()
    assert provider.name == "local" and provider.model == "laya-atma" and provider.static_key
    scorer = DecisionModelScorer()
    assert scorer.client.enabled is True
    assert [p.name for p in scorer.client.config.providers] == ["local"]

    monkeypatch.setenv("ATMA_JEV_LOCAL_URL", "https://decisions.example.com/v1")
    with pytest.raises(ValueError):
        local_provider()


def test_local_provider_round_trip_against_a_loopback_server(monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            keys = list(body["questions"]["branch"]["criteria"])
            probs = {k: (0.9 if k == "mental" else 0.1 / (len(keys) - 1)) for k in keys}
            out = json.dumps({"model": body["model"], "answers": {"branch": {"probabilities": probs}}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    class Server(HTTPServer):
        def server_bind(self):
            # HTTPServer.server_bind does a reverse DNS lookup (getfqdn) that can stall for seconds.
            import socketserver
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    server = Server(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("ATMA_JEV_LOCAL_URL", f"http://127.0.0.1:{server.server_port}")
        tree = SoulTreeView.load_default()
        scores = DecisionModelScorer().score_choices(
            "learn hiragana", _build_root_choices(tree), context={"level": 0, "scope": "roots"})
    finally:
        server.shutdown()
    assert scores["mental"] == 0.9
    assert seen[0]["model"] == "laya-atma" and seen[0]["state"]["task"] == "learn hiragana"


def test_distill_cli_builds_rows_and_requests(tmp_path):
    script = REPO_ROOT / "scripts" / "atma-distill"
    env = dict(os.environ, OMNI_PYTHON=sys.executable)
    cases = tmp_path / "cases.jsonl"
    cases.write_text(json.dumps({"cases": [
        {"title": "pay the gas bill", "expected_paths": [{"category": "financial", "path": ["Bills and Obligations"]}]},
    ]}) + "\n")
    out = tmp_path / "rows.jsonl"
    res = subprocess.run([str(script), "build", "--teacher", str(cases), "--out", str(out)],
                         capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["rows"] == 3  # root, branch, and "stop at this branch"
    req = tmp_path / "req.jsonl"
    subprocess.run([str(script), "teacher-prompts", "--out", str(req)], check=True, capture_output=True, env=env)
    assert len(req.read_text().splitlines()) == SoulTreeView.load_default().total_nodes


def test_atma_task_feedback_exports_rows(atma_db, clean_db):
    task = clean_db.query("insert into tasks(title,category) values ('the electric thing','financial') returning id")[0]
    clean_db.query("""insert into classification_feedback(task_id,kind,corrected_category,corrected_paths)
                      values (%s,'manual','financial','[{"category":"financial","path":["Bills"]}]')""",
                   (task["id"],))
    env = dict(os.environ, ATMA_PYTHON=sys.executable, ATMA_DATABASE_URL=atma_db)
    res = subprocess.run([str(REPO_ROOT / "atma" / "bin" / "atma"), "task", "feedback", "--json"],
                         cwd=str(REPO_ROOT), env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    rows = json.loads(res.stdout)
    assert rows[0]["title"] == "the electric thing" and rows[0]["kind"] == "manual"
    assert cases_from_feedback(rows)[0]["expected_path"] == ["Bills"]


def test_validate_distill_rows_and_promotion_gate(tree, tmp_path):
    from utils.classifiers.distill import check_laya_promotion_gate, main as distill_main, validate_distill_rows

    good = rows_for_case({"id": "g1", "title": "pay electric bill", "expected_category": "financial",
                          "expected_path": ["Bills and Obligations"]}, tree)
    for row in good:
        row["split"] = "train"
    assert validate_distill_rows(good, tree) == []

    # Probability sum drift and train/eval leakage are caught.
    bad_prob = [dict(good[0], gold={"branch": {"probabilities": {"financial": 0.4}}})]
    assert any("sum to 0.4" in e for e in validate_distill_rows(bad_prob, tree))

    leaked = [dict(good[0], split="train"), dict(good[0], split="eval")]
    assert any("leakage" in e for e in validate_distill_rows(leaked, tree))

    # Promotion gate matches OMNI-35 calibrated thresholds
    assert check_laya_promotion_gate({
        "exact_path_accuracy": 0.84, "wrong_answer_rate": 0.149,
        "auto_tag_precision": 0.93, "ece": 0.116,
    }) == []
    fails = check_laya_promotion_gate({
        "exact_path_accuracy": 0.56, "wrong_answer_rate": 0.243,
        "auto_tag_precision": 0.85, "ece": 0.157,
    })
    assert len(fails) == 4

    metrics_file = tmp_path / "metrics.json"
    metrics_file.write_text(json.dumps({
        "exact_path_accuracy": 0.84, "wrong_answer_rate": 0.149,
        "auto_tag_precision": 0.93, "ece": 0.116,
    }))
    assert distill_main(["gate", "--metrics", str(metrics_file)]) == 0

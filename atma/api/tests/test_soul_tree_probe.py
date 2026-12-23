"""Unit and CLI tests for Soul Tree live classification probe/triage and board facade (OMNI-52)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
API_ROOT = REPO_ROOT / "atma" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree import (  # noqa: E402
    DEFAULT_TREE_PATH,
    FAILURE_MODES,
    KIND_TO_LABELS,
    SOUL_TREE_BOARD_DOMAIN,
    SoulTreeBoardError,
    board_add,
    board_claim,
    board_comment,
    board_list,
    board_move,
    board_next,
    board_release,
    board_show,
    probe_task,
    probe_suite,
    render_board_result,
    render_probe_report,
)
from utils import router  # noqa: E402

ATMA_BIN = REPO_ROOT / "atma" / "bin" / "atma"
CRIME_AND_PUNISHMENT = "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky"


def _completed(args: list[str], returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


# ---------------------------------------------------------------------------
# Live probe tests (DB-free, zero router cache mutation, JSON schema)
# ---------------------------------------------------------------------------


def test_probe_crime_and_punishment_is_db_free_and_preserves_router_cache(monkeypatch, tmp_path):
    """Live probe runs cleanly without Postgres, does not mutate router caches, and diagnoses the misroute."""
    monkeypatch.delenv("ATMA_DATABASE_URL", raising=False)
    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    monkeypatch.delenv("ATMA_CLASSIFIER_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_TEST_NLP_DIR", raising=False)

    # Seed sentinel entries in router caches to verify probe leaves them untouched.
    router.reset()
    sentinel_key = ("sentinel",)
    with router._lock:
        router._cache[sentinel_key] = ("keep-clf", "keep-tree")
        router._calibration_cache[sentinel_key] = "keep-cal"

    try:
        report = probe_task(
            CRIME_AND_PUNISHMENT,
            expected="mental/reading-and-research",
            backends=["instant", "flat_fusion", "local", "coarse_to_fine", "dual_system", "semantic"],
            nlp_dir=tmp_path,  # empty dir -> graceful semantic unavailable
        )
    finally:
        with router._lock:
            cache_after = dict(router._cache)
            cal_after = dict(router._calibration_cache)
        router.reset()

    assert cache_after == {sentinel_key: ("keep-clf", "keep-tree")}
    assert cal_after == {sentinel_key: "keep-cal"}

    # Validate top-level JSON schema
    assert report["schema_version"] == 1
    assert report["task"]["title"] == CRIME_AND_PUNISHMENT
    assert "dostoevsky" in report["task"]["tokens"]
    assert report["tree"]["name"] == "omni-soul-tree"
    assert report["tree"]["node_count"] >= 137
    assert report["primary_backend"] == "instant"
    assert set(report["backends"]) == {"instant", "flat_fusion", "local", "coarse_to_fine", "dual_system", "semantic"}

    # Instant and local ran cleanly without Postgres; semantic reported unavailable gracefully.
    instant = report["backends"]["instant"]
    assert instant["available"] is True
    assert "confidence" in instant and "gate" in instant and "auto" in instant
    assert report["backends"]["local"]["available"] is True
    assert isinstance(report["backends"]["local"]["trace"], list)
    assert report["backends"]["semantic"]["available"] is False
    assert "reason" in report["backends"]["semantic"]

    # Rubric & neighbor diagnostics populated
    rubric_diag = report["rubric_diagnostics"]
    assert rubric_diag["expected_node"]["id"] == "mental/reading-and-research"
    assert isinstance(rubric_diag["lexical_neighbors"], list)
    assert len(rubric_diag["lexical_neighbors"]) > 0

    # Diagnosis & card draft
    diag = report["diagnosis"]
    assert diag["verdict"] in ("correct", "wrong")
    assert diag["failure_mode"] in FAILURE_MODES
    if instant["node_id"] != "mental/reading-and-research":
        assert diag["verdict"] == "wrong"
        assert diag["failure_mode"] == "classifier_issue"
        assert diag["suggested_board_kind"] == "classifier-bug"
        assert diag["suggested_owner_role"] == "classifier-engineer"
        assert diag["card_draft"] is not None
        assert diag["card_draft"]["domain"] == SOUL_TREE_BOARD_DOMAIN
        assert diag["card_draft"]["metadata"]["probe_signature"]
        assert "atma/bin/atma soul-tree probe" in diag["card_draft"]["metadata"]["repro_command"]

    rendered = render_probe_report(report)
    assert "Soul Tree Probe" in rendered
    assert "Diagnosis:" in rendered


def test_probe_missing_soul_tree_node_and_create_card_with_dedup(monkeypatch, tmp_path):
    """Missing expected node diagnoses `missing_soul_tree_node` and deduplicates open board cards."""
    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    recorded_cmds: list[list[str]] = []
    open_cards: list[dict[str, Any]] = []

    def fake_runner(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        if cmd[1] == "list":
            return _completed(cmd, 0, stdout=json.dumps(open_cards))
        if cmd[1] == "add":
            meta_idx = cmd.index("--meta-json")
            meta = json.loads(cmd[meta_idx + 1])
            new_card = {
                "id": 901,
                "title": cmd[2],
                "status": "ready" if "--ready" in cmd else "backlog",
                "domain": "soul-tree",
                "priority": 2,
                "labels": ["triage", "missing-node"],
                "metadata": meta,
            }
            open_cards.append(new_card)
            return _completed(cmd, 0, stdout=json.dumps(new_card))
        raise AssertionError(f"Unexpected board cmd: {cmd}")

    # First call creates card
    r1 = probe_task(
        CRIME_AND_PUNISHMENT,
        expected="mental/reading-and-research/literature-and-fiction",
        backends=["instant", "local"],
        nlp_dir=tmp_path,
        create_card=True,
        ready=True,
        board_bin=tmp_path / "omni-board",
        board_runner=fake_runner,
    )
    assert r1["diagnosis"]["verdict"] == "wrong"
    assert r1["diagnosis"]["failure_mode"] == "missing_soul_tree_node"
    assert r1["diagnosis"]["suggested_board_kind"] == "missing-node"
    assert r1["diagnosis"]["suggested_owner_role"] == "soul-tree-curator"
    assert r1["board_action"]["created"] is True
    assert r1["board_action"]["deduplicated"] is False
    assert r1["board_action"]["card"]["id"] == 901

    add_cmd = next(c for c in recorded_cmds if c[1] == "add")
    assert "--domain" in add_cmd and add_cmd[add_cmd.index("--domain") + 1] == "soul-tree"
    assert "--label" in add_cmd and "missing-node" in add_cmd
    assert "--meta-json" in add_cmd
    assert "--ready" in add_cmd

    # Second call with same task/expected deduplicates cleanly without calling `add` again
    r2 = probe_task(
        CRIME_AND_PUNISHMENT,
        expected="mental/reading-and-research/literature-and-fiction",
        backends=["instant", "local"],
        nlp_dir=tmp_path,
        create_card=True,
        board_bin=tmp_path / "omni-board",
        board_runner=fake_runner,
    )
    assert r2["board_action"]["created"] is False
    assert r2["board_action"]["deduplicated"] is True
    assert r2["board_action"]["card"]["id"] == 901
    assert sum(1 for c in recorded_cmds if c[1] == "add") == 1


def test_probe_correct_verdict_and_skips_card_creation(monkeypatch, tmp_path):
    """Exact catalog hit returns verdict='correct' and skips card creation even with --create-card."""
    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    called = False

    def fail_runner(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("board_runner should not be called when verdict is correct")

    report = probe_task(
        "Practice hiragana",
        expected="mental/languages/japanese/hiragana",
        backends=["instant"],
        nlp_dir=tmp_path,
        create_card=True,
        board_bin=tmp_path / "omni-board",
        board_runner=fail_runner,
    )
    assert not called
    assert report["backends"]["instant"]["method"] == "catalog"
    assert report["backends"]["instant"]["auto"] is True
    assert report["diagnosis"]["verdict"] == "correct"
    assert report["diagnosis"]["failure_mode"] == "correct"
    assert report["diagnosis"]["card_draft"] is None
    assert report["board_action"]["created"] is False


def test_probe_diagnoses_rubric_overlap_and_calibration_and_unknown_backend(tmp_path):
    """Verify rubric_or_example_overlap, calibration_or_threshold, and unknown backend handling."""
    custom_tree = tmp_path / "mini_tree.yaml"
    custom_tree.write_text(
        """version: 2
name: mini-test-tree
roots:
  - mental
root_descriptions:
  mental:
    description: Cognitive practice and study.
    outcome: I intend to train my mind.
nodes:
  - id: mental/algorithms
    name: Algorithms
    category: mental
    parent: null
    description: Dynamic programming, graph traversal, and complexity proofs.
    outcome: I intend to study algorithms.
    includes:
      - Graph traversal, dynamic programming, and greedy algorithms
    excludes:
      - Web frontend styling
    examples:
      - Solve dynamic programming graph problem
      - Implement Dijkstra shortest path
      - Analyze merge sort recurrence
      - Practice topological sort on DAGs
      - Derive minimum spanning tree proof
  - id: mental/compilers
    name: Compilers
    category: mental
    parent: null
    description: Parsing, intermediate representations, and code generation.
    outcome: I intend to build compilers.
    includes: []
    excludes: []
    examples:
      - Write a recursive descent parser
""",
        encoding="utf-8",
    )

    # 1. Weak rubric/overlap: task mentions graph + parser -> hits algorithms, expected compilers (weak rubric)
    rep_overlap = probe_task(
        "Implement graph traversal for parser",
        expected="mental/compilers",
        backends=["instant", "nonexistent_backend"],
        tree_ref=custom_tree,
        nlp_dir=tmp_path,
    )
    assert rep_overlap["backends"]["nonexistent_backend"]["available"] is False
    assert "KeyError" in rep_overlap["backends"]["nonexistent_backend"]["reason"]
    assert rep_overlap["diagnosis"]["verdict"] == "wrong"
    assert rep_overlap["diagnosis"]["failure_mode"] == "rubric_or_example_overlap"
    assert rep_overlap["diagnosis"]["suggested_board_kind"] == "rubric-overlap"

    # 2. Calibration/threshold: top-1 matches expected node (non-exact paraphrase), below high gate (0.99)
    old_gate = os.environ.get("ATMA_AUTOTAG_MIN_CONFIDENCE")
    os.environ["ATMA_AUTOTAG_MIN_CONFIDENCE"] = "0.99"
    try:
        rep_cal = probe_task(
            "Work through dynamic programming knapsack problems",
            expected="mental/algorithms",
            backends=["instant"],
            tree_ref=custom_tree,
            nlp_dir=tmp_path,
        )
    finally:
        if old_gate is None:
            os.environ.pop("ATMA_AUTOTAG_MIN_CONFIDENCE", None)
        else:
            os.environ["ATMA_AUTOTAG_MIN_CONFIDENCE"] = old_gate

    assert rep_cal["backends"]["instant"]["node_id"] == "mental/algorithms"
    assert rep_cal["backends"]["instant"]["auto"] is False
    assert rep_cal["diagnosis"]["verdict"] == "wrong"
    assert rep_cal["diagnosis"]["failure_mode"] == "calibration_or_threshold"
    assert rep_cal["diagnosis"]["suggested_owner_role"] == "soul-tree-trainer"


# ---------------------------------------------------------------------------
# Board facade unit tests (OMNI-51 frozen CLI contract + unmigrated handling)
# ---------------------------------------------------------------------------


def test_board_facade_commands_match_omni51_cli_contract(tmp_path):
    """Every Soul Tree board facade operation forwards the exact OMNI-51 flags."""
    fake_bin = tmp_path / "omni-board"
    seen: list[list[str]] = []

    def fake_runner(cmd, **kwargs):
        seen.append(list(cmd))
        sub = cmd[1]
        if sub in ("list", "next"):
            return _completed(cmd, 0, stdout=json.dumps([{"id": 77, "title": "Fix overlap", "status": "ready", "priority": 2, "domain": "soul-tree", "labels": ["triage"]}]))
        if sub == "show":
            return _completed(cmd, 0, stdout=json.dumps({"id": 77, "title": "Fix overlap", "status": "ready", "priority": 2, "events": []}))
        if sub == "add":
            return _completed(cmd, 0, stdout=json.dumps({"id": 78, "title": cmd[2], "status": "ready", "priority": 1, "domain": "soul-tree"}))
        if sub == "comment":
            return _completed(cmd, 0, stdout=json.dumps({"id": 77, "comment": cmd[3]}))
        return _completed(cmd, 0, stdout=json.dumps({"id": 77, "title": "Fix overlap", "status": "in_progress", "priority": 2}))

    cards = board_list(statuses=["ready"], labels=["triage"], mine=True, board_bin=fake_bin, runner=fake_runner)
    assert len(cards) == 1 and cards[0]["id"] == 77
    assert seen[-1] == [str(fake_bin), "list", "--domain", "soul-tree", "--status", "ready", "--label", "triage", "--mine", "--json"]
    assert "OMNI-77" in render_board_result("list", cards)

    nxt = board_next(labels=["missing-node"], board_bin=fake_bin, runner=fake_runner)
    assert nxt[0]["id"] == 77
    assert seen[-1] == [str(fake_bin), "next", "--domain", "soul-tree", "--label", "missing-node", "--json"]

    shown = board_show(77, board_bin=fake_bin, runner=fake_runner)
    assert shown["id"] == 77
    assert seen[-1] == [str(fake_bin), "show", "77", "--json"]

    added = board_add(
        "Add Literature branch",
        body="Details",
        priority=1,
        ready=True,
        kind="missing-node",
        labels=["wave-2"],
        metadata={"node_id": "mental/literature"},
        board_bin=fake_bin,
        runner=fake_runner,
    )
    assert added["id"] == 78
    add_argv = seen[-1]
    assert add_argv[:6] == [str(fake_bin), "add", "Add Literature branch", "--scope", "base", "--domain"]
    assert add_argv[6] == "soul-tree"
    assert "--priority" in add_argv and add_argv[add_argv.index("--priority") + 1] == "1"
    assert "--ready" in add_argv
    for lbl in (*KIND_TO_LABELS["missing-node"], "wave-2"):
        assert lbl in add_argv
    assert "--meta-json" in add_argv

    board_claim(77, branch="agent/antigravity/omni-77-soul-tree-lit", force=True, board_bin=fake_bin, runner=fake_runner)
    assert seen[-1] == [str(fake_bin), "claim", "77", "--branch", "agent/antigravity/omni-77-soul-tree-lit", "--force", "--json"]

    board_comment(77, "Verified probe", board_bin=fake_bin, runner=fake_runner)
    assert seen[-1] == [str(fake_bin), "comment", "77", "Verified probe", "--json"]

    board_move(77, "review", note="PR opened", board_bin=fake_bin, runner=fake_runner)
    assert seen[-1] == [str(fake_bin), "move", "77", "review", "--note", "PR opened", "--json"]

    board_release(77, note="handing off", board_bin=fake_bin, runner=fake_runner)
    assert seen[-1] == [str(fake_bin), "release", "77", "--note", "handing off", "--json"]


@pytest.mark.parametrize(
    "stderr_msg,expected_hint",
    [
        ("usage: omni board list\nomni: error: unrecognized arguments: --domain soul-tree", "OMNI-51"),
        ("omni board: column \"domain\" of relation \"cards\" does not exist; run `omni board migrate`", "004_domains_and_labels"),
        ("Traceback (most recent call last):\n  File 'x.py', line 1\nRuntimeError: db down", "db down"),
    ],
)
def test_board_facade_surfaces_clean_errors_for_unmigrated_board(tmp_path, stderr_msg, expected_hint):
    fake_bin = tmp_path / "omni-board"

    def failing_runner(cmd, **kwargs):
        return _completed(cmd, 2, stderr=stderr_msg)

    with pytest.raises(SoulTreeBoardError) as exc_info:
        board_list(board_bin=fake_bin, runner=failing_runner)

    msg = str(exc_info.value)
    assert "Traceback (most recent call last)" not in msg
    assert expected_hint in msg


# ---------------------------------------------------------------------------
# CLI end-to-end tests (`atma soul-tree probe|triage` and `atma soul-tree board`)
# ---------------------------------------------------------------------------


def test_cli_probe_and_triage_alias_and_board_subcommands(monkeypatch, tmp_path, capsys):
    """CLI `soul-tree probe`, `soul-tree triage`, and `soul-tree board` work end-to-end."""
    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    monkeypatch.delenv("ATMA_CLASSIFIER_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_TEST_NLP_DIR", raising=False)

    # 1. `atma soul-tree triage` alias emits valid JSON schema
    rc = cli_main(
        [
            "soul-tree",
            "triage",
            CRIME_AND_PUNISHMENT,
            "--expected",
            "mental/reading-and-research",
            "--backends",
            "instant,local",
            "--nlp-dir",
            str(tmp_path),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["task"]["title"] == CRIME_AND_PUNISHMENT
    assert set(payload["backends"]) == {"instant", "local"}
    assert payload["diagnosis"]["verdict"] in ("correct", "wrong")

    # 2. Mock executable `omni-board` script via OMNI_BOARD_BIN to test `atma soul-tree board` CLI
    fake_board = tmp_path / "fake-omni-board"
    fake_board.write_text(
        f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
sub = args[0]
if sub in ("list", "next"):
    print(json.dumps([{{"id": 101, "title": "Curate Literature", "status": "ready", "priority": 2, "domain": "soul-tree", "labels": ["triage", "missing-node"]}}]))
elif sub == "add":
    print(json.dumps({{"id": 102, "title": args[1], "status": "ready" if "--ready" in args else "backlog", "priority": 2, "domain": "soul-tree", "argv": args}}))
elif sub == "show":
    print(json.dumps({{"id": int(args[1]), "title": "Curate Literature", "status": "ready", "priority": 2, "events": []}}))
else:
    print(json.dumps({{"id": 101, "sub": sub, "argv": args}}))
""",
        encoding="utf-8",
    )
    fake_board.chmod(fake_board.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("OMNI_BOARD_BIN", str(fake_board))

    assert cli_main(["soul-tree", "board", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["id"] == 101

    assert cli_main(
        [
            "soul-tree",
            "board",
            "add",
            "Add Literature node",
            "--kind",
            "missing-node",
            "--ready",
            "--meta-json",
            '{"expected_target":"mental/literature"}',
            "--json",
        ]
    ) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["id"] == 102
    assert "--domain" in created["argv"] and "soul-tree" in created["argv"]
    assert "--label" in created["argv"] and "missing-node" in created["argv"]
    assert "--meta-json" in created["argv"]


def test_atma_bin_soul_tree_probe_live_subprocess():
    """Subprocess smoke test through `atma/bin/atma soul-tree probe ... --json` without DB."""
    env = os.environ.copy()
    env["ATMA_PYTHON"] = sys.executable
    env["ATMA_ONNX_PROVIDERS"] = "CPUExecutionProvider"
    env.pop("ATMA_DATABASE_URL", None)

    proc = subprocess.run(
        [
            str(ATMA_BIN),
            "soul-tree",
            "probe",
            CRIME_AND_PUNISHMENT,
            "--backends",
            "instant,local",
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    data = json.loads(proc.stdout)
    assert data["schema_version"] == 1
    assert data["tree"]["file"].endswith("omni_soul_tree.yaml")
    assert data["backends"]["instant"]["available"] is True
    assert data["backends"]["local"]["available"] is True
    assert data["diagnosis"]["verdict"] == "unverified"


def test_probe_suite_triages_failures_and_skips_passes(monkeypatch, tmp_path):
    """OMNI-62: probe_suite runs every case, files a card per failing case, and skips passes."""
    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    monkeypatch.delenv("ATMA_CLASSIFIER_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_NLP_DIR", raising=False)
    monkeypatch.delenv("ATMA_TEST_NLP_DIR", raising=False)

    recorded: list[list[str]] = []
    open_cards: list[dict[str, Any]] = []

    def fake_runner(cmd, **kwargs):
        recorded.append(list(cmd))
        if cmd[1] == "list":
            return _completed(cmd, 0, stdout=json.dumps(open_cards))
        if cmd[1] == "add":
            new_card = {
                "id": 901,
                "title": cmd[2],
                "status": "ready" if "--ready" in cmd else "backlog",
                "domain": "soul-tree",
                "priority": 2,
                "labels": ["triage"],
            }
            open_cards.append(new_card)
            return _completed(cmd, 0, stdout=json.dumps(new_card))
        raise AssertionError(f"unexpected board cmd {cmd}")

    benchmark = [
        {
            "id": "pass-hiragana",
            "title": "Practice hiragana",
            "description": "",
            "expected_category": "mental",
            "expected_path": ["Languages", "Japanese", "Hiragana"],
            "expect_abstain": False,
        },
        {
            "id": "fail-missing-node",
            "title": "Read a book",
            "description": "",
            "expected_category": "mental",
            "expected_path": ["Reading and Research", "Literature and Fiction"],
            "expect_abstain": False,
        },
    ]

    rollup = probe_suite(
        benchmark,
        backends="instant,local",
        create_card=True,
        ready=True,
        board_bin=tmp_path / "omni-board",
        board_runner=fake_runner,
    )

    assert rollup["total"] == 2
    assert rollup["passed"] == 1
    assert rollup["triaged"] == 1
    by_id = {c["id"]: c for c in rollup["cases"]}
    assert by_id["pass-hiragana"]["verdict"] == "correct"
    assert by_id["pass-hiragana"]["card_created"] is False
    assert by_id["fail-missing-node"]["verdict"] != "correct"
    assert by_id["fail-missing-node"]["card_created"] is True
    add_cmds = [c for c in recorded if c[1] == "add"]
    assert len(add_cmds) == 1
    assert "--domain" in add_cmds[0]
    assert add_cmds[0][add_cmds[0].index("--domain") + 1] == "soul-tree"
    assert rollup["mean_closeness"] == pytest.approx(0.5)
    assert rollup["by_rating"] == {"exact": 1, "missing_node": 1}
    assert by_id["pass-hiragana"]["granularity_bucket"] == "granular_l3"
    assert by_id["fail-missing-node"]["rating"] == "missing_node"
    assert "backend_agreement" in by_id["pass-hiragana"]


def test_rate_probe_case_covers_every_rating_and_bucket():
    """Verify every rating enum, closeness score, and granularity bucket in rate_probe_case."""
    from atma.soul_tree import load_tree
    from atma.soul_tree.probe import RATING_CLOSENESS_SCORES, _parse_expected_target, rate_probe_case

    tree = load_tree(DEFAULT_TREE_PATH)

    def _check(expected_raw, pred, exp_rating, exp_bucket):
        exp_info = _parse_expected_target(tree, expected_raw)
        got = rate_probe_case(tree, exp_info, pred)
        assert got["rating"] == exp_rating
        assert got["closeness_score"] == RATING_CLOSENESS_SCORES[exp_rating]
        assert got["granularity_bucket"] == exp_bucket

    # exact (L1, L2, L3, OOD abstain)
    _check("mental/reading-and-research", {"node_id": "mental/reading-and-research", "path": ["Reading and Research"], "category": "mental"}, "exact", "broad_l1")
    _check("physical/movement/hiking", {"node_id": "physical/movement/hiking", "path": ["Movement", "Hiking"], "category": "physical"}, "exact", "mid_l2")
    _check("mental/languages/japanese/hiragana", {"node_id": "mental/languages/japanese/hiragana", "path": ["Languages", "Japanese", "Hiragana"], "category": "mental"}, "exact", "granular_l3")
    _check("abstain", {"node_id": None, "path": [], "category": "unclassified", "auto": False, "gate": 0.65, "confidence": 0.0}, "exact", "ood_abstain")

    # too_coarse_parent (0.65) and too_granular_child (0.70)
    _check("mental/languages/japanese/hiragana", {"node_id": "mental/languages/japanese", "path": ["Languages", "Japanese"], "category": "mental"}, "too_coarse_parent", "granular_l3")
    _check("mental/languages/japanese", {"node_id": "mental/languages/japanese/hiragana", "path": ["Languages", "Japanese", "Hiragana"], "category": "mental"}, "too_granular_child", "mid_l2")

    # sibling_miss (0.40), same_root_miss (0.20), cross_root_miss (0.0)
    _check("mental/languages/japanese/hiragana", {"node_id": "mental/languages/japanese/katakana", "path": ["Languages", "Japanese", "Katakana"], "category": "mental"}, "sibling_miss", "granular_l3")
    _check("mental/languages/japanese/hiragana", {"node_id": "mental/music/piano", "path": ["Music", "Piano"], "category": "mental"}, "same_root_miss", "granular_l3")
    _check("mental/languages/japanese/hiragana", {"node_id": "physical/movement/hiking", "path": ["Movement", "Hiking"], "category": "physical"}, "cross_root_miss", "granular_l3")

    # false_abstain (0.0), false_positive_ood (0.0), missing_node (0.0), unlabeled (None)
    _check("mental/reading-and-research", {"node_id": None, "path": [], "category": "unclassified"}, "false_abstain", "broad_l1")
    _check("abstain", {"node_id": "mental/reading-and-research", "path": ["Reading and Research"], "category": "mental", "auto": True, "gate": 0.65, "confidence": 0.85}, "false_positive_ood", "ood_abstain")
    _check("mental/does-not-exist/sub", {"node_id": "mental/reading-and-research", "path": ["Reading and Research"], "category": "mental"}, "missing_node", "mid_l2")
    _check(None, {"node_id": "mental/reading-and-research", "path": ["Reading and Research"], "category": "mental"}, "unlabeled", "unlabeled")


def test_probe_suite_caches_tree_nlp_dir_and_classifiers_across_cases(monkeypatch, tmp_path):
    """probe_suite loads tree, resolves nlp_dir, and instantiates each classifier backend once."""
    from atma.soul_tree import probe as probe_mod
    from utils import classifiers

    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    monkeypatch.delenv("ATMA_CLASSIFIER_NLP_DIR", raising=False)

    load_tree_calls = 0
    real_load_tree = probe_mod.load_tree

    def counting_load_tree(*args, **kwargs):
        nonlocal load_tree_calls
        load_tree_calls += 1
        return real_load_tree(*args, **kwargs)

    nlp_calls = 0
    real_resolve_nlp = probe_mod._resolve_probe_nlp_dir

    def counting_resolve_nlp(*args, **kwargs):
        nonlocal nlp_calls
        nlp_calls += 1
        return real_resolve_nlp(*args, **kwargs)

    clf_calls = 0
    real_get_clf = classifiers.get_classifier

    def counting_get_clf(*args, **kwargs):
        nonlocal clf_calls
        clf_calls += 1
        return real_get_clf(*args, **kwargs)

    monkeypatch.setattr(probe_mod, "load_tree", counting_load_tree)
    monkeypatch.setattr(probe_mod, "_resolve_probe_nlp_dir", counting_resolve_nlp)
    monkeypatch.setattr(classifiers, "get_classifier", counting_get_clf)

    # Seed router sentinel to verify suite restores router caches cleanly at the end.
    router.reset()
    sentinel = ("suite-sentinel",)
    with router._lock:
        router._cache[sentinel] = ("keep-clf", "keep-tree")
        router._calibration_cache[sentinel] = "keep-cal"

    tasks = [
        {"id": "t1", "title": "Practice hiragana", "expected": "mental/languages/japanese/hiragana"},
        {"id": "t2", "title": "Practice katakana", "expected": "mental/languages/japanese/katakana"},
        {"id": "t3", "title": "Buy groceries tomorrow"},  # unlabeled ad-hoc UAT case
        {"id": "t4", "title": "Go for a 5k run", "expected": "physical/movement/running"},
    ]
    try:
        rollup = probe_suite(tasks, backends="instant,local", nlp_dir=None)
    finally:
        with router._lock:
            cache_after = dict(router._cache)
            cal_after = dict(router._calibration_cache)
        router.reset()

    assert load_tree_calls == 1
    assert nlp_calls == 1
    assert clf_calls == 1
    assert cache_after == {sentinel: ("keep-clf", "keep-tree")}
    assert cal_after == {sentinel: "keep-cal"}
    assert rollup["total"] == 4
    assert rollup["by_rating"]["unlabeled"] == 1
    assert "unlabeled" in rollup["by_granularity_bucket"]
    assert rollup["by_granularity_bucket"]["unlabeled"]["mean_closeness"] is None
    assert isinstance(rollup["mean_closeness"], float)

    md = probe_mod.render_probe_suite_report(rollup, fmt="markdown")
    assert "## Soul Tree Probe Suite Report" in md
    assert "### By Granularity Bucket" in md
    assert "### By Rating" in md
    assert "| ID | Title |" in md
    txt = probe_mod.render_probe_suite_report(rollup, fmt="text")
    assert "mean_closeness=" in txt
    assert "buckets:" in txt


def test_probe_suite_bucket_filters_before_probe_and_card_creation(monkeypatch, tmp_path):
    """Out-of-bucket failures are skipped before probe_task or board card creation."""
    from atma.soul_tree import probe as probe_mod

    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    monkeypatch.delenv("ATMA_CLASSIFIER_NLP_DIR", raising=False)

    probed_titles: list[str] = []
    real_probe_task = probe_mod.probe_task

    def spy_probe_task(title, *args, **kwargs):
        probed_titles.append(title)
        return real_probe_task(title, *args, **kwargs)

    monkeypatch.setattr(probe_mod, "probe_task", spy_probe_task)

    board_cmds: list[list[str]] = []
    open_cards: list[dict[str, Any]] = []

    def spy_board_runner(cmd, **kwargs):
        board_cmds.append(list(cmd))
        if cmd[1] == "list":
            return _completed(cmd, 0, stdout=json.dumps(open_cards))
        if cmd[1] == "add":
            card = {
                "id": 950 + len(open_cards),
                "title": cmd[2],
                "status": "ready" if "--ready" in cmd else "backlog",
                "domain": "soul-tree",
                "priority": 2,
                "labels": ["triage"],
            }
            open_cards.append(card)
            return _completed(cmd, 0, stdout=json.dumps(card))
        raise AssertionError(f"unexpected board cmd {cmd}")

    cases = [
        {
            "id": "out-of-bucket-broad",
            "title": "Read a book",
            "expected": "mental/missing-broad",
        },
        {
            "id": "in-bucket-pass",
            "title": "Practice hiragana",
            "expected": "mental/languages/japanese/hiragana",
        },
        {
            "id": "in-bucket-fail",
            "title": "Read a novel",
            "expected": "mental/languages/japanese/missing-leaf",
        },
    ]

    rollup = probe_suite(
        cases,
        backends="instant",
        bucket="granular_l3",
        create_card=True,
        board_bin=tmp_path / "omni-board",
        board_runner=spy_board_runner,
    )

    assert probed_titles == ["Practice hiragana", "Read a novel"]
    assert rollup["total"] == 2
    assert rollup["passed"] == 1
    assert rollup["triaged"] == 1
    add_cmds = [c for c in board_cmds if c[1] == "add"]
    assert len(add_cmds) == 1
    assert "missing-leaf" in add_cmds[0][2]


def test_bare_root_expected_target_rating_and_diagnosis(monkeypatch, tmp_path):
    """Bare root expected='mental' is treated as valid broad_l1 root-only expectation."""
    from atma.soul_tree import load_tree
    from atma.soul_tree.probe import _diagnose_probe, _parse_expected_target, rate_probe_case

    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    tree = load_tree(DEFAULT_TREE_PATH)

    exp_info = _parse_expected_target(tree, "mental")
    assert exp_info["root_only"] is True
    assert exp_info["exists"] is True
    assert exp_info["category"] == "mental"
    assert exp_info["node_id"] is None

    # 1. Match same root -> exact / 1.0 / broad_l1 / correct
    pred_match = {"node_id": "mental/languages/japanese/hiragana", "path": ["Languages", "Japanese", "Hiragana"], "category": "mental", "confidence": 1.0, "auto": True, "gate": 0.65}
    rated = rate_probe_case(tree, exp_info, pred_match)
    assert rated == {"rating": "exact", "closeness_score": 1.0, "granularity_bucket": "broad_l1"}
    diag = _diagnose_probe(
        title="Practice hiragana",
        description="",
        hint=None,
        tree=tree,
        backend_results={"instant": {"available": True, **pred_match}},
        expected_info=exp_info,
        matched_rubric=None,
        expected_rubric=None,
        lexical_neighbors=[],
    )
    assert diag["verdict"] == "correct"
    assert diag["failure_mode"] == "correct"

    # 2. Cross-root miss -> cross_root_miss / 0.0 / wrong
    pred_cross = {"node_id": "physical/movement/hiking", "path": ["Movement", "Hiking"], "category": "physical", "confidence": 0.9, "auto": True, "gate": 0.65}
    assert rate_probe_case(tree, exp_info, pred_cross) == {"rating": "cross_root_miss", "closeness_score": 0.0, "granularity_bucket": "broad_l1"}
    diag_cross = _diagnose_probe(
        title="Go hiking",
        description="",
        hint=None,
        tree=tree,
        backend_results={"instant": {"available": True, **pred_cross}},
        expected_info=exp_info,
        matched_rubric=None,
        expected_rubric=None,
        lexical_neighbors=[],
    )
    assert diag_cross["verdict"] == "wrong"
    assert diag_cross["failure_mode"] == "classifier_issue"

    # 3. Abstain -> false_abstain / 0.0 / wrong
    pred_abs = {"node_id": None, "path": [], "category": "unclassified", "confidence": 0.0, "auto": False, "gate": 0.65}
    assert rate_probe_case(tree, exp_info, pred_abs) == {"rating": "false_abstain", "closeness_score": 0.0, "granularity_bucket": "broad_l1"}
    diag_abs = _diagnose_probe(
        title="Hmm",
        description="",
        hint=None,
        tree=tree,
        backend_results={"instant": {"available": True, **pred_abs}},
        expected_info=exp_info,
        matched_rubric=None,
        expected_rubric=None,
        lexical_neighbors=[],
    )
    assert diag_abs["verdict"] == "wrong"
    assert diag_abs["failure_mode"] == "classifier_issue"

    # End-to-end via probe_task
    report = probe_task("Practice hiragana", expected="mental", backends=["instant"], nlp_dir=tmp_path)
    assert report["diagnosis"]["verdict"] == "correct"
    assert report["diagnosis"]["rating"] == "exact"
    assert report["diagnosis"]["granularity_bucket"] == "broad_l1"

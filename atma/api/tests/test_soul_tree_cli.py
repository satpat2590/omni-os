"""Unit, real Postgres, and CLI end-to-end tests for Atma's Soul Tree and CLI-first backend."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import psycopg2
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import build_parser, main as cli_main  # noqa: E402
from atma.soul_tree import (  # noqa: E402
    DEFAULT_TREE_PATH,
    SoulNode,
    SoulTree,
    add_node,
    audit_tree,
    diff_trees,
    load_tree,
    move_node,
    remove_node,
    rename_node,
    render_audit_report,
    render_text,
    save_tree,
    sync_to_db,
    validate_tree,
)

ATMA_BIN = REPO_ROOT / "atma" / "bin" / "atma"


def _run_atma_bin(args: list[str], *, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["ATMA_PYTHON"] = sys.executable
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [str(ATMA_BIN), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _query(url: str, sql: str, params=()):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Unit tests: canonical Soul Tree YAML, validation, mutations, diff, rendering
# ---------------------------------------------------------------------------


def test_canonical_soul_tree_loads_validates_and_covers_v2_structure():
    tree = load_tree(DEFAULT_TREE_PATH)
    assert tree.version == 2
    assert tree.name == "omni-soul-tree"
    assert tree.roots == ["physical", "mental", "financial", "social"]
    assert validate_tree(tree) == []
    assert len(tree.nodes) >= 137
    assert set(tree.root_descriptions) == set(tree.roots)

    node_ids = set(tree.node_map())

    # Zero financial/ventures nodes and zero eliminated L4 degenerate chains.
    assert not any("ventures" in nid for nid in node_ids)
    assert "mental/languages/japanese/kanji/radicals" not in node_ids
    assert "mental/computer-science/systems/linux/shell-scripting" not in node_ids
    assert "physical/strength-training/mobility" not in node_ids
    assert "physical/movement/stretching" not in node_ids

    # Key v2 subtrees exist (including Mathematics, refined CS, unified mobility, financial, social).
    expected_ids = {
        "mental/mathematics",
        "mental/mathematics/arithmetic-and-number-sense",
        "mental/mathematics/algebra",
        "mental/mathematics/geometry-and-trigonometry",
        "mental/mathematics/calculus",
        "mental/mathematics/linear-algebra",
        "mental/mathematics/probability-and-statistics",
        "mental/mathematics/discrete-mathematics",
        "mental/chemistry",
        "mental/chemistry/general-chemistry",
        "mental/chemistry/organic-chemistry",
        "mental/chemistry/physical-chemistry",
        "mental/chemistry/biochemistry",
        "mental/earth-and-astronomy",
        "mental/earth-and-astronomy/geology-and-earth-science",
        "mental/earth-and-astronomy/astronomy-and-astrophysics",
        "mental/earth-and-astronomy/climate-and-atmospheric-science",
        "mental/science/physics/classical-mechanics",
        "mental/science/physics/electromagnetism",
        "mental/science/physics/thermodynamics-and-optics",
        "mental/science/physics/quantum-and-modern-physics",
        "mental/science/biology-and-neuroscience/cell-and-molecular-biology",
        "mental/science/biology-and-neuroscience/genetics-and-evolution",
        "mental/science/biology-and-neuroscience/anatomy-and-physiology",
        "mental/science/biology-and-neuroscience/neuroscience",
        "mental/science/economics-and-decision-science/microeconomics",
        "mental/science/economics-and-decision-science/macroeconomics",
        "mental/science/economics-and-decision-science/behavioral-and-decision-science",
        "mental/science/economics-and-decision-science/econometrics",
        "mental/computer-science/cybersecurity-and-cryptography",
        "mental/computer-science/distributed-systems",
        "mental/computer-science/systems-programming",
        "mental/computer-science/data-science-and-analytics",
        "mental/computer-science/hardware-and-electronics",
        "physical/strength-training/pulling-and-back",
        "physical/strength-training/core-and-calisthenics",
        "mental/languages/japanese/hiragana",
        "mental/languages/japanese/katakana",
        "mental/languages/japanese/kanji",
        "mental/languages/japanese/grammar",
        "mental/languages/japanese/listening",
        "mental/computer-science/systems/linux",
        "mental/computer-science/systems/networking",
        "mental/computer-science/systems/storage",
        "mental/computer-science/systems/concurrency",
        "mental/computer-science/software-engineering/architecture",
        "mental/computer-science/software-engineering/backend-and-apis",
        "mental/computer-science/software-engineering/frontend-and-ui",
        "mental/computer-science/software-engineering/debugging-and-testing",
        "mental/computer-science/software-engineering/devops-and-tooling",
        "mental/computer-science/software-engineering/data-and-ml-systems",
        "physical/strength-training/deadlifts",
        "physical/strength-training/squats",
        "physical/strength-training/bench-press",
        "physical/strength-training/push-ups",
        "physical/movement/mobility-and-stretching",
        "physical/sleep-and-recovery/sleep-hygiene",
        "physical/preventive-health/medical-and-dental",
        "financial/bills-and-obligations",
        "financial/budgeting-and-cashflow",
        "financial/saving-and-emergency-fund",
        "financial/investing/equities-and-index-funds",
        "financial/investing/retirement-accounts",
        "financial/taxes-and-compliance",
        "financial/income-and-career/career-and-interviews",
        "financial/debt-and-credit/debt-payoff",
        "social/family",
        "social/friendships",
        "social/romantic-and-partner",
        "social/community-and-volunteering/volunteering-and-service",
        "social/professional-network/events-and-meetups",
        "social/communication-and-mentorship/public-speaking",
    }
    assert expected_ids.issubset(node_ids)

    # Every node has contrastive rubrics and >= 5 examples, max depth <= 3.
    for node in tree.nodes:
        assert len(node.id.split("/")) - 1 <= 3
        assert len(node.examples) >= 5
        assert len(node.includes) >= 1
        assert len(node.excludes) >= 1

    # "Go to the gym" / "Going to the gym" duplicate removed from movement.
    movement = tree.get("physical/movement")
    assert movement is not None
    assert all("gym" not in ex.lower() for ex in movement.examples)


def test_validate_rejects_bad_version_roots_and_categories():
    bad = SoulTree(
        version=99,
        name="",
        roots=["physical", "bogus", "physical"],
        nodes=[
            SoulNode(
                id="mental/languages",
                name="Languages",
                category="mental",
                parent=None,
                description="Desc",
                outcome="Outcome",
            )
        ],
    )
    errors = validate_tree(bad)
    assert any("version" in e.lower() for e in errors)
    assert any("name" in e.lower() for e in errors)
    assert any("bogus" in e for e in errors)
    assert any("duplicate root" in e.lower() for e in errors)
    assert any("not in declared roots" in e.lower() for e in errors)


def test_schema_v1_and_v2_backwards_compatibility(tmp_path):
    v1_path = tmp_path / "v1.yaml"
    v1_path.write_text(
        "version: 1\n"
        "name: legacy-tree\n"
        "roots: [mental]\n"
        "nodes:\n"
        "  - id: mental/writing\n"
        "    name: Writing\n"
        "    category: mental\n"
        "    parent: null\n"
        "    description: Writing practice.\n"
        "    outcome: I intend to write.\n"
        "    examples:\n"
        "      - Write an essay\n"
        "    governance: null\n",
        encoding="utf-8",
    )
    v1 = load_tree(v1_path)
    assert v1.version == 1
    assert v1.root_descriptions == {}
    assert v1.nodes[0].includes == []
    assert v1.nodes[0].excludes == []
    assert validate_tree(v1) == []

    v2_path = tmp_path / "v2.yaml"
    v2_tree = SoulTree(
        version=2,
        name="modern-tree",
        roots=["mental"],
        root_descriptions={"mental": {"description": "Mental skills.", "outcome": "I intend to learn."}},
        nodes=[
            SoulNode(
                id="mental/algebra",
                name="Algebra",
                category="mental",
                parent=None,
                description="Equations and polynomials.",
                outcome="I intend to solve algebra.",
                includes=["Quadratic equations"],
                excludes=["Calculus integrals"],
                examples=["Solve quadratic equations"],
            )
        ],
    )
    assert validate_tree(v2_tree) == []
    save_tree(v2_tree, v2_path)
    reloaded = load_tree(v2_path)
    assert reloaded.version == 2
    assert reloaded.root_descriptions["mental"]["description"] == "Mental skills."
    assert reloaded.nodes[0].includes == ["Quadratic equations"]
    assert reloaded.nodes[0].excludes == ["Calculus integrals"]

    # Bad root_descriptions / empty includes item rejected
    bad_v2 = reloaded.copy()
    bad_v2.root_descriptions["bogus"] = "Not a root"
    bad_v2.nodes[0].includes = [""]
    errs = validate_tree(bad_v2)
    assert any("root_descriptions" in e for e in errs)
    assert any("includes" in e for e in errs)


def test_validate_rejects_cycles_and_self_parent():
    cycle_tree = SoulTree(
        version=1,
        name="cycle-test",
        roots=["mental"],
        nodes=[
            SoulNode(
                id="mental/a",
                name="A",
                category="mental",
                parent="mental/b",
                description="A desc",
                outcome="A outcome",
            ),
            SoulNode(
                id="mental/b",
                name="B",
                category="mental",
                parent="mental/a",
                description="B desc",
                outcome="B outcome",
            ),
            SoulNode(
                id="mental/self",
                name="Self",
                category="mental",
                parent="mental/self",
                description="Self desc",
                outcome="Self outcome",
            ),
        ],
    )
    errors = validate_tree(cycle_tree)
    assert any("cycle" in e.lower() for e in errors)
    assert any("own parent" in e.lower() for e in errors)


def test_validate_rejects_duplicate_siblings_bad_slugs_cross_category_and_empty_fields():
    bad_tree = SoulTree(
        version=1,
        name="bad-test",
        roots=["mental", "physical"],
        nodes=[
            SoulNode(
                id="mental/langs",
                name="Languages",
                category="mental",
                parent=None,
                description="Desc",
                outcome="Outcome",
            ),
            SoulNode(
                id="mental/languages",
                name="languages",  # case-insensitive sibling collision
                category="mental",
                parent=None,
                description="",
                outcome="",
            ),
            SoulNode(
                id="physical/Bad_Slug",
                name="Bad",
                category="physical",
                parent="mental/langs",  # cross-category parent
                description="Desc",
                outcome="Outcome",
            ),
            SoulNode(
                id="mental/orphan",
                name="Orphan",
                category="mental",
                parent="mental/does-not-exist",
                description="Desc",
                outcome="Outcome",
            ),
        ],
    )
    errors = validate_tree(bad_tree)
    assert any("duplicate sibling" in e.lower() for e in errors)
    assert any("description" in e.lower() for e in errors)
    assert any("outcome" in e.lower() for e in errors)
    assert any("invalid slug" in e.lower() for e in errors)
    assert any("cannot have parent" in e.lower() for e in errors)
    assert any("missing parent" in e.lower() for e in errors)


def test_add_move_rename_remove_and_error_guards():
    tree = load_tree(DEFAULT_TREE_PATH)

    # Add a branch and child
    branch = add_node(
        tree,
        name="Pitch Accent",
        category="mental",
        parent="mental/languages/japanese",
        description="Pitch accent contours in spoken Japanese.",
        outcome="I intend to practice Japanese pitch accent.",
        examples=["Practice Japanese pitch accent"],
    )
    assert branch.id == "mental/languages/japanese/pitch-accent"
    child = add_node(
        tree,
        name="Minimal Pairs",
        category="mental",
        parent=branch.id,
        description="Listening drills for Japanese pitch minimal pairs.",
        outcome="I intend to drill Japanese pitch minimal pairs.",
        examples=["Drill pitch minimal pairs"],
    )
    assert child.id == "mental/languages/japanese/pitch-accent/minimal-pairs"
    assert validate_tree(tree) == []

    # Duplicate sibling rejected
    with pytest.raises(ValueError, match="already exists"):
        add_node(
            tree,
            name="pitch accent",
            category="mental",
            parent="mental/languages/japanese",
            description="Dup",
            outcome="Dup",
        )

    # Cross-category move rejected
    with pytest.raises(ValueError, match="category"):
        move_node(tree, branch.id, "physical/movement")

    # Cycle move (under self or descendant) rejected
    with pytest.raises(ValueError, match="itself"):
        move_node(tree, branch.id, branch.id)
    with pytest.raises(ValueError, match="descendant"):
        move_node(tree, branch.id, child.id)

    # Move branch + child under listening -> rewrites both IDs cleanly
    moved = move_node(tree, branch.id, "mental/languages/japanese/listening")
    new_branch_id = "mental/languages/japanese/listening/pitch-accent"
    new_child_id = f"{new_branch_id}/minimal-pairs"
    assert moved.get(branch.id) is None
    assert moved.get(new_branch_id) is not None
    assert moved.get(new_child_id) is not None
    assert moved.get(new_child_id).parent == new_branch_id
    assert validate_tree(moved) == []

    # Rename branch -> rewrites branch + child IDs
    renamed = rename_node(moved, new_branch_id, "Prosody")
    renamed_branch_id = "mental/languages/japanese/listening/prosody"
    renamed_child_id = f"{renamed_branch_id}/minimal-pairs"
    assert renamed.get(renamed_branch_id).name == "Prosody"
    assert renamed.get(renamed_child_id).parent == renamed_branch_id
    assert validate_tree(renamed) == []

    # Remove refuses non-empty parent unless recursive=True
    with pytest.raises(ValueError, match="recursive=True"):
        remove_node(renamed, renamed_branch_id)

    # Remove leaf succeeds without recursive
    leaf_removed = remove_node(renamed, renamed_child_id)
    assert leaf_removed.get(renamed_child_id) is None
    assert leaf_removed.get(renamed_branch_id) is not None

    # Recursive remove drops whole subtree
    subtree_removed = remove_node(renamed, renamed_branch_id, recursive=True)
    assert subtree_removed.get(renamed_branch_id) is None
    assert subtree_removed.get(renamed_child_id) is None
    assert validate_tree(subtree_removed) == []


def test_diff_trees_detects_added_removed_moved_and_modified():
    old_tree = load_tree(DEFAULT_TREE_PATH)
    new_tree = old_tree.copy()

    # Add a node
    add_node(
        new_tree,
        name="Letter Journaling",
        category="mental",
        parent="mental/writing",
        description="Handwriting and brush calligraphy practice.",
        outcome="I intend to practice calligraphy.",
        examples=["Practice calligraphy"],
    )
    # Remove a leaf
    new_tree = remove_node(new_tree, "social/family/co-parenting-coordination")
    # Move a leaf under another parent in the same category
    new_tree = move_node(new_tree, "mental/languages/japanese/grammar", "mental/languages")
    # Modify a node's description and includes rubric
    piano = new_tree.get("mental/music/djing-and-live-electronic-sets")
    assert piano is not None
    piano.description = "Updated piano practice description."
    piano.includes.append("Jazz chord voicings")

    diff = diff_trees(old_tree, new_tree)
    assert [n["id"] for n in diff["added"]] == ["mental/writing/letter-journaling"]
    assert [n["id"] for n in diff["removed"]] == ["social/family/co-parenting-coordination"]
    assert any(
        m["old_id"] == "mental/languages/japanese/grammar" and m["new_id"] == "mental/languages/grammar"
        for m in diff["moved"]
    )
    assert any(
        m["id"] == "mental/music/djing-and-live-electronic-sets" and "description" in m["changes"] and "includes" in m["changes"]
        for m in diff["modified"]
    )
    # Moving grammar also rewrites governance.prerequisites on japanese, reading, and writing.
    gov_rewritten = {
        m["id"] for m in diff["modified"] if set(m["changes"]) == {"governance"}
    }
    assert gov_rewritten == {
        "mental/languages/japanese",
        "mental/languages/japanese/reading",
        "mental/languages/japanese/writing",
    }
    assert diff["summary"] == {"added": 1, "removed": 1, "moved": 1, "modified": 4}


def test_save_tree_deterministic_yaml_roundtrip(tmp_path):
    tree = load_tree(DEFAULT_TREE_PATH)
    shuffled = tree.copy()
    shuffled.nodes = list(reversed(shuffled.nodes))

    # Single-file deterministic round-trip
    single_a = tmp_path / "single_a.yaml"
    single_b = tmp_path / "single_b.yaml"
    save_tree(tree, single_a, sharded=False)
    save_tree(shuffled, single_b, sharded=False)
    single_text = single_a.read_text(encoding="utf-8")
    assert single_text == single_b.read_text(encoding="utf-8")
    assert "Practice ひらがな" in single_text  # UTF-8 preserved cleanly

    # Sharded deterministic round-trip matches the checked-in index and every shard byte-for-byte
    path_a = tmp_path / "a" / "omni_soul_tree.yaml"
    path_b = tmp_path / "b" / "omni_soul_tree.yaml"
    save_tree(tree, path_a, sharded=True)
    save_tree(shuffled, path_b, sharded=True)

    text_a = path_a.read_text(encoding="utf-8")
    text_b = path_b.read_text(encoding="utf-8")
    assert text_a == text_b
    assert text_a == DEFAULT_TREE_PATH.read_text(encoding="utf-8")
    for shard_file in sorted((DEFAULT_TREE_PATH.parent / "tree").rglob("*.yaml")):
        rel = shard_file.relative_to(DEFAULT_TREE_PATH.parent)
        assert (tmp_path / "a" / rel).read_text(encoding="utf-8") == shard_file.read_text(encoding="utf-8")

    reloaded = load_tree(path_a)
    assert validate_tree(reloaded) == []
    assert reloaded.to_dict() == tree.to_dict()


def test_render_text_full_and_filtered():
    tree = load_tree(DEFAULT_TREE_PATH)
    rendered_all = render_text(tree)
    assert "omni-soul-tree (v2" in rendered_all
    assert "Hiragana [mental/languages/japanese/hiragana]" in rendered_all
    assert "Deadlifts [physical/strength-training/deadlifts]" in rendered_all

    rendered_fin = render_text(tree, category="financial")
    assert "Taxes and Compliance [financial/taxes-and-compliance]" in rendered_fin
    assert "Hiragana" not in rendered_fin

    with pytest.raises(ValueError, match="Unknown category"):
        render_text(tree, category="nonexistent")


def test_audit_tree_passes_strict_on_canonical_v2():
    tree = load_tree(DEFAULT_TREE_PATH)
    report = audit_tree(tree)
    assert report["passed"] is True
    assert report["strict_passed"] is True, f"Audit findings: {report['errors']} {report['warnings']}"
    assert report["error_count"] == 0
    assert report["warning_count"] == 0
    s = report["summary"]
    assert s["max_depth"] <= 3
    assert s["examples_min"] >= 5
    assert s["rubric_coverage"] == {
        "root_descriptions_pct": 100.0,
        "includes_pct": 100.0,
        "excludes_pct": 100.0,
    }
    text = render_audit_report(report, strict=True)
    assert "PASS (strict)" in text
    assert "Root balance:" in text


def test_audit_root_balance_is_report_only():
    """A root outside the share band is an info note and never fails --strict."""
    tree = load_tree(DEFAULT_TREE_PATH)
    shares = {root: info["share_pct"] for root, info in audit_tree(tree)["summary"]["root_balance"].items()}
    top, bottom = max(shares, key=shares.get), min(shares, key=shares.get)

    report = audit_tree(
        tree,
        max_root_share_pct=shares[top] - 1.0,
        min_root_share_pct=shares[bottom] + 1.0,
    )
    assert report["strict_passed"] is True
    assert report["warning_count"] == 0
    notes = {(n["code"], n["node_id"]) for n in report["notes"]}
    assert ("root_overrepresented", top) in notes
    assert ("root_underrepresented", bottom) in notes
    assert report["note_count"] == len(report["notes"])
    assert all(n["severity"] == "info" for n in report["notes"])

    text = render_audit_report(report, strict=True)
    assert "PASS (strict)" in text
    assert "[NOTE:root_overrepresented]" in text
    assert "[NOTE:root_underrepresented]" in text


def test_cli_audit_strict_exits_zero_when_only_root_balance_notes(tmp_path):
    """CI and the stop gate rely on the exit code: root-share notes must not fail --strict."""
    tree = load_tree(DEFAULT_TREE_PATH)
    lopsided = tree.copy()
    lopsided.nodes = [n for n in lopsided.nodes if n.category != "physical"]
    path = tmp_path / "lopsided.yaml"
    save_tree(lopsided, path)

    res = _run_atma_bin(["soul-tree", "audit", "--strict", "--file", str(path), "--json"])
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["strict_passed"] is True
    assert payload["warning_count"] == 0
    codes = {(n["code"], n["node_id"]) for n in payload["notes"]}
    assert ("root_underrepresented", "physical") in codes
    assert ("root_overrepresented", "mental") in codes


def test_audit_tree_detects_depth_chains_duplicates_rubrics_and_overlaps():
    bad_tree = SoulTree(
        version=2,
        name="audit-bad",
        roots=["physical", "mental"],
        root_descriptions={"physical": "Physical body."},  # missing mental
        nodes=[
            SoulNode(
                id="physical/a",
                name="A",
                category="physical",
                parent=None,
                description="Heavy lifting gym workout training.",
                outcome="I intend to lift weights at the gym.",
                includes=["Barbell lifting"],
                excludes=[],  # missing excludes
                examples=[
                    "Go to the gym",
                    "Going to the gym",  # near-duplicate
                    "Lift weights",
                ],  # too few (< 5)
            ),
            SoulNode(
                id="physical/a/b",
                name="B",
                category="physical",
                parent="physical/a",  # 1-child chain on physical/a
                description="Level two child.",
                outcome="I intend level two.",
                includes=["Item"],
                excludes=["Other"],
                examples=["Alpha one", "Beta two", "Gamma three", "Delta four", "Epsilon five"],
            ),
            SoulNode(
                id="physical/a/b/c",
                name="C",
                category="physical",
                parent="physical/a/b",  # 1-child chain on physical/a/b
                description="Level three child.",
                outcome="I intend level three.",
                includes=["Item"],
                excludes=["Other"],
                examples=["Zeta one", "Eta two", "Theta three", "Iota four", "Kappa five"],
            ),
            SoulNode(
                id="physical/a/b/c/d",
                name="D",
                category="physical",
                parent="physical/a/b/c",  # depth 4 exceeds max_depth=3
                description="Level four degenerate leaf.",
                outcome="I intend level four.",
                includes=[],  # missing includes
                excludes=["Other"],
                examples=["Lambda one", "Mu two", "Nu three", "Xi four", "Lift weights"],  # cross-node dup
            ),
            SoulNode(
                id="mental/sib1",
                name="Alpha Systems",
                category="mental",
                parent=None,
                description="Distributed consensus protocols and raft replication systems.",
                outcome="I intend to study distributed consensus protocols.",
                includes=["Raft consensus and Paxos replication"],
                excludes=["UI styling"],
                examples=[
                    "Read raft consensus paper",
                    "Trace paxos replication logs",
                    "Study distributed consensus quorum",
                    "Analyze leader election failover",
                    "Implement consensus heartbeat timer",
                ],
            ),
            SoulNode(
                id="mental/sib2",
                name="Beta Systems",
                category="mental",
                parent=None,
                description="Distributed consensus protocols and raft replication systems.",
                outcome="I intend to study distributed consensus protocols.",
                includes=["Raft consensus and Paxos replication"],
                excludes=["UI styling"],
                examples=[
                    "Review raft consensus notes",
                    "Inspect paxos replication safety",
                    "Compare distributed consensus quorums",
                    "Debug leader election timeout",
                    "Test consensus heartbeat messages",
                ],
            ),
        ],
    )
    report = audit_tree(bad_tree)
    err_codes = {e["code"] for e in report["errors"]}
    warn_codes = {w["code"] for w in report["warnings"]}
    assert report["passed"] is False
    assert "max_depth_exceeded" in err_codes
    assert "single_child_chain" in err_codes
    assert "too_few_examples" in err_codes
    assert "near_duplicate_example" in err_codes
    assert "duplicate_example_cross_node" in err_codes
    assert "missing_root_description" in err_codes
    assert "missing_includes" in err_codes
    assert "missing_excludes" in err_codes
    assert "sibling_lexical_overlap" in warn_codes


def test_cli_soul_tree_audit_command_and_alias(tmp_path):
    res = _run_atma_bin(["soul-tree", "audit", "--strict", "--json"])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["passed"] is True
    assert payload["strict_passed"] is True
    assert payload["error_count"] == 0
    assert payload["warning_count"] == 0

    res_tree = _run_atma_bin(["tree", "audit", "--strict"])
    assert res_tree.returncode == 0, res_tree.stderr
    assert "PASS (strict)" in res_tree.stdout

    # Bad tree fails with exit code 1
    bad_file = tmp_path / "bad_audit.yaml"
    bad_file.write_text(
        "version: 2\nname: bad\nroots: [mental]\nnodes:\n"
        "  - id: mental/x\n    name: X\n    category: mental\n    parent: null\n"
        "    description: Desc\n    outcome: Out\n    examples: [Only one]\n",
        encoding="utf-8",
    )
    bad_res = _run_atma_bin(["soul-tree", "audit", "--strict", "--file", str(bad_file), "--json"])
    assert bad_res.returncode == 1
    bad_payload = json.loads(bad_res.stdout)
    assert bad_payload["passed"] is False
    assert bad_payload["error_count"] >= 1


# ---------------------------------------------------------------------------
# Real Postgres integration tests: sync_to_db & decoupling from tasks
# ---------------------------------------------------------------------------


def test_sync_to_db_idempotent_and_decoupled_from_tasks(atma_db, clean_db, tmp_path):
    tree = load_tree(DEFAULT_TREE_PATH)

    # Pre-seed one auto_created=true tag to verify promotion without duplication.
    clean_db.query(
        "INSERT INTO public.tags (name, category, parent_tag_id, auto_created) "
        "VALUES ('Languages', 'mental', NULL, true)"
    )

    # 1. Dry run must not insert or update any rows.
    dry = sync_to_db(tree, atma_db, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["updated_count"] == 1
    assert dry["created_count"] == len(tree.nodes) - 1
    assert _query(atma_db, "SELECT count(*) FROM public.tags")[0][0] == 1
    assert _query(atma_db, "SELECT auto_created FROM public.tags WHERE name = 'Languages'")[0][0] is True

    # 2. Real sync creates missing nodes with auto_created=false and promotes existing.
    first = sync_to_db(tree, atma_db, dry_run=False)
    assert first["dry_run"] is False
    assert first["updated_count"] == 1
    assert first["created_count"] == len(tree.nodes) - 1
    assert _query(atma_db, "SELECT count(*) FROM public.tags")[0][0] == len(tree.nodes)
    assert _query(atma_db, "SELECT count(*) FROM public.tags WHERE auto_created = true")[0][0] == 0

    # Verify nested parent chain in Postgres matches Soul Tree.
    jp_id = first["tag_ids"]["mental/languages/japanese"]
    hiragana_id = first["tag_ids"]["mental/languages/japanese/hiragana"]
    parent_in_db = _query(atma_db, "SELECT parent_tag_id FROM public.tags WHERE id = %s", (hiragana_id,))[0][0]
    assert parent_in_db == jp_id

    # 3. Second sync is a complete no-op (idempotent).
    second = sync_to_db(tree, atma_db, dry_run=False)
    assert second["created_count"] == 0
    assert second["updated_count"] == 0
    assert second["unchanged_count"] == len(tree.nodes)

    # 4. Create a user task + tag association + completion, then swap to a modified Soul Tree.
    task_id = _query(
        atma_db,
        "INSERT INTO public.tasks (title, category, priority, assigned_to, created_by) "
        "VALUES ('Practice hiragana', 'mental', 3, 1, 1) RETURNING id",
    )[0][0]
    _query(
        atma_db,
        "INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s, %s)",
        (task_id, hiragana_id),
    )
    _query(
        atma_db,
        "INSERT INTO public.task_completions (task_id, completion_quality, notes, points) "
        "VALUES (%s, 4, 'Great drill', 36)",
        (task_id,),
    )

    # Swap to a different tree: removes Hiragana from YAML and adds a brand-new node.
    swapped = remove_node(tree, "mental/languages/japanese/hiragana")
    add_node(
        swapped,
        name="Chess",
        category="mental",
        parent=None,
        description="Tactics, endgames, and chess study.",
        outcome="I intend to study or play chess.",
        examples=["Practice chess tactics"],
    )
    swapped.name = "custom-soul-tree"
    swapped_path = tmp_path / "custom.yaml"
    save_tree(swapped, swapped_path)

    swap_res = sync_to_db(load_tree(swapped_path), atma_db, dry_run=False)
    assert swap_res["created_count"] == 1
    assert swap_res["created"][0]["node_id"] == "mental/chess"

    # Existing user tasks, task_tags, and completions remain 100% untouched!
    assert _query(atma_db, "SELECT title FROM public.tasks WHERE id = %s", (task_id,)) == [("Practice hiragana",)]
    assert _query(atma_db, "SELECT tag_id FROM public.task_tags WHERE task_id = %s", (task_id,)) == [(hiragana_id,)]
    assert _query(atma_db, "SELECT notes, points FROM public.task_completions WHERE task_id = %s", (task_id,)) == [
        ("Great drill", 36)
    ]


# ---------------------------------------------------------------------------
# CLI end-to-end tests: `atma/bin/atma tree ...` and `atma/bin/atma task ...`
# ---------------------------------------------------------------------------


def test_cli_tree_end_to_end_via_wrapper_and_json(atma_db, clean_db, tmp_path):
    # `atma tree show --json`
    res = _run_atma_bin(["tree", "show", "--category", "mental", "--json"])
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert data["roots"] == ["mental"]
    assert all(n["category"] == "mental" for n in data["nodes"])

    # `atma tree validate --json`
    res = _run_atma_bin(["tree", "validate", "--json"])
    assert res.returncode == 0, res.stderr
    val = json.loads(res.stdout)
    assert val["valid"] is True
    assert val["errors"] == []

    # Mutate a temp copy via CLI: add -> move -> rename -> diff -> remove
    custom_file = tmp_path / "work_tree.yaml"
    save_tree(load_tree(DEFAULT_TREE_PATH), custom_file)

    res = _run_atma_bin(
        [
            "tree",
            "add",
            "Pitch Accent",
            "--category",
            "mental",
            "--parent",
            "mental/languages/japanese",
            "--description",
            "Japanese pitch accent drills.",
            "--outcome",
            "I intend to practice Japanese pitch accent.",
            "--example",
            "Practice pitch accent",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 0, res.stderr
    added = json.loads(res.stdout)
    assert added["node"]["id"] == "mental/languages/japanese/pitch-accent"

    res = _run_atma_bin(
        [
            "tree",
            "move",
            "mental/languages/japanese/pitch-accent",
            "--parent",
            "mental/languages/japanese/listening",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 0, res.stderr
    moved = json.loads(res.stdout)
    assert moved["moved"][0]["new_id"] == "mental/languages/japanese/listening/pitch-accent"

    res = _run_atma_bin(
        [
            "tree",
            "rename",
            "mental/languages/japanese/listening/pitch-accent",
            "--name",
            "Pronunciation",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 0, res.stderr
    renamed = json.loads(res.stdout)
    assert renamed["new_id"] == "mental/languages/japanese/listening/pronunciation"

    # Diff canonical tree vs modified copy
    res = _run_atma_bin(["tree", "diff", str(custom_file), "--json"])
    assert res.returncode == 0, res.stderr
    diff = json.loads(res.stdout)
    assert [n["id"] for n in diff["added"]] == ["mental/languages/japanese/listening/pronunciation"]

    # Move back to top-level under root category (`--parent root`) and verify
    res = _run_atma_bin(
        [
            "tree",
            "move",
            "mental/languages/japanese/listening/pronunciation",
            "--parent",
            "root",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["moved"][0]["new_id"] == "mental/pronunciation"

    # Move back under listening before testing non-recursive vs recursive remove
    res = _run_atma_bin(
        [
            "tree",
            "move",
            "mental/pronunciation",
            "--parent",
            "mental/languages/japanese/listening",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 0, res.stderr

    # Non-recursive remove of parent fails cleanly; recursive succeeds
    res = _run_atma_bin(
        [
            "tree",
            "remove",
            "mental/languages/japanese/listening",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 1
    assert "recursive=True" in json.loads(res.stdout)["error"]

    res = _run_atma_bin(
        [
            "tree",
            "remove",
            "mental/languages/japanese/listening",
            "--recursive",
            "--file",
            str(custom_file),
            "--json",
        ]
    )
    assert res.returncode == 0, res.stderr
    removed = json.loads(res.stdout)
    assert "mental/languages/japanese/listening/pronunciation" in removed["removed"]

    # `atma tree sync --dry-run --json` and real sync against throwaway Postgres
    env_db = {"ATMA_DATABASE_URL": atma_db}
    res = _run_atma_bin(["tree", "sync", "--dry-run", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    dry = json.loads(res.stdout)
    assert dry["dry_run"] is True
    assert dry["created_count"] > 0

    res = _run_atma_bin(["tree", "sync", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    synced = json.loads(res.stdout)
    assert synced["dry_run"] is False
    assert synced["created_count"] == dry["created_count"]


def test_cli_task_lifecycle_end_to_end(atma_db, clean_db):
    env_db = {"ATMA_DATABASE_URL": atma_db, "ATMA_OWNER_ID": "1"}

    # 1. `atma task add` (catalog exact match -> classified into mental + Piano tag)
    res = _run_atma_bin(
        ["task", "add", "Practice piano", "--priority", "4", "--json"],
        env_extra=env_db,
    )
    assert res.returncode == 0, res.stderr
    t1 = json.loads(res.stdout)
    assert t1["title"] == "Practice piano"
    assert t1["category"] == "mental"
    assert t1["priority"] == 4
    assert t1["assigned_to"] == 1
    assert t1["classification"]["method"] == "catalog"

    # Add a second task in physical
    res = _run_atma_bin(
        ["task", "add", "Do deadlifts", "--description", "3x5 heavy", "--category", "physical", "--json"],
        env_extra=env_db,
    )
    assert res.returncode == 0, res.stderr
    t2 = json.loads(res.stdout)
    assert t2["category"] == "physical"

    # 2. `atma task list` (all active + category filter)
    res = _run_atma_bin(["task", "list", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    listed = json.loads(res.stdout)
    assert [t["id"] for t in listed] == [t1["id"], t2["id"]]
    assert any(tag["name"] == "Piano" for tag in listed[0]["tags"])

    res = _run_atma_bin(["task", "list", "--category", "physical", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    phys = json.loads(res.stdout)
    assert [t["id"] for t in phys] == [t2["id"]]

    # 3. `atma task show <id>`
    res = _run_atma_bin(["task", "show", str(t1["id"]), "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    shown = json.loads(res.stdout)
    assert shown["id"] == t1["id"]
    assert shown["completions"] == []

    # 4. `atma task edit <id>`
    res = _run_atma_bin(
        ["task", "edit", str(t1["id"]), "--title", "Practice piano scales", "--description", "C major", "--json"],
        env_extra=env_db,
    )
    assert res.returncode == 0, res.stderr
    edited = json.loads(res.stdout)
    assert edited["title"] == "Practice piano scales"
    assert edited["description"] == "C major"

    # 5. `atma task complete <id>`
    res = _run_atma_bin(
        ["task", "complete", str(t1["id"]), "--notes", "Clean tempo", "--json"],
        env_extra=env_db,
    )
    assert res.returncode == 0, res.stderr
    comp = json.loads(res.stdout)
    assert comp["task_id"] == t1["id"]
    assert comp["points_earned"] == 10  # priority does not change points

    # Verify completion persisted and non-recurring task deactivated
    res = _run_atma_bin(["task", "show", str(t1["id"]), "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    shown_after = json.loads(res.stdout)
    assert shown_after["is_active"] is False
    assert len(shown_after["completions"]) == 1
    assert shown_after["completions"][0]["notes"] == "Clean tempo"

    # 6. `atma task archive <id>` on the second task
    res = _run_atma_bin(["task", "archive", str(t2["id"]), "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    archived = json.loads(res.stdout)
    assert archived["is_active"] is False

    # Active list is now empty; `--all` returns both tasks.
    res = _run_atma_bin(["task", "list", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == []

    res = _run_atma_bin(["task", "list", "--all", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert len(json.loads(res.stdout)) == 2


def test_cli_main_in_process_invalid_tree_exits_nonzero(tmp_path, capsys):
    bad_file = tmp_path / "bad.yaml"
    bad_file.write_text("version: 99\nname: bad\nroots: [bogus]\nnodes: []\n", encoding="utf-8")
    code = cli_main(["tree", "validate", "--file", str(bad_file), "--json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert payload["errors"]


def test_cli_interactive_add_task_menu_and_shortcuts(atma_db, clean_db, monkeypatch, capsys):
    monkeypatch.setenv("ATMA_DATABASE_URL", atma_db)
    monkeypatch.setenv("ATMA_OWNER_ID", "1")

    # 1. Interactive `atma add-task` with empty-title retry, category menu pick, priority pick, submit
    answers = iter([
        "",                                # empty title -> re-prompt
        "Practice Hiragana writing",       # valid title
        "Drill 20 characters on paper",    # description
        "9",                               # invalid category -> re-prompt
        "2",                               # mental
        "2",                               # priority High
        "y",                               # confirm submit
    ])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    code = cli_main(["add-task"])
    out = capsys.readouterr().out
    assert code == 0
    assert "=== Add Atma Task ===" in out
    assert "Created task #" in out
    assert "[mental] (p2): Practice Hiragana writing" in out

    # 2. Interactive cancel leaves DB unchanged
    cancel_answers = iter(["Will cancel", "", "0", "3", "n"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(cancel_answers))
    code = cli_main(["add-task"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Cancelled." in out

    # 3. `list-tasks --json` sees only the submitted task
    code = cli_main(["list-tasks", "--json"])
    assert code == 0
    tasks = json.loads(capsys.readouterr().out)
    assert len(tasks) == 1
    assert tasks[0]["title"] == "Practice Hiragana writing"
    assert tasks[0]["description"] == "Drill 20 characters on paper"
    assert tasks[0]["category"] == "mental"
    assert tasks[0]["priority"] == 2

    # 4. `--json` without title refuses instead of blocking on stdin
    code = cli_main(["add-task", "--json"])
    assert code == 1
    err = json.loads(capsys.readouterr().out)
    assert "title is required" in err["error"].lower()

    # 5. Interactive `complete-task` picks #1 from menu and completes it
    comp_answers = iter(["1", "Completed drill cleanly", "4", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(comp_answers))
    code = cli_main(["complete-task"])
    out = capsys.readouterr().out
    assert code == 0
    assert "=== Select Task to Complete ===" in out

    code = cli_main(["list-tasks", "--json"])
    assert code == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_install_cli_symlink_runs_from_any_directory(tmp_path):
    bin_dir = tmp_path / "bin"
    res = _run_atma_bin(["install-cli", "--bin-dir", str(bin_dir), "--json"])
    assert res.returncode == 0, res.stderr
    info = json.loads(res.stdout)
    assert info["action"] == "installed"
    link = Path(info["target"])
    assert link.is_symlink()

    # Execute the symlink from an unrelated cwd (/tmp) to prove symlink resolution works.
    env = os.environ.copy()
    env["ATMA_PYTHON"] = sys.executable
    via_link = subprocess.run(
        [str(link), "tree", "validate", "--json"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert via_link.returncode == 0, via_link.stderr
    validated = json.loads(via_link.stdout)
    assert validated["valid"] is True
    assert validated["tree"] == "omni-soul-tree"

    # Uninstall removes the symlink cleanly.
    un = _run_atma_bin(["install-cli", "--bin-dir", str(bin_dir), "--uninstall", "--json"])
    assert un.returncode == 0, un.stderr
    assert json.loads(un.stdout)["removed"] is True
    assert not link.exists()


def test_cli_migrate_command_applies_pending_migrations(atma_db, monkeypatch, capsys):
    monkeypatch.setenv("ATMA_DATABASE_URL", atma_db)
    code = cli_main(["migrate", "--status", "--json"])
    assert code == 0
    status = json.loads(capsys.readouterr().out)
    assert status["action"] == "status"
    assert status["pending"] == []

    code = cli_main(["migrate", "--json"])
    assert code == 0
    migrated = json.loads(capsys.readouterr().out)
    assert migrated["action"] == "migrated"
    assert migrated["applied"] == []


def test_cli_dharma_alias_parser_and_lifecycle(atma_db, clean_db):
    parser = build_parser()
    subcommands = [
        ["add", "Read philosophy", "--json"],
        ["list", "--json"],
        ["show", "1", "--json"],
        ["edit", "1", "--title", "Updated", "--json"],
        ["complete", "1", "--json"],
        ["archive", "1", "--json"],
        ["feedback", "--json"],
    ]
    for args in subcommands:
        ns_task = parser.parse_args(["task", *args])
        ns_dharma = parser.parse_args(["dharma", *args])
        assert ns_dharma.domain == "dharma"
        assert ns_dharma.task_cmd == ns_task.task_cmd
        assert ns_dharma.func is ns_task.func

    # `atma/bin/atma dharma --help` succeeds and lists subcommands.
    help_res = _run_atma_bin(["dharma", "--help"])
    assert help_res.returncode == 0, help_res.stderr
    for name in ("add", "list", "show", "edit", "complete", "archive", "feedback"):
        assert name in help_res.stdout

    # End-to-end lifecycle using `atma dharma ...` against Postgres.
    env_db = {"ATMA_DATABASE_URL": atma_db, "ATMA_OWNER_ID": "1"}
    res = _run_atma_bin(["dharma", "add", "Practice piano", "--priority", "3", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    created = json.loads(res.stdout)
    assert created["title"] == "Practice piano"
    assert created["category"] == "mental"

    res = _run_atma_bin(["dharma", "list", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert [t["id"] for t in json.loads(res.stdout)] == [created["id"]]

    res = _run_atma_bin(["dharma", "show", str(created["id"]), "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["id"] == created["id"]

    res = _run_atma_bin(
        ["dharma", "edit", str(created["id"]), "--title", "Practice piano arpeggios", "--json"],
        env_extra=env_db,
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["title"] == "Practice piano arpeggios"

    res = _run_atma_bin(["dharma", "complete", str(created["id"]), "--notes", "Steady", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["points_earned"] == 10

    res = _run_atma_bin(["dharma", "archive", str(created["id"]), "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["is_active"] is False

    res = _run_atma_bin(["dharma", "feedback", "--json"], env_extra=env_db)
    assert res.returncode == 0, res.stderr
    assert isinstance(json.loads(res.stdout), list)


def test_wrapper_scripts_resolve_venv_via_git_common_dir(tmp_path):
    wrappers = {
        "atma-train": "utils.classifiers.training",
        "atma-distill": "utils.classifiers.distill",
        "atma-classify": "utils.classifiers.cli",
    }

    main_repo = tmp_path / "main-repo"
    (main_repo / "scripts").mkdir(parents=True)
    for name in wrappers:
        dst = main_repo / "scripts" / name
        shutil.copy2(REPO_ROOT / "scripts" / name, dst)
        dst.chmod(dst.stat().st_mode | stat.S_IXUSR)

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=main_repo, env=git_env, check=True, capture_output=True)
    subprocess.run(["git", "add", "scripts"], cwd=main_repo, env=git_env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=main_repo, env=git_env, check=True, capture_output=True)

    # Create a fake venv ONLY in main_repo (not in the worktree).
    fake_venv_py = main_repo / "atma" / "api" / ".venv" / "bin" / "python"
    fake_venv_py.parent.mkdir(parents=True)
    fake_venv_py.write_text(
        "#!/bin/bash\nprintf 'RESOLVED_VENV\\nPYTHONPATH=%s\\nARGS=%s\\n' \"$PYTHONPATH\" \"$*\"\n",
        encoding="utf-8",
    )
    fake_venv_py.chmod(0o755)

    # Create a linked git worktree with NO local venv.
    wt_dir = tmp_path / "worktree"
    subprocess.run(
        ["git", "worktree", "add", "-b", "wt-branch", str(wt_dir)],
        cwd=main_repo,
        env=git_env,
        check=True,
        capture_output=True,
    )
    assert not (wt_dir / "atma" / "api" / ".venv").exists()

    # Put a poison python3 first on PATH so fallback to system python3 would fail immediately.
    poison_bin = tmp_path / "poison-bin"
    poison_bin.mkdir()
    poison_py = poison_bin / "python3"
    poison_py.write_text("#!/bin/bash\necho POISON_SYSTEM_PYTHON >&2\nexit 99\n", encoding="utf-8")
    poison_py.chmod(0o755)

    clean_env = {k: v for k, v in os.environ.items() if k not in ("OMNI_PYTHON", "ATMA_PYTHON", "PYTHONPATH")}
    clean_env["PATH"] = f"{poison_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    expected_wt_real = str(wt_dir.resolve())
    for name, expected_mod in wrappers.items():
        script_path = wt_dir / "scripts" / name
        res = subprocess.run(
            [str(script_path), "--help"],
            cwd=wt_dir,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"{name} failed: {res.stderr}"
        assert "RESOLVED_VENV" in res.stdout, f"{name} did not use common-dir venv: {res.stdout}"
        assert f"PYTHONPATH={expected_wt_real}/atma/api:{expected_wt_real}/lib/src" in res.stdout
        assert f"ARGS=-m {expected_mod} --help" in res.stdout

        # Also verify invocation through a symlink resolves the worktree and common-dir venv.
        sym = tmp_path / f"link-{name}"
        sym.symlink_to(script_path)
        sym_res = subprocess.run(
            [str(sym), "--help"],
            cwd=tmp_path,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert sym_res.returncode == 0, f"symlink {name} failed: {sym_res.stderr}"
        assert "RESOLVED_VENV" in sym_res.stdout
        assert f"ARGS=-m {expected_mod} --help" in sym_res.stdout


def test_cli_probe_suite_formats_bucket_and_min_closeness(monkeypatch, tmp_path, capsys):
    """CLI `soul-tree probe-suite` supports --format, --json, --bucket, and --min-closeness."""
    monkeypatch.setenv("ATMA_DISABLE_DEFAULT_NLP_CACHE", "1")
    monkeypatch.delenv("ATMA_CLASSIFIER_NLP_DIR", raising=False)

    bench_path = tmp_path / "adhoc.json"
    bench_path.write_text(
        json.dumps(
            [
                {"id": "c-pass", "title": "Practice hiragana", "expected": "mental/languages/japanese/hiragana"},
                {"id": "c-miss", "title": "Read a book", "expected": "mental/missing/leaf"},
                {"id": "c-unlabeled", "title": "Wash the car"},
            ]
        ),
        encoding="utf-8",
    )

    # 1. --format markdown
    rc = cli_main(["soul-tree", "probe-suite", str(bench_path), "--backends", "instant,local", "--format", "markdown"])
    assert rc == 0
    md_out = capsys.readouterr().out
    assert "## Soul Tree Probe Suite Report" in md_out
    assert "### By Granularity Bucket" in md_out
    assert "c-pass" in md_out

    # 2. --json overrides --format markdown
    rc = cli_main(
        [
            "soul-tree",
            "probe-suite",
            str(bench_path),
            "--backends",
            "instant,local",
            "--format",
            "markdown",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 3
    assert "mean_closeness" in payload
    assert "by_rating" in payload
    assert "by_failure_mode" in payload
    assert "by_granularity_bucket" in payload

    # 3. --bucket filters to granularity_bucket
    rc = cli_main(
        [
            "soul-tree",
            "probe-suite",
            str(bench_path),
            "--backends",
            "instant",
            "--bucket",
            "granular_l3",
            "--json",
        ]
    )
    assert rc == 0
    filtered = json.loads(capsys.readouterr().out)
    assert filtered["total"] == 1
    assert filtered["cases"][0]["id"] == "c-pass"
    assert filtered["mean_closeness"] == pytest.approx(1.0)

    # 4. --min-closeness passes when met and returns 1 when below threshold
    rc_ok = cli_main(
        [
            "soul-tree",
            "probe-suite",
            str(bench_path),
            "--backends",
            "instant",
            "--bucket",
            "granular_l3",
            "--min-closeness",
            "0.9",
            "--format",
            "text",
        ]
    )
    assert rc_ok == 0
    assert "mean_closeness=1.0000" in capsys.readouterr().out

    rc_fail = cli_main(
        [
            "soul-tree",
            "probe-suite",
            str(bench_path),
            "--backends",
            "instant",
            "--min-closeness",
            "0.9",
            "--format",
            "text",
        ]
    )
    assert rc_fail == 1
    assert "mean_closeness=0.5000" in capsys.readouterr().out

    # 5. --min-closeness rejects out-of-range values with exit code 2
    for bad_val in ("-0.1", "1.5"):
        rc_bad = cli_main(
            [
                "soul-tree",
                "probe-suite",
                str(bench_path),
                "--backends",
                "instant",
                "--min-closeness",
                bad_val,
            ]
        )
        assert rc_bad == 2
        assert "--min-closeness must be between 0.0 and 1.0" in capsys.readouterr().err


def test_governance_schema_validation_audit_and_cli_show(capsys):
    """Typed SoulNode.governance validates contracts, cycles, ungraded mastery, and CLI --governance."""
    tree = load_tree(DEFAULT_TREE_PATH)
    assert validate_tree(tree) == []

    # All 10 Japanese nodes have typed governance populated and valid
    jp_nodes = [n for n in tree.nodes if n.id == "mental/languages/japanese" or n.id.startswith("mental/languages/japanese/")]
    assert len(jp_nodes) == 10
    for n in jp_nodes:
        assert isinstance(n.governance, dict)
        assert n.governance["progress_mode"] == "dual"
        assert n.governance["modalities"]
        assert n.governance["dokim"]["mastery_requires_assessment"] is True

    # Invalid governance cases are rejected by validate_tree
    bad_unknown = tree.copy()
    bad_unknown.get("mental/languages/japanese/hiragana").governance["bogus_key"] = 1
    assert any("unknown key(s): bogus_key" in e for e in validate_tree(bad_unknown))

    bad_mode = tree.copy()
    bad_mode.get("mental/languages/japanese/hiragana").governance["progress_mode"] = "invalid"
    assert any("progress_mode" in e for e in validate_tree(bad_mode))

    bad_modalities = tree.copy()
    bad_modalities.get("mental/languages/japanese/hiragana").governance["modalities"] = []
    assert any("modalities must be a non-empty list" in e for e in validate_tree(bad_modalities))

    bad_mra = tree.copy()
    bad_mra.get("mental/languages/japanese/hiragana").governance["dokim"]["mastery_requires_assessment"] = False
    assert any("mastery_requires_assessment must be true" in e for e in validate_tree(bad_mra))

    bad_missing_prereq = tree.copy()
    bad_missing_prereq.get("mental/languages/japanese/katakana").governance["prerequisites"] = [
        {"node": "mental/languages/japanese/nonexistent", "kind": "recommended"}
    ]
    assert any("unknown node" in e for e in validate_tree(bad_missing_prereq))

    bad_self_prereq = tree.copy()
    bad_self_prereq.get("mental/languages/japanese/katakana").governance["prerequisites"] = [
        {"node": "mental/languages/japanese/katakana", "kind": "recommended"}
    ]
    assert any("cannot reference itself" in e for e in validate_tree(bad_self_prereq))

    # Prerequisite cycle detection (hiragana -> katakana -> hiragana)
    bad_cycle = tree.copy()
    bad_cycle.get("mental/languages/japanese/hiragana").governance["prerequisites"] = [
        {"node": "mental/languages/japanese/katakana", "kind": "recommended"}
    ]
    assert any("Prerequisite cycle detected" in e for e in validate_tree(bad_cycle))

    # Strict audit rejects mastery/dual node whose evidence_modes lack any graded assessment mode
    bad_ungraded = tree.copy()
    bad_ungraded.get("mental/languages/japanese/listening").governance["dokim"]["evidence_modes"] = [
        "audio_immersion",
        "self_report",
    ]
    rep = audit_tree(bad_ungraded)
    assert rep["passed"] is False
    assert any(e["code"] == "governance_ungraded_mastery" for e in rep["errors"])

    # Clean tree audit includes informational governance summary
    clean_rep = audit_tree(tree)
    assert clean_rep["strict_passed"] is True
    assert clean_rep["summary"]["governance"]["annotated_nodes"] >= 10
    assert clean_rep["summary"]["governance"]["prerequisite_edges"] >= 10

    # CLI `soul-tree show --governance` renders mode, modalities, and prereqs
    rc = cli_main(["soul-tree", "show", "--category", "mental", "--governance"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "mental/languages/japanese/hiragana]  (mode=dual; modalities=visual_reading,handwriting)" in out
    assert "prereqs=hiragana(recommended)" in out


def test_sharded_tree_roundtrip_mutations_and_view_loaders(tmp_path):
    from atma.soul_tree.drift import compute_content_hash, compute_structure_hash
    from atma.soul_tree.schema import add_node, load_tree, move_node, remove_node, rename_node, save_tree
    from utils.classifiers.base import SoulTreeView, _fallback_parse_soul_tree_yaml

    tree = load_tree(DEFAULT_TREE_PATH)
    sharded_index = tmp_path / "omni_soul_tree.yaml"
    save_tree(tree, sharded_index, sharded=True)

    header_text = sharded_index.read_text(encoding="utf-8")
    assert "shards:" in header_text
    assert "\nnodes:" not in header_text
    assert _fallback_parse_soul_tree_yaml(header_text)["shards"]

    reloaded = load_tree(sharded_index)
    assert compute_content_hash(reloaded) == compute_content_hash(tree)
    assert compute_structure_hash(reloaded) == compute_structure_hash(tree)

    view = SoulTreeView.from_yaml(sharded_index)
    assert view.total_nodes == len(tree.nodes)

    # Mutations auto-preserve sharded layout and prune stale shard files.
    mutated = reloaded.copy()
    new_l1 = add_node(
        mutated,
        name="Temp Branch",
        category="mental",
        parent=None,
        description="Temporary top-level branch for shard lifecycle testing.",
        outcome="I intend to verify shard creation and pruning.",
        includes=["shard tests"],
        excludes=["unrelated work"],
        examples=["one", "two", "three", "four", "five"],
    )
    save_tree(mutated, sharded_index)
    new_shard = tmp_path / "tree" / "mental" / "temp-branch.yaml"
    assert new_shard.is_file()
    assert load_tree(sharded_index).get(new_l1.id) is not None

    renamed = rename_node(mutated, new_l1.id, "Renamed Branch")
    save_tree(renamed, sharded_index)
    assert not new_shard.exists()
    assert (tmp_path / "tree" / "mental" / "renamed-branch.yaml").is_file()

    # Move a leaf and remove the temporary branch cleanly.
    pruned = remove_node(renamed, "mental/renamed-branch", recursive=True)
    save_tree(pruned, sharded_index)
    assert not (tmp_path / "tree" / "mental" / "renamed-branch.yaml").exists()
    assert compute_content_hash(load_tree(sharded_index)) == compute_content_hash(tree)

    # Confirm move_node still works on reloaded sharded trees
    moved = move_node(reloaded, "physical/endurance/running", "physical/movement")
    assert moved.get("physical/movement/running") is not None


def test_per_root_depth_budgets(tmp_path, capsys):
    from atma.soul_tree.schema import add_node, load_tree, save_tree, validate_tree

    tree = load_tree(DEFAULT_TREE_PATH).copy()
    # Add two depth-4 children under a depth-3 mental node
    for leaf_name in ("Subtopic Alpha", "Subtopic Beta"):
        add_node(
            tree,
            name=leaf_name,
            category="mental",
            parent="mental/languages/japanese/hiragana",
            description=f"Detailed {leaf_name} study scope.",
            outcome=f"I intend to study {leaf_name}.",
            includes=[leaf_name.lower()],
            excludes=["unrelated topics"],
            examples=[f"practice {leaf_name} {i}" for i in range(1, 6)],
        )

    # Fails default uniform budget of 3
    rep_default = audit_tree(tree, max_depth=3)
    assert any(e["code"] == "max_depth_exceeded" for e in rep_default["errors"])

    # Passes when mental has depth budget 4 while physical remains at 3
    rep_override = audit_tree(tree, max_depth=3, root_max_depths={"mental": 4})
    assert not any(e["code"] == "max_depth_exceeded" for e in rep_override["errors"])
    assert rep_override["summary"]["root_balance"]["mental"]["depth_budget"] == 4
    assert rep_override["summary"]["root_balance"]["physical"]["depth_budget"] == 3

    # Persisting tree.depth_budgets works and validates bounds
    tree.depth_budgets = {"mental": 4}
    assert not validate_tree(tree)
    path = tmp_path / "budget_tree.yaml"
    save_tree(tree, path, sharded=True)
    reloaded = load_tree(path)
    assert reloaded.depth_budgets == {"mental": 4}
    rep_saved = audit_tree(reloaded)
    assert not any(e["code"] == "max_depth_exceeded" for e in rep_saved["errors"])

    # Invalid budget bounds rejected
    bad = tree.copy()
    bad.depth_budgets = {"mental": 9}
    assert any("1..5" in err for err in validate_tree(bad))

    # CLI --root-max-depth parses cleanly
    rc = cli_main(["soul-tree", "audit", "--file", str(path), "--root-max-depth", "mental=4", "--json"])
    assert rc in (0, 1)
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["root_balance"]["mental"]["depth_budget"] == 4


def test_semantic_ann_index_scale_and_recall():
    import time

    import numpy as np

    from atma.soul_tree.audit import SemanticANNIndex

    rng = np.random.default_rng(7)
    n_nodes = 5000
    dim = 64
    base = rng.standard_normal((n_nodes, dim)).astype(np.float32)
    base /= np.linalg.norm(base, axis=1, keepdims=True)

    # Inject 40 near-duplicate pairs at cosine >= 0.85
    injected: set[tuple[int, int]] = set()
    for k in range(40):
        src = k * 10
        dst = 2000 + k * 10
        noise = rng.standard_normal(dim).astype(np.float32)
        noise /= np.linalg.norm(noise)
        vec = 0.90 * base[src] + 0.43 * noise
        vec /= np.linalg.norm(vec)
        base[dst] = vec
        sim = float(np.dot(base[src], base[dst]))
        if sim >= 0.80:
            injected.add((min(src, dst), max(src, dst)))

    assert len(injected) >= 35

    t0 = time.perf_counter()
    index = SemanticANNIndex(base)
    cands = index.candidate_pairs()
    elapsed = time.perf_counter() - t0

    recall = len(injected & cands) / len(injected)
    assert recall >= 0.95, f"ANN recall too low: {recall:.3f}"
    assert elapsed < 3.0, f"ANN build+query too slow for 5k nodes: {elapsed:.2f}s"
    total_pairs = n_nodes * (n_nodes - 1) // 2
    assert len(cands) < total_pairs * 0.25

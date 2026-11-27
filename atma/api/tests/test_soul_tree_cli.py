"""Unit, real Postgres, and CLI end-to-end tests for Atma's Soul Tree and CLI-first backend."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg2
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree import (  # noqa: E402
    DEFAULT_TREE_PATH,
    SoulNode,
    SoulTree,
    add_node,
    diff_trees,
    load_tree,
    move_node,
    remove_node,
    rename_node,
    render_text,
    save_tree,
    sync_to_db,
    validate_tree,
)
from utils.taxonomy import CATALOG  # noqa: E402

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


def test_canonical_soul_tree_loads_validates_and_covers_catalog():
    tree = load_tree(DEFAULT_TREE_PATH)
    assert tree.version == 1
    assert tree.name == "omni-soul-tree"
    assert tree.roots == ["physical", "mental", "financial", "social"]
    assert validate_tree(tree) == []

    # Every branch and example activity from taxonomy.CATALOG must be preserved.
    by_path: dict[tuple[str, tuple[str, ...]], SoulNode] = {}
    for node in tree.nodes:
        by_path[(node.category, tuple(tree.path_names(node.id)))] = node

    for root, paths in CATALOG.items():
        for path, examples in paths.items():
            assert (root, path) in by_path, f"Missing CATALOG path {(root, path)}"
            node = by_path[(root, path)]
            for ex in examples:
                assert ex in node.examples, f"Missing example {ex!r} on {node.id}"

    # Verify deep niche subtrees (3-4 levels deep) exist.
    expected_deep_ids = {
        "mental/languages/japanese/hiragana",
        "mental/languages/japanese/katakana",
        "mental/languages/japanese/kanji",
        "mental/languages/japanese/kanji/radicals",
        "mental/languages/japanese/grammar",
        "mental/languages/japanese/listening",
        "mental/computer-science/systems/linux",
        "mental/computer-science/systems/linux/shell-scripting",
        "mental/computer-science/systems/networking",
        "mental/computer-science/systems/storage",
        "mental/computer-science/systems/concurrency",
        "physical/strength-training/deadlifts",
        "physical/strength-training/squats",
        "physical/strength-training/bench-press",
        "physical/strength-training/push-ups",
        "physical/strength-training/mobility",
        "physical/strength-training/mobility/hip-mobility",
        "physical/strength-training/mobility/shoulder-mobility",
    }
    node_ids = set(tree.node_map())
    assert expected_deep_ids.issubset(node_ids)


def test_validate_rejects_bad_version_roots_and_categories():
    bad = SoulTree(
        version=2,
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
        name="Calligraphy",
        category="mental",
        parent="mental/writing",
        description="Handwriting and brush calligraphy practice.",
        outcome="I intend to practice calligraphy.",
        examples=["Practice calligraphy"],
    )
    # Remove a leaf
    new_tree = remove_node(new_tree, "social/community")
    # Move a leaf under another parent in the same category
    new_tree = move_node(new_tree, "mental/languages/japanese/grammar", "mental/languages")
    # Modify a node's description
    piano = new_tree.get("mental/music/piano")
    assert piano is not None
    piano.description = "Updated piano practice description."

    diff = diff_trees(old_tree, new_tree)
    assert [n["id"] for n in diff["added"]] == ["mental/writing/calligraphy"]
    assert [n["id"] for n in diff["removed"]] == ["social/community"]
    assert any(
        m["old_id"] == "mental/languages/japanese/grammar" and m["new_id"] == "mental/languages/grammar"
        for m in diff["moved"]
    )
    assert any(
        m["id"] == "mental/music/piano" and "description" in m["changes"]
        for m in diff["modified"]
    )
    assert diff["summary"] == {"added": 1, "removed": 1, "moved": 1, "modified": 1}


def test_save_tree_deterministic_yaml_roundtrip(tmp_path):
    tree = load_tree(DEFAULT_TREE_PATH)
    shuffled = tree.copy()
    shuffled.nodes = list(reversed(shuffled.nodes))

    path_a = tmp_path / "tree_a.yaml"
    path_b = tmp_path / "tree_b.yaml"
    save_tree(tree, path_a)
    save_tree(shuffled, path_b)

    text_a = path_a.read_text(encoding="utf-8")
    text_b = path_b.read_text(encoding="utf-8")
    assert text_a == text_b
    assert text_a == DEFAULT_TREE_PATH.read_text(encoding="utf-8")
    assert "Practice ひらがな" in text_a  # UTF-8 preserved cleanly

    reloaded = load_tree(path_a)
    assert validate_tree(reloaded) == []
    assert reloaded.to_dict() == tree.to_dict()


def test_render_text_full_and_filtered():
    tree = load_tree(DEFAULT_TREE_PATH)
    rendered_all = render_text(tree)
    assert "omni-soul-tree (v1" in rendered_all
    assert "Hiragana [mental/languages/japanese/hiragana]" in rendered_all
    assert "Deadlifts [physical/strength-training/deadlifts]" in rendered_all

    rendered_fin = render_text(tree, category="financial")
    assert "Taxes [financial/taxes]" in rendered_fin
    assert "Hiragana" not in rendered_fin

    with pytest.raises(ValueError, match="Unknown category"):
        render_text(tree, category="nonexistent")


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
    assert comp["points_earned"] == 40  # priority 4 * 10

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

"""Comprehensive tests for OMNI-44: Soul Tree Agent plugin/hooks, semantic audit,
dual-hash snapshots, 3-tier drift policy, expand-check, Soul Tree Pack, and pre-commit scope fence.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Sequence

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree import (  # noqa: E402
    DEFAULT_DRIFT_POLICY_PATH,
    DEFAULT_SNAPSHOTS_DIR,
    DEFAULT_TREE_PATH,
    SoulNode,
    SoulTree,
    add_node,
    audit_tree,
    build_snapshot,
    compute_content_hash,
    compute_structure_hash,
    diff_snapshots,
    evaluate_drift,
    expand_check,
    load_drift_policy,
    load_snapshot,
    load_tree,
    move_node,
    node_positive_doc,
    remove_node,
    rename_node,
    render_audit_report,
    render_drift_report,
    render_expand_check_report,
    resolve_soul_tree_pack,
    resolve_tree_path,
    save_snapshot,
    save_tree,
)
from utils.classifiers.base import SoulTreeView  # noqa: E402
from utils.classifiers.runtime import ModelArtifactManifest, compute_tree_hash  # noqa: E402

PLUGIN_DIR = REPO_ROOT / ".agents" / "plugins" / "omni-soul-tree"
SCOPE_DIR = REPO_ROOT / ".agents" / "agents" / "soul-tree"
PRE_COMMIT_HOOK = REPO_ROOT / "scripts" / "hooks" / "pre-commit"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_node(
    node_id: str,
    name: str,
    category: str,
    parent: str | None = None,
    *,
    tag: str = "",
    excludes: list[str] | None = None,
) -> SoulNode:
    suffix = "".join(ch for ch in (tag or node_id).lower() if ch.isalnum())
    return SoulNode(
        id=node_id,
        name=name,
        category=category,
        parent=parent,
        description=f"desc{suffix} focus{suffix} craft{suffix}.",
        outcome=f"I intend to build out{suffix} mastery{suffix}.",
        includes=[f"inc{suffix} scope{suffix} pattern{suffix}"],
        excludes=excludes if excludes is not None else [f"exc{suffix} other{suffix}"],
        examples=[
            f"ex1{suffix} taska{suffix}",
            f"ex2{suffix} taskb{suffix}",
            f"ex3{suffix} taskc{suffix}",
            f"ex4{suffix} taskd{suffix}",
            f"ex5{suffix} taske{suffix}",
        ],
        governance=None,
    )


def _sample_tree() -> SoulTree:
    return SoulTree(
        version=2,
        name="sample-soul-tree",
        roots=["physical", "mental", "financial", "social"],
        root_descriptions={
            "physical": {"description": "Body and fitness.", "outcome": "I intend to train my body."},
            "mental": {"description": "Knowledge and craft.", "outcome": "I intend to train my mind."},
            "financial": {"description": "Money and assets.", "outcome": "I intend to manage finances."},
            "social": {"description": "People and community.", "outcome": "I intend to build relationships."},
        },
        nodes=[
            _make_node("physical/strength", "Strength", "physical"),
            _make_node("physical/cardio", "Cardio", "physical"),
            _make_node("mental/math", "Math", "mental"),
            _make_node("mental/math/algebra", "Algebra", "mental", parent="mental/math"),
            _make_node("mental/math/calculus", "Calculus", "mental", parent="mental/math"),
            _make_node("mental/music", "Music", "mental"),
            _make_node("financial/budget", "Budget", "financial"),
            _make_node("financial/invest", "Invest", "financial"),
            _make_node("social/family", "Family", "social"),
            _make_node("social/friends", "Friends", "social"),
        ],
    )


class _StubDenseEncoder:
    """Deterministic unit-test encoder mapping node text substrings to fixed unit vectors."""

    def __init__(self, mapping: dict[str, list[float]]) -> None:
        self.mapping = mapping
        self.seen_docs: list[str] = []

    def encode(self, texts: Sequence[str]):
        rows: list[list[float]] = []
        for doc in texts:
            idx = len(self.seen_docs)
            self.seen_docs.append(doc)
            matched = None
            for key, vec in self.mapping.items():
                if key in doc:
                    matched = vec
                    break
            if matched is None:
                # Distinct orthogonal-ish vector per unmatched doc
                vec = [0.0] * 16
                vec[idx % 16] = 1.0
                matched = vec
            rows.append(list(matched))
        return rows


# ---------------------------------------------------------------------------
# 1. Plugin & Cross-Harness Manifest Schema Validation
# ---------------------------------------------------------------------------


def test_plugin_bundle_and_cross_harness_manifest_conform_to_specs():
    valid_plugin_keys = {
        "name",
        "description",
        "logo",
        "suggestedPrompts",
        "displayName",
        "version",
        "author",
        "homepage",
        "repository",
        "disabled",
    }
    plugin_json = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert set(plugin_json).issubset(valid_plugin_keys)
    assert plugin_json["name"] == "omni-soul-tree"
    assert plugin_json.get("disabled") is True, "Plugin must ship disabled by default so non-Soul-Tree sessions are not locked out"
    assert 1 <= len(plugin_json["suggestedPrompts"]) <= 3

    hooks_json = json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8"))
    assert "soul-tree-scope-guard" in hooks_json
    assert "PreToolUse" in hooks_json["soul-tree-scope-guard"]
    assert "write_file|edit_file|run_command" in hooks_json["soul-tree-scope-guard"]["PreToolUse"][0]["matcher"]
    assert "soul-tree-post-edit-validate" in hooks_json
    assert "PostToolUse" in hooks_json["soul-tree-post-edit-validate"]
    assert "soul-tree-stop-audit-gate" in hooks_json
    assert isinstance(hooks_json["soul-tree-stop-audit-gate"]["Stop"], list)

    rules_text = (PLUGIN_DIR / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert not rules_text.lstrip().startswith("---"), "Plugin rules/AGENTS.md must have no YAML frontmatter"
    assert "NO" in rules_text and "300-node" in rules_text

    for agent_name in (
        "soul-tree-triager.md",
        "soul-tree-curator.md",
        "soul-tree-auditor.md",
        "soul-tree-trainer.md",
    ):
        assert (PLUGIN_DIR / "agents" / agent_name).is_file()
    for skill_name in ("soul-tree-probe", "soul-tree-curate", "soul-tree-audit", "soul-tree-retrain"):
        assert (PLUGIN_DIR / "skills" / skill_name / "SKILL.md").is_file()

    manifest = yaml.safe_load((SCOPE_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["scope"] == "soul-tree"
    assert manifest["hygiene_invariants"]["global_node_cap"] is None
    assert "atma/soul_tree/**" in manifest["allowed_globs"]
    assert ".agents/skills/soul-tree-*/**" in manifest["allowed_globs"]
    assert "atma/soul_tree/AGENTS.md" in manifest["denied_globs"]
    assert manifest["drift_policy"] == "atma/soul_tree/drift_policy.yaml"
    assert set(manifest["roles"]) >= {"triager", "curator", "auditor", "trainer"}
    triager_role = manifest["roles"]["triager"]
    assert triager_role["file"] == ".agents/plugins/omni-soul-tree/agents/soul-tree-triager.md"
    assert triager_role["can_edit_tree"] is False
    assert triager_role["can_approve_audit"] is False
    assert triager_role["can_promote_model"] is False
    assert triager_role["can_file_cards"] is True


def test_folder_agents_cross_harness_skill_parity_and_triager_contract(monkeypatch):
    folder_agents = REPO_ROOT / "atma" / "soul_tree" / "AGENTS.md"
    assert folder_agents.is_file(), "Folder-local atma/soul_tree/AGENTS.md must exist"
    folder_text = folder_agents.read_text(encoding="utf-8")

    # Skill Routing Table & core contract invariants
    for skill in (
        "soul-tree-probe",
        "soul-tree-curate",
        "soul-tree-audit",
        "soul-tree-retrain",
        "atma-soul-tree",
        "omni-board",
    ):
        assert skill in folder_text, f"atma/soul_tree/AGENTS.md must route {skill}"
    for role in ("triager", "curator", "auditor", "trainer"):
        assert role in folder_text, f"atma/soul_tree/AGENTS.md must document role {role}"
    assert "300-node" in folder_text and "global_node_cap: null" in folder_text
    assert "atma/bin/atma soul-tree board" in folder_text
    assert "atma/bin/atma soul-tree probe" in folder_text
    assert "atma/api/utils/classifiers/*.py" in folder_text

    # Root AGENTS.md and CLAUDE.md pointers
    root_agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "atma/soul_tree/AGENTS.md" in root_agents
    for skill in ("soul-tree-probe", "soul-tree-curate", "soul-tree-audit", "soul-tree-retrain"):
        assert skill in root_agents

    claude_md = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "@AGENTS.md" in claude_md
    assert "atma/soul_tree/AGENTS.md" in claude_md

    # One copy of each skill: .claude/skills and the plugin link to .agents/skills
    cross_skills_dir = REPO_ROOT / ".agents" / "skills"
    claude_skills_dir = REPO_ROOT / ".claude" / "skills"
    for skill_name in ("soul-tree-probe", "soul-tree-curate", "soul-tree-audit", "soul-tree-retrain"):
        cross_path = cross_skills_dir / skill_name / "SKILL.md"
        plugin_path = PLUGIN_DIR / "skills" / skill_name / "SKILL.md"
        claude_path = claude_skills_dir / skill_name / "SKILL.md"
        assert cross_path.is_file(), f"Missing cross-harness skill {cross_path}"
        assert plugin_path.is_file(), f"Missing plugin skill {plugin_path}"
        assert claude_path.is_file(), f"Missing .claude/skills exposure for {skill_name}"
        cross_content = cross_path.read_text(encoding="utf-8")
        assert cross_content == plugin_path.read_text(encoding="utf-8"), (
            f"Skill drift detected between {cross_path} and {plugin_path}"
        )
        assert cross_content == claude_path.read_text(encoding="utf-8")
        assert f"name: {skill_name}" in cross_content

    # Triager role contract checks
    plugin_triager = (PLUGIN_DIR / "agents" / "soul-tree-triager.md").read_text(encoding="utf-8")
    assert plugin_triager.lstrip().startswith("---")
    assert "name: soul-tree-triager" in plugin_triager
    assert "atma/bin/atma soul-tree probe" in plugin_triager
    assert "atma/bin/atma soul-tree board" in plugin_triager

    # Governance hardening: guard_scope.py blocks edits to atma/soul_tree/AGENTS.md under OMNI_SCOPE=soul-tree
    guard = _load_module("guard_scope_agents_check", PLUGIN_DIR / "hooks" / "guard_scope.py")
    monkeypatch.setenv("OMNI_SCOPE", "soul-tree")
    for tool in ("edit_file", "write_file"):
        res = guard.evaluate_pre_tool_use(
            {
                "cwd": str(REPO_ROOT),
                "workspacePaths": [str(REPO_ROOT)],
                "toolCall": {"name": tool, "args": {"Path": str(folder_agents)}},
            }
        )
        assert res["decision"] == "deny", f"Expected guard_scope.py to deny {tool} on atma/soul_tree/AGENTS.md"
    for cmd in (
        "echo weaken > atma/soul_tree/AGENTS.md",
        'printf "x" | tee "atma/soul_tree/AGENTS.md"',
        "rm atma/soul_tree/AGENTS.md",
    ):
        res = guard.evaluate_pre_tool_use(
            {
                "cwd": str(REPO_ROOT),
                "workspacePaths": [str(REPO_ROOT)],
                "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
            }
        )
        assert res["decision"] == "deny", f"Expected guard_scope.py to deny shell command: {cmd}"

    # Subprocess check under OMNI_SCOPE=soul-tree
    env = os.environ.copy()
    env["OMNI_SCOPE"] = "soul-tree"
    proc = subprocess.run(
        [sys.executable, str(PLUGIN_DIR / "hooks" / "guard_scope.py")],
        input=json.dumps(
            {
                "cwd": str(REPO_ROOT),
                "workspacePaths": [str(REPO_ROOT)],
                "toolCall": {"name": "edit_file", "args": {"Path": str(folder_agents)}},
            }
        ),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout)["decision"] == "deny"


# ---------------------------------------------------------------------------
# 2. Plugin Hooks: guard_scope.py, post_edit_validate.py, stop_audit_gate.py
# ---------------------------------------------------------------------------


def test_guard_scope_fails_closed_when_protected_homes_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("OMNI_PROTECTED_HOMES", raising=False)
    guard = _load_module("guard_scope_unset", PLUGIN_DIR / "hooks" / "guard_scope.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    denied = guard.evaluate_pre_tool_use(
        {
            "cwd": str(repo),
            "toolCall": {"name": "edit_file", "args": {"Path": str(repo / "atma/soul_tree/x.yaml")}},
        }
    )
    assert denied["decision"] == "deny"
    assert "OMNI_PROTECTED_HOMES" in denied["reason"]

    monkeypatch.setenv("OMNI_PROTECTED_HOMES", " , : ")
    denied_blank = guard.evaluate_pre_tool_use(
        {
            "cwd": str(repo),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "echo ok"}},
        }
    )
    assert denied_blank["decision"] == "deny"
    assert "OMNI_PROTECTED_HOMES" in denied_blank["reason"]


def test_guard_scope_hook_enforces_allowlist_and_security_boundaries(tmp_path, monkeypatch):
    home = os.path.join(os.sep, "Users", "instance")
    other = os.path.join(os.sep, "home", "instance")
    monkeypatch.setenv("OMNI_PROTECTED_HOMES", f"{home},{other}:~instance")
    guard = _load_module("guard_scope", PLUGIN_DIR / "hooks" / "guard_scope.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "agent/antigravity/omni-44-soul-tree-test"], cwd=repo, check=True, capture_output=True)
    (repo / ".agents" / "agents" / "soul-tree").mkdir(parents=True)
    shutil.copy2(SCOPE_DIR / "manifest.yaml", repo / ".agents" / "agents" / "soul-tree" / "manifest.yaml")

    def call_guard(tool: str, args: dict):
        return guard.evaluate_pre_tool_use(
            {"cwd": str(repo), "workspacePaths": [str(repo)], "toolCall": {"name": tool, "args": args}}
        )

    # Allowed writes
    assert call_guard("edit_file", {"Path": str(repo / "atma/soul_tree/omni_soul_tree.yaml")})["decision"] == "allow"
    assert call_guard("write_file", {"Path": str(repo / "atma/soul_tree/snapshots/v2.json")})["decision"] == "allow"
    assert call_guard("edit_file", {"Path": str(repo / "atma/api/utils/classifiers/benchmark_real.json")})["decision"] == "allow"
    assert call_guard("write_file", {"Path": str(repo / "atma/api/tests/test_soul_tree_extra.py")})["decision"] == "allow"
    assert call_guard("edit_file", {"Path": str(repo / ".agents/skills/soul-tree-probe/SKILL.md")})["decision"] == "allow"
    assert call_guard("edit_file", {"Path": str(repo / ".agents/plugins/omni-soul-tree/rules/AGENTS.md")})["decision"] == "allow"

    # Denied writes outside allowlist (including immutable folder-local atma/soul_tree/AGENTS.md)
    for bad_rel in (
        "AGENTS.md",
        "CLAUDE.md",
        "atma/soul_tree/AGENTS.md",
        "docs/PLAN.md",
        "core/omni_core/dispatch.py",
        "atma/api/utils/classifiers/training.py",
    ):
        res = call_guard("edit_file", {"Path": str(repo / bad_rel)})
        assert res["decision"] == "deny", f"Expected deny for {bad_rel}"

    # Denied protected homes & secret env files
    owner_path = os.path.join(home, "checkout", "atma", "soul_tree", "omni_soul_tree.yaml")
    home_hit = call_guard("write_file", {"Path": owner_path})
    assert home_hit["decision"] == "deny"
    assert "protected home" in home_hit["reason"]
    assert call_guard("write_file", {"Path": "~instance/checkout/tree.yaml"})["decision"] == "deny"
    assert call_guard("write_file", {"Path": "~/.config/omni/secrets.env"})["decision"] == "deny"

    # Denied shell commands (including unquoted and quoted redirections / tee)
    shell_hit = call_guard("run_command", {"CommandLine": f"cat {owner_path}"})
    assert shell_hit["decision"] == "deny"
    assert "protected home" in shell_hit["reason"]
    assert call_guard("run_command", {"CommandLine": "cat ~instance/secrets"})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": "cat ~/.config/omni/board.env"})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": "launchctl list"})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": "echo hi > AGENTS.md"})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": 'echo hi > "AGENTS.md"'})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": "echo hi >> 'docs/PLAN.md'"})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": 'printf x | tee "AGENTS.md"'})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": "git checkout main && git commit -m 'bad'"})["decision"] == "deny"
    assert call_guard("run_command", {"CommandLine": "OMNI_ALLOW_OUT_OF_SCOPE=1 git commit -m 'bypass'"})["decision"] == "deny"

    # Allowed safe shell commands (including quoted `->` / `>` inside messages!)
    assert call_guard("run_command", {"CommandLine": "atma/bin/atma soul-tree audit --strict --semantic"})["decision"] == "allow"
    assert call_guard("run_command", {"CommandLine": "python3 scripts/hygiene.py 2>/dev/null"})["decision"] == "allow"
    assert call_guard("run_command", {"CommandLine": 'git commit -m "move a -> b"'})["decision"] == "allow"
    assert call_guard("run_command", {"CommandLine": 'core/bin/omni-board comment 44 "v1 -> v2 (>= 0.78)"'})["decision"] == "allow"
    assert call_guard("run_command", {"CommandLine": "echo 'tee AGENTS.md > CLAUDE.md'"})["decision"] == "allow"
    assert call_guard("run_command", {"CommandLine": "echo ok > atma/soul_tree/scratch.yaml"})["decision"] == "allow"

    # Direct commit while currently checked out on main must be denied
    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=main_repo, check=True, capture_output=True)
    res_main = guard.evaluate_pre_tool_use(
        {
            "cwd": str(main_repo),
            "workspacePaths": [str(main_repo)],
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git commit -m 'direct'"}},
        }
    )
    assert res_main["decision"] == "deny"

    # Subprocess stdin/stdout contract check
    proc = subprocess.run(
        [sys.executable, str(PLUGIN_DIR / "hooks" / "guard_scope.py")],
        input=json.dumps(
            {
                "cwd": str(repo),
                "workspacePaths": [str(repo)],
                "toolCall": {"name": "write_file", "args": {"Path": str(repo / "AGENTS.md")}},
            }
        ),
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "OMNI_PROTECTED_HOMES": f"{home}:~instance"},
    )
    assert json.loads(proc.stdout)["decision"] == "deny"


def test_post_edit_validate_hook_valid_invalid_and_ignored(tmp_path):
    hook = _load_module("post_edit_validate", PLUGIN_DIR / "hooks" / "post_edit_validate.py")
    valid_yaml = REPO_ROOT / "atma" / "soul_tree" / "omni_soul_tree.yaml"

    # Valid Soul Tree YAML
    outcome = hook.run_post_edit_validate(
        {
            "cwd": str(REPO_ROOT),
            "workspacePaths": [str(REPO_ROOT)],
            "toolCall": {"name": "edit_file", "args": {"Path": str(valid_yaml)}},
        }
    )
    assert outcome["checked"] is True
    assert outcome["valid"] is True

    # Non-tree YAML (drift_policy.yaml) is ignored
    ignored = hook.run_post_edit_validate(
        {
            "cwd": str(REPO_ROOT),
            "workspacePaths": [str(REPO_ROOT)],
            "toolCall": {"name": "edit_file", "args": {"Path": str(DEFAULT_DRIFT_POLICY_PATH)}},
        }
    )
    assert ignored["checked"] is False

    # Invalid YAML under a temp repo triggers invalid outcome & emits {} on stdout
    bad_repo = tmp_path / "repo"
    (bad_repo / "atma" / "soul_tree").mkdir(parents=True)
    (bad_repo / "atma" / "__init__.py").write_text("", encoding="utf-8")
    shutil.copytree(REPO_ROOT / "atma" / "soul_tree", bad_repo / "atma" / "soul_tree", dirs_exist_ok=True)
    shutil.copy2(REPO_ROOT / "atma" / "cli.py", bad_repo / "atma" / "cli.py")
    bad_tree = bad_repo / "atma" / "soul_tree" / "broken.yaml"
    bad_tree.write_text("version: 99\nname: ''\nroots: []\nnodes: []\n", encoding="utf-8")

    env = os.environ.copy()
    env["ATMA_PYTHON"] = sys.executable
    proc = subprocess.run(
        [sys.executable, str(PLUGIN_DIR / "hooks" / "post_edit_validate.py")],
        input=json.dumps(
            {
                "cwd": str(bad_repo),
                "workspacePaths": [str(bad_repo)],
                "toolCall": {"name": "write_file", "args": {"Path": str(bad_tree)}},
            }
        ),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout) == {}
    assert "INVALID" in proc.stderr


def test_stop_audit_gate_blocks_dirty_invalid_yaml_and_allows_clean_or_valid(tmp_path):
    gate = _load_module("stop_audit_gate", PLUGIN_DIR / "hooks" / "stop_audit_gate.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "agent/antigravity/omni-44-soul-tree-test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo, check=True)
    (repo / "atma").mkdir()
    (repo / "atma" / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy2(REPO_ROOT / "atma" / "cli.py", repo / "atma" / "cli.py")
    shutil.copytree(REPO_ROOT / "atma" / "soul_tree", repo / "atma" / "soul_tree")
    # This test swaps in a small sample tree; the shipped activity catalog points into the real one.
    (repo / "atma" / "soul_tree" / "activity_catalog.yaml").unlink()
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    # Clean repo -> allow
    assert gate.evaluate_stop_gate({"cwd": str(repo), "terminationReason": "NO_TOOL_CALL"})["decision"] == "allow"

    # Dirty invalid Soul Tree YAML -> continue (block stop!)
    bad_yaml = repo / "atma" / "soul_tree" / "omni_soul_tree.yaml"
    bad_yaml.write_text("version: 2\nname: broken\nroots: [physical]\nnodes:\n  - id: physical/only\n    name: Only\n    category: physical\n    parent: null\n    description: d\n    outcome: o\n    examples: [one]\n", encoding="utf-8")
    blocked = gate.evaluate_stop_gate({"cwd": str(repo), "terminationReason": "NO_TOOL_CALL"})
    assert blocked["decision"] == "continue"
    assert "omni_soul_tree.yaml" in blocked["reason"]

    # USER_CANCELED and non-recoverable termination reasons always allowed
    for reason in (
        "USER_CANCELED",
        "ERROR",
        "MAX_INVOCATIONS",
        "MAX_FORCED_INVOCATIONS",
        "MAX_TOKEN_BUDGET_EXCEEDED",
    ):
        assert gate.evaluate_stop_gate({"cwd": str(repo), "terminationReason": reason})["decision"] == "allow"

    # Dirty valid Soul Tree YAML that passes audit --strict -> allow
    save_tree(_sample_tree(), bad_yaml)
    allowed = gate.evaluate_stop_gate({"cwd": str(repo), "terminationReason": "NO_TOOL_CALL"})
    assert allowed["decision"] == "allow"


# ---------------------------------------------------------------------------
# 3. Dense Semantic Audit & Unbounded Scale (NO 300-node cap!)
# ---------------------------------------------------------------------------


def test_semantic_audit_positive_only_docs_collisions_cross_branch_and_offline_fallback(tmp_path):
    tree = _sample_tree()
    # Explicitly put colliding wording into `excludes` to confirm node_positive_doc omits it!
    math_node = tree.get("mental/math")
    assert math_node is not None
    math_node.excludes.append("SENTINEL_EXCLUDE_TOKEN_MUST_NOT_BE_EMBEDDED")

    doc = node_positive_doc(math_node)
    assert "SENTINEL_EXCLUDE_TOKEN_MUST_NOT_BE_EMBEDDED" not in doc
    assert math_node.name in doc
    assert math_node.description in doc

    # Stub dense encoder:
    # - Make siblings physical/strength and physical/cardio collide (>= 0.78)
    # - Make cross-branch mental/music and social/friends near-duplicates (>= 0.75)
    # - Make parent mental/math and child mental/math/algebra identical (must be SKIPPED as ancestor/descendant!)
    stub = _StubDenseEncoder(
        {
            "physicalstrength": [1.0, 0.0, 0.0, 0.0],
            "physicalcardio": [0.95, 0.3122, 0.0, 0.0],  # cosine = 0.95
            "mentalmusic": [0.0, 0.0, 1.0, 0.0],
            "socialfriends": [0.0, 0.0, 0.85, 0.5268],  # cosine = 0.85
            "descmentalmath ": [0.0, 0.0, 0.0, 1.0],
            "descmentalmathalgebra ": [0.0, 0.0, 0.0, 1.0],
        }
    )
    report = audit_tree(tree, semantic=True, encoder=stub)
    assert all("SENTINEL_EXCLUDE_TOKEN_MUST_NOT_BE_EMBEDDED" not in d for d in stub.seen_docs)

    codes = {w["code"]: w for w in report["warnings"]}
    assert "sibling_semantic_collision" in codes
    assert {codes["sibling_semantic_collision"]["node_id"], codes["sibling_semantic_collision"]["peer_id"]} == {
        "physical/strength",
        "physical/cardio",
    }
    assert "cross_branch_semantic_duplicate" in codes
    assert {
        codes["cross_branch_semantic_duplicate"]["node_id"],
        codes["cross_branch_semantic_duplicate"]["peer_id"],
    } == {"mental/music", "social/friends"}
    assert "tag_dependencies" in codes["cross_branch_semantic_duplicate"]["message"]

    sem_diag = report["diagnostics"]["semantic_audit"]
    assert sem_diag["available"] is True
    assert sem_diag["sibling_collision_count"] == 1
    assert sem_diag["cross_branch_duplicate_count"] == 1
    rendered = render_audit_report(report)
    assert "Semantic audit (ONNX positive-only)" in rendered

    # Offline graceful fallback when ONNX dir does not exist
    offline = audit_tree(tree, semantic=True, nlp_dir=tmp_path / "missing-onnx")
    assert offline["strict_passed"] is True
    assert offline["diagnostics"]["semantic_audit"]["available"] is False
    assert offline["diagnostics"]["semantic_audit"]["fallback"] == "lexical_only"
    assert "offline fallback" in render_audit_report(offline).lower()


def test_audit_has_no_artificial_global_node_cap():
    """A 320-node clean tree (>300 nodes!) must pass strict audit with zero node-cap warnings."""
    roots = ["physical", "mental", "financial", "social"]
    nodes: list[SoulNode] = []
    for r_idx, root in enumerate(roots):
        for g in range(10):
            parent_id = f"{root}/domain-{g:02d}"
            nodes.append(_make_node(parent_id, f"Domain {r_idx}-{g}", root, tag=f"r{r_idx}d{g}p"))
            for c in range(7):
                child_id = f"{parent_id}/skill-{c:02d}"
                nodes.append(
                    _make_node(
                        child_id,
                        f"Skill {r_idx}-{g}-{c}",
                        root,
                        parent=parent_id,
                        tag=f"r{r_idx}d{g}c{c}",
                    )
                )
    big_tree = SoulTree(
        version=2,
        name="unbounded-scale-tree",
        roots=roots,
        root_descriptions={r: {"description": f"Root {r}.", "outcome": f"Grow {r}."} for r in roots},
        nodes=nodes,
    )
    assert len(big_tree.nodes) == 320
    report = audit_tree(big_tree)
    assert report["passed"] is True
    assert report["strict_passed"] is True, f"Unexpected warnings: {report['warnings']}"


# ---------------------------------------------------------------------------
# 4. Dual-Hash Snapshots & 3-Tier Drift Policy
# ---------------------------------------------------------------------------


def test_structure_hash_matches_runtime_compute_tree_hash_byte_for_byte():
    canonical = load_tree(DEFAULT_TREE_PATH)
    view = SoulTreeView.from_yaml(DEFAULT_TREE_PATH)
    assert compute_structure_hash(canonical) == compute_tree_hash(view)

    current_snap = build_snapshot(canonical, tag="current")
    assert current_snap["structure_hash"] == compute_structure_hash(canonical)
    assert current_snap["content_hash"] == compute_content_hash(canonical)
    assert current_snap["node_count"] == len(canonical.nodes)

    baseline = load_snapshot("v2-baseline")
    assert baseline["tree_version"] == 2
    assert baseline["node_count"] == 109
    assert len(baseline["structure_hash"]) == 64
    assert len(baseline["content_hash"]) == 64


def test_drift_engine_covers_tier0_tier1_tier2_and_mark_trained(tmp_path):
    base_tree = load_tree(DEFAULT_TREE_PATH)
    base_snap = build_snapshot(base_tree, tag="v2-baseline")
    policy = load_drift_policy()

    # Tier 0 (no change)
    same_diff = diff_snapshots(base_snap, build_snapshot(base_tree, tag="now"))
    same_eval = evaluate_drift(same_diff, policy=policy)
    assert same_eval["tier"] == 0
    assert same_eval["action"] == "none"

    # Tier 0 (single rubric/example edit -> structure_hash unchanged, content_hash changed)
    t0_tree = base_tree.copy()
    t0_node = t0_tree.get("mental/mathematics/linear-algebra")
    assert t0_node is not None
    t0_node.description = t0_node.description + " Includes spectral decomposition."
    t0_snap = build_snapshot(t0_tree, tag="t0")
    assert t0_snap["structure_hash"] == base_snap["structure_hash"]
    assert t0_snap["content_hash"] != base_snap["content_hash"]
    t0_diff = diff_snapshots(base_snap, t0_snap)
    assert t0_diff["rubric_edited"] == ["mental/mathematics/linear-algebra"]
    t0_eval = evaluate_drift(t0_diff, policy=policy)
    assert t0_eval["tier"] == 0
    assert t0_eval["action"] == "reembed_only"
    assert any("audit --strict --semantic" in cmd for cmd in t0_eval["recommended_commands"])

    # Tier 1 (moderate leaf additions under existing L1 branch)
    t1_tree = base_tree.copy()
    add_node(
        t1_tree,
        name="Numerical Methods",
        category="mental",
        parent="mental/mathematics",
        description="Iterative solvers, finite differences, and quadrature.",
        outcome="I intend to practice numerical methods.",
        includes=["Newton-Raphson, Runge-Kutta, and numerical quadrature"],
        excludes=["Symbolic calculus (use mental/mathematics/calculus)"],
        examples=[
            "Implement Newton-Raphson root finding",
            "Runge-Kutta ODE solver practice",
            "Analyze floating-point rounding stability",
            "Compare Simpson and Gaussian quadrature",
            "Solve tridiagonal linear system numerically",
        ],
    )
    t1_diff = diff_snapshots(base_snap, build_snapshot(t1_tree, tag="t1"))
    assert t1_diff["added"] == ["mental/mathematics/numerical-methods"]
    assert t1_diff["new_l1_subtrees"] == []
    t1_eval = evaluate_drift(t1_diff, policy=policy, baseline_ref="v2-baseline")
    assert t1_eval["tier"] == 1
    assert t1_eval["action"] == "prototype_refresh"
    assert any("prototype_head" in cmd for cmd in t1_eval["recommended_commands"])
    assert any("expand-check --against v2-baseline" in cmd for cmd in t1_eval["recommended_commands"])

    # Tier 1 also handles rename detection cleanly
    renamed_tree = rename_node(base_tree, "mental/mathematics/topology", "Topology and Shape")
    ren_diff = diff_snapshots(base_snap, build_snapshot(renamed_tree, tag="ren"))
    assert len(ren_diff["moved_or_renamed"]) == 1
    assert ren_diff["moved_or_renamed"][0]["kind"] == "renamed"
    assert evaluate_drift(ren_diff, policy=policy)["tier"] == 1

    # Tier 2 via new L1 subtree
    t2_l1 = base_tree.copy()
    add_node(
        t2_l1,
        name="Philosophy",
        category="mental",
        parent=None,
        description="Epistemology, ethics, logic, and metaphysics.",
        outcome="I intend to study philosophy.",
        includes=["Formal logic, ethics, and philosophical reading"],
        excludes=["General reading (use mental/learning-and-reading)"],
        examples=[
            "Analyze Nicomachean Ethics",
            "Diagram propositional logic proofs",
            "Compare utilitarian and deontological ethics",
            "Study epistemology thought experiments",
            "Write a reflection on Stoic principles",
        ],
    )
    t2_l1_diff = diff_snapshots(base_snap, build_snapshot(t2_l1, tag="t2-l1"))
    assert t2_l1_diff["new_l1_subtrees"] == ["mental/philosophy"]
    t2_l1_eval = evaluate_drift(t2_l1_diff, policy=policy)
    assert t2_l1_eval["tier"] == 2
    assert t2_l1_eval["action"] == "full_retrain"
    assert any("pytorch_encoder" in cmd for cmd in t2_l1_eval["recommended_commands"])
    assert "Tier 2" in render_drift_report(t2_l1_eval)

    # Tier 2 via node removal
    t2_rem = remove_node(base_tree, "mental/mathematics/topology")
    t2_rem_diff = diff_snapshots(base_snap, build_snapshot(t2_rem, tag="t2-rem"))
    assert t2_rem_diff["removed"] == ["mental/mathematics/topology"]
    assert evaluate_drift(t2_rem_diff, policy=policy)["tier"] == 2

    # save_snapshot with --mark-trained --manifest verifies tree_hash match
    manifest_file = tmp_path / "manifest.json"
    manifest = ModelArtifactManifest(
        backend_type="pytorch_encoder",
        model_id="test-encoder",
        tree_hash=compute_structure_hash(base_tree),
        hardware_target="cpu",
        tree_name=base_tree.name,
    )
    manifest.save(manifest_file)
    artifact_dir = tmp_path / "candidate"
    artifact_dir.mkdir()
    (artifact_dir / "model.onnx").write_bytes(b"onnx-bytes")
    store = tmp_path / "artifact-store"
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import odin_artifacts  # noqa: E402

    receipt = odin_artifacts.publish(artifact_dir, store=store)
    odin_artifacts.stamp_manifest(manifest_file, receipt)
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("ATMA_ODIN_ARTIFACT_STORE", str(store))
    try:
        snap, snap_path, latest_path = save_snapshot(
            base_tree,
            tag="v2-trained",
            snapshots_dir=tmp_path / "snaps",
            mark_trained=True,
            manifest_path=manifest_file,
        )
    finally:
        monkeypatch.undo()
    assert snap_path.is_file()
    assert latest_path is not None and latest_path.is_file()
    assert json.loads(latest_path.read_text(encoding="utf-8")) == {"snapshot": snap_path.name}
    assert load_snapshot("latest", snapshots_dir=tmp_path / "snaps")["structure_hash"] == snap["structure_hash"]
    assert snap["trained_manifest"]["model_id"] == "test-encoder"

    bad_manifest = ModelArtifactManifest(
        backend_type="pytorch_encoder",
        model_id="stale-encoder",
        tree_hash="0" * 64,
        hardware_target="cpu",
    )
    bad_manifest_file = tmp_path / "bad_manifest.json"
    bad_manifest.save(bad_manifest_file)
    with pytest.raises(ValueError, match="does not match"):
        save_snapshot(
            base_tree,
            tag="v2-bad",
            snapshots_dir=tmp_path / "snaps",
            mark_trained=True,
            manifest_path=bad_manifest_file,
        )
    local_only = tmp_path / "local-only.json"
    local_only.write_text(json.dumps({
        "backend_type": "pytorch_encoder",
        "model_id": "test-encoder",
        "tree_hash": compute_structure_hash(base_tree),
        "hardware_target": "cpu",
        "artifact_locator": str(artifact_dir),
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="originating machine"):
        save_snapshot(
            base_tree,
            tag="v2-local",
            snapshots_dir=tmp_path / "snaps",
            mark_trained=True,
            manifest_path=local_only,
        )


# ---------------------------------------------------------------------------
# 5. Expand-Check (stratified split coverage, anti-leakage, broken paths)
# ---------------------------------------------------------------------------


def test_expand_check_detects_missing_coverage_example_leakage_and_broken_paths(tmp_path):
    base_tree = _sample_tree()
    base_snap = build_snapshot(base_tree, tag="sample-base")

    expanded = base_tree.copy()
    new_node = add_node(
        expanded,
        name="Topology",
        category="mental",
        parent="mental/math",
        description="Metric spaces, open sets, continuity, and connectedness.",
        outcome="I intend to study topology.",
        includes=["Open covers, compactness, and homeomorphisms"],
        excludes=["Matrix operations (use mental/math/algebra)"],
        examples=[
            "Prove compactness of closed unit interval",
            "Construct a continuous bijection without continuous inverse",
            "Verify Hausdorff separation axioms",
            "Compute fundamental group of a circle",
            "Check connectedness of topological subspaces",
        ],
    )
    bench_file = tmp_path / "bench.json"

    # 1. Missing coverage (only 1 case in dev_cal, missing holdout) -> FAIL
    bench_file.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "id": "topo-1",
                        "title": "Study metric space open covers",
                        "expected_category": "mental",
                        "expected_path": ["Math", "Topology"],
                        "split": "dev_cal",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    rep_missing = expand_check(expanded, baseline_snapshot=base_snap, benchmark_path=bench_file)
    assert rep_missing["passed"] is False
    assert len(rep_missing["missing_coverage"]) == 1
    assert rep_missing["missing_coverage"][0]["node_id"] == new_node.id
    assert "holdout" in rep_missing["missing_coverage"][0]["missing_splits"]

    # 2. Copied example-title leakage + broken path -> FAIL
    bench_file.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "id": "topo-leak",
                        "title": "Prove compactness of closed unit interval",  # copied verbatim!
                        "expected_category": "mental",
                        "expected_path": ["Math", "Topology"],
                        "split": "dev_cal",
                    },
                    {
                        "id": "topo-2",
                        "title": "Work through homeomorphism proof exercises",
                        "expected_category": "mental",
                        "expected_path": ["Math", "Topology"],
                        "split": "holdout",
                    },
                    {
                        "id": "broken-1",
                        "title": "Old deleted branch case",
                        "expected_category": "mental",
                        "expected_path": ["Math", "Nonexistent"],
                        "split": "holdout",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    rep_bad = expand_check(expanded, baseline_snapshot=base_snap, benchmark_path=bench_file)
    assert rep_bad["passed"] is False
    assert len(rep_bad["leaked_examples"]) == 1
    assert rep_bad["leaked_examples"][0]["case_id"] == "topo-leak"
    assert len(rep_bad["broken_paths"]) == 1
    assert rep_bad["broken_paths"][0]["case_id"] == "broken-1"
    assert "FAIL" in render_expand_check_report(rep_bad)

    # 3. Clean stratified coverage (>= 2 cases across dev_cal & holdout, no leakage; real-* exempt) -> PASS
    bench_file.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "id": "real-owner-copy-allowed",
                        "title": "Prove compactness of closed unit interval",
                        "expected_category": "mental",
                        "expected_path": ["Math", "Topology"],
                        "split": "dev_cal",
                    },
                    {
                        "id": "topo-holdout",
                        "title": "Work through homeomorphism proof exercises",
                        "expected_category": "mental",
                        "expected_path": ["Math", "Topology"],
                        "split": "holdout",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    rep_ok = expand_check(expanded, baseline_snapshot=base_snap, benchmark_path=bench_file)
    assert rep_ok["passed"] is True
    assert "PASS" in render_expand_check_report(rep_ok)


# ---------------------------------------------------------------------------
# 6. Declarative Soul Tree Pack (`ATMA_SOUL_TREE_PACK`) & CLI subcommands
# ---------------------------------------------------------------------------


def test_soul_tree_pack_resolution_and_backwards_compatibility(tmp_path, monkeypatch):
    pack_dir = tmp_path / "custom-pack"
    pack_dir.mkdir()
    tree = _sample_tree()
    tree.name = "custom-pack-tree"
    save_tree(tree, pack_dir / "tree.yaml")
    save_snapshot(tree, tag="pack-base", snapshots_dir=pack_dir / "snapshots")
    shutil.copy2(DEFAULT_DRIFT_POLICY_PATH, pack_dir / "drift_policy.yaml")
    (pack_dir / "soul-tree-pack.json").write_text(
        json.dumps(
            {
                "pack_version": 1,
                "name": "custom-pack",
                "description": "Custom domain pack",
                "tree_file": "tree.yaml",
                "snapshots_dir": "snapshots",
                "drift_policy": "drift_policy.yaml",
            }
        ),
        encoding="utf-8",
    )

    pack = resolve_soul_tree_pack(pack_dir)
    assert pack.name == "custom-pack"
    assert pack.tree_path == (pack_dir / "tree.yaml").resolve()
    assert pack.snapshots_dir == (pack_dir / "snapshots").resolve()
    assert pack.drift_policy_path == (pack_dir / "drift_policy.yaml").resolve()

    # Precedence: ATMA_SOUL_TREE_PACK > ATMA_SOUL_TREE_PATH > DEFAULT_TREE_PATH
    other_yaml = tmp_path / "other.yaml"
    other_tree = _sample_tree()
    other_tree.name = "other-env-tree"
    save_tree(other_tree, other_yaml)

    monkeypatch.setenv("ATMA_SOUL_TREE_PATH", str(other_yaml))
    monkeypatch.delenv("ATMA_SOUL_TREE_PACK", raising=False)
    assert load_tree().name == "other-env-tree"
    assert SoulTreeView.load_default().name == "other-env-tree"

    monkeypatch.setenv("ATMA_SOUL_TREE_PACK", str(pack_dir))
    assert resolve_tree_path() == pack.tree_path
    assert load_tree().name == "custom-pack-tree"
    assert SoulTreeView.load_default().name == "custom-pack-tree"

    # Explicit path beats env vars
    assert load_tree(other_yaml).name == "other-env-tree"
    assert load_tree(pack_dir).name == "custom-pack-tree"

    # Path traversal in soul-tree-pack.json is rejected
    bad_pack = tmp_path / "bad-pack"
    bad_pack.mkdir()
    (bad_pack / "soul-tree-pack.json").write_text(
        json.dumps({"pack_version": 1, "name": "escape", "tree_file": "../other.yaml"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must stay within pack directory"):
        resolve_soul_tree_pack(bad_pack)


def test_committed_latest_snapshot_is_a_pointer():
    latest = DEFAULT_SNAPSHOTS_DIR / "latest.json"
    pointer = json.loads(latest.read_text(encoding="utf-8"))
    assert list(pointer.keys()) == ["snapshot"]
    target_name = pointer["snapshot"]
    assert isinstance(target_name, str) and target_name.endswith(".json")
    target_path = DEFAULT_SNAPSHOTS_DIR / target_name
    assert target_path.is_file()
    loaded = load_snapshot("latest")
    direct = load_snapshot(target_path)
    assert loaded["structure_hash"] == direct["structure_hash"]
    assert loaded["tag"] == direct["tag"]
    assert "nodes" in loaded and "nodes" not in pointer


def test_cli_snapshot_drift_expand_check_and_semantic_audit(tmp_path, capsys):
    snaps = tmp_path / "snaps"
    rc = cli_main(["soul-tree", "snapshot", "--tag", "cli-base", "--snapshots-dir", str(snaps), "--json"])
    assert rc == 0
    snap_out = json.loads(capsys.readouterr().out)
    assert snap_out["tag"] == "cli-base"
    assert (snaps / "cli-base.json").is_file()
    assert json.loads((snaps / "latest.json").read_text(encoding="utf-8")) == {"snapshot": "cli-base.json"}

    rc = cli_main(["soul-tree", "drift", "--against", "cli-base", "--snapshots-dir", str(snaps), "--json"])
    assert rc == 0
    drift_out = json.loads(capsys.readouterr().out)
    assert drift_out["tier"] == 0
    assert drift_out["action"] == "none"

    rc = cli_main(["soul-tree", "expand-check", "--against", "cli-base", "--snapshots-dir", str(snaps), "--json"])
    assert rc == 0
    exp_out = json.loads(capsys.readouterr().out)
    assert exp_out["passed"] is True

    # Offline semantic audit fallback via CLI
    rc = cli_main(
        [
            "soul-tree",
            "audit",
            "--strict",
            "--semantic",
            "--nlp-dir",
            str(tmp_path / "no-onnx"),
            "--json",
        ]
    )
    assert rc == 0
    audit_out = json.loads(capsys.readouterr().out)
    assert audit_out["strict_passed"] is True
    assert audit_out["diagnostics"]["semantic_audit"]["available"] is False


# ---------------------------------------------------------------------------
# 7. Git Pre-Commit Scope Fence (`scripts/hooks/pre-commit`)
# ---------------------------------------------------------------------------


def test_pre_commit_soul_tree_scope_fence_rejects_out_of_scope_and_runs_audit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "agent/antigravity/omni-99-soul-tree-expand"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo, check=True)

    (repo / ".agents" / "agents" / "soul-tree").mkdir(parents=True)
    shutil.copy2(SCOPE_DIR / "manifest.yaml", repo / ".agents" / "agents" / "soul-tree" / "manifest.yaml")
    (repo / "atma").mkdir()
    (repo / "atma" / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy2(REPO_ROOT / "atma" / "cli.py", repo / "atma" / "cli.py")
    shutil.copytree(REPO_ROOT / "atma" / "soul_tree", repo / "atma" / "soul_tree")
    # This test swaps in a small sample tree; the shipped activity catalog points into the real one.
    (repo / "atma" / "soul_tree" / "activity_catalog.yaml").unlink()
    (repo / "scripts").mkdir()
    shutil.copy2(REPO_ROOT / "scripts" / "hygiene.py", repo / "scripts" / "hygiene.py")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)

    env = os.environ.copy()
    env["OMNI_PYTHON"] = sys.executable
    env.pop("OMNI_ALLOW_OUT_OF_SCOPE", None)
    env.pop("OMNI_SCOPE", None)

    # 1. Stage Odin classifier file on agent/*/omni-*-soul-tree* branch -> rejected by mutual deny_only fence
    (repo / "atma" / "api" / "utils" / "classifiers").mkdir(parents=True, exist_ok=True)
    (repo / "atma" / "api" / "utils" / "classifiers" / "flat_fusion.py").write_text("# odin\n", encoding="utf-8")
    subprocess.run(["git", "add", "atma/api/utils/classifiers/flat_fusion.py"], cwd=repo, check=True)
    proc_bad = subprocess.run(["bash", str(PRE_COMMIT_HOOK)], cwd=repo, env=env, capture_output=True, text=True)
    assert proc_bad.returncode == 1
    assert "Soul Tree scope fence rejected" in proc_bad.stderr
    assert "flat_fusion.py" in proc_bad.stderr

    # 2. Override OMNI_ALLOW_OUT_OF_SCOPE=1 -> passes
    env_override = dict(env, OMNI_ALLOW_OUT_OF_SCOPE="1")
    proc_override = subprocess.run(["bash", str(PRE_COMMIT_HOOK)], cwd=repo, env=env_override, capture_output=True, text=True)
    assert proc_override.returncode == 0

    # 3. Unstage Odin file, stage an in-scope valid Soul Tree edit -> runs validate + audit --strict and passes
    subprocess.run(["git", "reset", "HEAD", "atma/api/utils/classifiers/flat_fusion.py"], cwd=repo, check=True, capture_output=True)
    save_tree(_sample_tree(), repo / "atma" / "soul_tree" / "omni_soul_tree.yaml")
    subprocess.run(["git", "add", "atma/soul_tree/omni_soul_tree.yaml"], cwd=repo, check=True)
    proc_ok = subprocess.run(["bash", str(PRE_COMMIT_HOOK)], cwd=repo, env=env, capture_output=True, text=True)
    assert proc_ok.returncode == 0, proc_ok.stderr

    # 4. Stage immutable folder-local atma/soul_tree/AGENTS.md -> rejected by scope fence
    (repo / "atma" / "soul_tree" / "AGENTS.md").write_text("# weakened rules\n", encoding="utf-8")
    subprocess.run(["git", "add", "atma/soul_tree/AGENTS.md"], cwd=repo, check=True)
    proc_agents = subprocess.run(["bash", str(PRE_COMMIT_HOOK)], cwd=repo, env=env, capture_output=True, text=True)
    assert proc_agents.returncode == 1
    assert "atma/soul_tree/AGENTS.md" in proc_agents.stderr
    subprocess.run(["git", "reset", "HEAD", "atma/soul_tree/AGENTS.md"], cwd=repo, check=True, capture_output=True)

    # 5. Stage an invalid Soul Tree YAML -> pre-commit fails on validate/audit
    (repo / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 99\nname: bad\nroots: []\nnodes: []\n", encoding="utf-8")
    subprocess.run(["git", "add", "atma/soul_tree/omni_soul_tree.yaml"], cwd=repo, check=True)
    proc_invalid = subprocess.run(["bash", str(PRE_COMMIT_HOOK)], cwd=repo, env=env, capture_output=True, text=True)
    assert proc_invalid.returncode != 0


def test_tester_role_contract():
    """OMNI-63: the soul-tree-tester role exists, is read-only, files cards, and bans hardcoding."""
    manifest = yaml.safe_load((SCOPE_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    assert "tester" in manifest["roles"]
    tester = manifest["roles"]["tester"]
    assert tester["file"] == ".agents/plugins/omni-soul-tree/agents/soul-tree-tester.md"
    assert tester["can_edit_tree"] is False
    assert tester["can_approve_audit"] is False
    assert tester["can_promote_model"] is False
    assert tester["can_file_cards"] is True

    plugin = (PLUGIN_DIR / "agents" / "soul-tree-tester.md").read_text(encoding="utf-8")
    assert plugin.lstrip().startswith("---")
    assert "name: soul-tree-tester" in plugin
    assert "atma/bin/atma soul-tree probe" in plugin
    assert "atma-classify eval" in plugin or "scripts/atma-classify eval" in plugin
    assert "hardcode" in plugin.lower()

    assert "NEVER" in plugin


def test_governance_only_edits_stay_tier_0_and_do_not_bump_rubric_churn():
    """Adding or editing SoulNode.governance must stay Tier 0 without triggering Odin rubric churn."""
    base_tree = _sample_tree()
    base_snap = build_snapshot(base_tree, tag="gov-base")

    gov_tree = base_tree.copy()
    gov_tree.get("mental/math/algebra").governance = {
        "progress_mode": "dual",
        "modalities": ["problem_solving"],
        "dokim": {
            "evidence_modes": ["quiz_session", "self_report"],
            "participation_signals": ["study_session"],
            "mastery_requires_assessment": True,
        },
        "dharma": {
            "recommended_kind": "routine",
            "supports_micro_goal_session": True,
        },
    }
    gov_snap = build_snapshot(gov_tree, tag="gov-updated")
    diff = diff_snapshots(base_snap, gov_snap)
    assert diff["rubric_edited"] == []
    assert diff["governance_edited"] == ["mental/math/algebra"]
    assert diff["structural_churn_count"] == 0
    assert diff["content_churn_count"] == 0
    assert diff["content_churn_pct"] == 0.0

    policy = load_drift_policy(DEFAULT_DRIFT_POLICY_PATH)
    eval_res = evaluate_drift(diff, policy=policy)
    assert eval_res["tier"] == 0

    # Legacy snapshots lacking governance_hash must not falsely flag unannotated nodes
    legacy_snap = json.loads(json.dumps(base_snap))
    for n in legacy_snap["nodes"].values():
        n.pop("governance_hash", None)
    legacy_diff = diff_snapshots(legacy_snap, gov_snap)
    assert legacy_diff["rubric_edited"] == []
    assert legacy_diff["governance_edited"] == ["mental/math/algebra"]


def test_shards_and_proof_use_one_index_for_validation(tmp_path):
    gate = _load_module("stop_audit_gate", PLUGIN_DIR / "hooks" / "stop_audit_gate.py")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    root = tmp_path / "atma/soul_tree"
    for rel in ("tree/mental/languages.yaml", "activity_catalog.yaml", "dokim_groups.yaml", "blueprints/a.yaml"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("nodes: []")
        expected = None if rel.startswith("blueprints/") else root / "omni_soul_tree.yaml"
        assert gate.validation_target(path, tmp_path) == expected
    assert gate.find_dirty_soul_tree_yamls(tmp_path) == [root / "omni_soul_tree.yaml"]


def test_schema_v3_node_hash_covers_facets_and_dependencies():
    tree = _sample_tree()
    node = tree.nodes[0]
    def fingerprint():
        return build_snapshot(tree)["nodes"][node.id]["content_hash"]
    original = fingerprint()
    node.facets = {"subject": ["solo"]}
    assert fingerprint() != original
    node.facets = {}
    assert fingerprint() == original
    node.tag_dependencies = ["physical/cardio"]
    assert fingerprint() != original


def test_odin_drift_ignores_newer_untrained_tree(tmp_path, capsys):
    path = tmp_path / "tree.yaml"
    tree = _sample_tree()
    save_tree(tree, path)
    baseline = build_snapshot(tree, tag="known")
    baseline["trained_manifest"] = {"marked_trained": True}
    (tmp_path / "known.json").write_text(json.dumps(baseline))
    args = ["soul-tree", "drift", "--file", str(path), "--snapshots-dir", str(tmp_path),
            "--against", "trained", "--json"]
    assert cli_main(args) == 0
    assert json.loads(capsys.readouterr().out)["odin_status"] == "current"
    tree.nodes[0].description += " More detail."
    save_tree(tree, path)
    (tmp_path / "latest.json").write_text(json.dumps(build_snapshot(tree, tag="new")))
    assert cli_main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["diff"]["baseline_tag"] == "known"
    assert report["odin_status"] == "stale"

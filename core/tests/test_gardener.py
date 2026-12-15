"""Validate The Gardener launcher script and Pi extension."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
GARDENER_SCRIPT = REPO_ROOT / "scripts" / "gardener"
GARDENER_EXT = REPO_ROOT / ".pi" / "extensions" / "gardener.ts"


def test_gardener_script_exists_is_executable_and_valid_bash():
    assert GARDENER_SCRIPT.is_file()
    assert os.access(GARDENER_SCRIPT, os.X_OK)
    proc = subprocess.run(["bash", "-n", str(GARDENER_SCRIPT)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_gardener_refuses_personal_test_instance_account(tmp_path):
    current_user = subprocess.check_output(["whoami"], text=True).strip()
    host_env = tmp_path / "host.env"
    host_env.write_text(f"OMNI_PERSONAL_USER={current_user}\n", encoding="utf-8")
    env = {**os.environ, "OMNI_HOST_ENV": str(host_env)}
    proc = subprocess.run([str(GARDENER_SCRIPT)], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 2
    assert "refusing to run on personal test instance account" in proc.stderr


def test_gardener_extension_registers_tools_and_hooks():
    assert GARDENER_EXT.is_file()
    text = GARDENER_EXT.read_text(encoding="utf-8")
    for name in (
        "soul_tree_inspect",
        "soul_tree_blueprint",
        "soul_tree_validate_fast",
        "soul_tree_probe",
        "soul_tree_audit_subagent",
    ):
        assert name in text
    assert 'pi.on("before_agent_start"' in text
    assert 'ctx.ui.setStatus("gardener"' in text


def test_gardener_launch_and_reuse(tmp_path):
    base = tmp_path / "base"
    tree = tmp_path / "linked"
    fake = tmp_path / "pi"
    fake.write_text('#!/bin/bash\nprintf "%s\\n" "$PWD" "$OMNI_SCOPE" "$@"\n')
    fake.chmod(0o755)
    env = dict(os.environ, OMNI_DEV_ROOT=str(base), OMNI_HOST_ENV=str(tmp_path / "missing"),
               OMNI_GARDENER_WORKTREE=str(tree), PI_BIN=str(fake))
    subprocess.run(["git", "init", "-b", "main", str(base)], check=True)
    yaml = base / "atma/soul_tree/omni_soul_tree.yaml"
    yaml.parent.mkdir(parents=True)
    yaml.write_text("nodes: []")
    subprocess.run(["git", "-C", str(base), "add", "."], check=True)
    subprocess.run(["git", "-C", str(base), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "-m", "fixture"], check=True)

    def launch(*args):
        return subprocess.run([str(GARDENER_SCRIPT), *args], env=env, cwd=tmp_path,
                              capture_output=True, text=True)

    first = launch("--worktree", "linked")
    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines()[:2] == [str(tree.resolve()), "soul-tree"]
    assert str(GARDENER_EXT) in first.stdout and "omni-scope-fence.ts" in first.stdout
    assert "--continue" in first.stdout
    fresh = launch("--new")
    assert "--session-dir" in fresh.stdout and "--continue" not in fresh.stdout
    assert "--session-dir" not in launch("-p", "inspect").stdout
    assert launch("--branch", "unrelated").returncode == 2
    assert launch("--worktree", str(base)).returncode == 2
    assert launch("--worktree", str(tmp_path)).returncode == 2

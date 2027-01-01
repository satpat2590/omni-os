"""Validate repo-level .pi configuration (settings, prompts, and scope-fence extension)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
PI_DIR = REPO_ROOT / ".pi"
FENCE_EXT = PI_DIR / "extensions" / "omni-scope-fence.ts"


def _run_node_ts(js_body: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node binary not available")
    probe = subprocess.run(
        [node, "--input-type=module", "-e", "import { registerHooks } from 'node:module'; console.log(typeof registerHooks);"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or "function" not in probe.stdout:
        pytest.skip("node lacks module.registerHooks / native TS support")
    wrapper = f"""
import {{ registerHooks }} from "node:module";
registerHooks({{
  resolve(specifier, context, nextResolve) {{
    if (specifier === "@earendil-works/pi-coding-agent") {{
      return {{
        shortCircuit: true,
        url: "data:text/javascript,export const isToolCallEventType = (name, ev) => ev?.toolName === name;",
      }};
    }}
    return nextResolve(specifier, context);
  }},
}});
const fence = await import({json.dumps(str(FENCE_EXT))});
{js_body}
"""
    proc = subprocess.run([node, "--input-type=module", "-e", wrapper], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    return json.loads(proc.stdout)


def test_pi_settings_use_openrouter_deepseek_v4_1_flash():
    settings_path = PI_DIR / "settings.json"
    assert settings_path.is_file()
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    assert data["defaultProvider"] == "openrouter"
    assert data["defaultModel"] == "deepseek/deepseek-v4.1-flash-1214"


def test_pi_prompts_cover_soul_tree_roles_and_odin():
    prompts_dir = PI_DIR / "prompts"
    expected = {
        "soul-tree-triager.md",
        "soul-tree-curator.md",
        "soul-tree-auditor.md",
        "soul-tree-trainer.md",
        "soul-tree-tester.md",
        "soul-tree-loop.md",
        "odin.md",
    }
    present = {p.name for p in prompts_dir.glob("*.md")}
    assert expected.issubset(present)
    for name in expected:
        text = (prompts_dir / name).read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert "manifest.yaml" in text


def test_pi_scope_fence_extension_exists_and_handles_both_fenced_scopes():
    ext_path = PI_DIR / "extensions" / "omni-scope-fence.ts"
    assert ext_path.is_file()
    text = ext_path.read_text(encoding="utf-8")
    assert 'FENCED_SCOPES = new Set(["soul-tree", "odin", "gardener"])' in text
    assert 'pi.on("tool_call"' in text
    assert "isToolCallEventType" in text
    assert "OMNI_PROTECTED_HOMES" in text
    assert "detectPackageInstall" in text
    assert "$OMNI_GARDENER_PYTHON" in text


def test_retrain_skill_and_trainer_prompt_route_gardener_to_sync_odin():
    skill_text = (REPO_ROOT / ".agents" / "skills" / "soul-tree-retrain" / "SKILL.md").read_text(encoding="utf-8")
    prompt_text = (PI_DIR / "prompts" / "soul-tree-trainer.md").read_text(encoding="utf-8")
    for text in (skill_text, prompt_text):
        assert "OMNI_GARDENER=1" in text
        assert "gardener_sync_odin" in text
        assert "sync Odin" in text


def test_scope_fence_allows_comparison_operators_and_blocks_real_redirects():
    repo = str(REPO_ROOT)
    out = _run_node_ts(
        f"""
const repo = {json.dumps(repo)};
const rules = fence.loadScopeRules(repo, "gardener");
const result = {{
  redir_ge_tight: fence.extractShellRedirTargets("python3 - <<'PY'\\nif score >=0.5:\\n  print('ok')\\nPY"),
  redir_ge_spaced: fence.extractShellRedirTargets("python3 -c 'print(x >= 0.5)'"),
  redir_le: fence.extractShellRedirTargets("if x <= 0.5: pass"),
  redir_arrow: fence.extractShellRedirTargets("const f = x => x + 1"),
  redir_real: fence.extractShellRedirTargets("echo hi > AGENTS.md"),
  redir_append: fence.extractShellRedirTargets("echo hi >> AGENTS.md"),
  redir_clobber: fence.extractShellRedirTargets("echo hi >| AGENTS.md"),
  redir_stderr: fence.extractShellRedirTargets("cmd 2> /tmp/err.log"),
  redir_mixed: fence.extractShellRedirTargets("echo x >=0.5 > AGENTS.md"),
  check_ge_allowed: fence.checkShellCommand("python3 - <<'PY'\\nif x >=0.5:\\n  print(1)\\nPY", repo, repo, rules, []),
  check_arrow_allowed: fence.checkShellCommand("node -e 'const f = x => x + 1; console.log(f(1))'", repo, repo, rules, []),
  check_real_blocked: fence.checkShellCommand("echo hi > AGENTS.md", repo, repo, rules, []),
  check_mixed_blocked: fence.checkShellCommand("echo x >=0.5 > AGENTS.md", repo, repo, rules, []),
}};
console.log(JSON.stringify(result));
"""
    )
    assert out["redir_ge_tight"] == []
    assert out["redir_ge_spaced"] == []
    assert out["redir_le"] == []
    assert out["redir_arrow"] == []
    assert out["redir_real"] == ["AGENTS.md"]
    assert out["redir_append"] == ["AGENTS.md"]
    assert out["redir_clobber"] == ["AGENTS.md"]
    assert out["redir_stderr"] == ["/tmp/err.log"]
    assert out["redir_mixed"] == ["AGENTS.md"]
    assert out["check_ge_allowed"] is None
    assert out["check_arrow_allowed"] is None
    assert out["check_real_blocked"] and "Omni scope fence" in out["check_real_blocked"]
    assert out["check_mixed_blocked"] and "Omni scope fence" in out["check_mixed_blocked"]


def test_scope_fence_blocks_package_installs_in_all_fenced_scopes():
    repo = str(REPO_ROOT)
    out = _run_node_ts(
        f"""
const repo = {json.dumps(repo)};
const blockedCmds = [
  "pip install torch",
  "pip3 install onnxscript",
  "pip download torch -d /tmp/_pipcheck",
  "pip --cache-dir /tmp install onnxscript",
  "uv pip install onnxscript",
  "uv --offline pip install --python ~/.cache/v/bin/python onnxscript",
  "python3 -m pip install torch",
  "/usr/local/bin/python3.12 -m pip download torch",
  "npm install left-pad",
  "brew install jq",
  "nohup env FOO=1 uv pip install onnxscript",
  "bash -c 'uv pip install onnxscript'",
];
const allowedCmds = [
  "pip list",
  "uv pip list",
  "grep 'pip install' docs/GARDENER.md",
  "echo 'never run uv pip install here'",
  "python3 -m pytest core/tests/test_gardener.py",
];
const byScope = {{}};
for (const scope of ["gardener", "soul-tree", "odin"]) {{
  const rules = fence.loadScopeRules(repo, scope);
  byScope[scope] = {{
    blocked: blockedCmds.map((cmd) => ({{ cmd, reason: fence.checkShellCommand(cmd, repo, repo, rules, []) }})),
    allowed: allowedCmds.map((cmd) => ({{ cmd, reason: fence.checkShellCommand(cmd, repo, repo, rules, []) }})),
  }};
}}
console.log(JSON.stringify(byScope));
"""
    )
    for scope in ("gardener", "soul-tree", "odin"):
        for item in out[scope]["blocked"]:
            assert item["reason"] is not None, f"{scope} did not block: {item['cmd']}"
            assert "Omni scope fence" in item["reason"]
            assert "$OMNI_GARDENER_PYTHON" in item["reason"]
        for item in out[scope]["allowed"]:
            assert item["reason"] is None, f"{scope} unexpectedly blocked {item['cmd']}: {item['reason']}"


def test_gardener_can_curate_shards_and_groups_only():
    out = _run_node_ts(
        f"""
const repo = {json.dumps(str(REPO_ROOT))};
const rules = fence.loadScopeRules(repo, "gardener");
const check = (file) => fence.checkShellCommand(`echo x > ${{file}}`, repo, repo, rules, []);
console.log(JSON.stringify({{
  shard: check("atma/soul_tree/tree/mental/languages.yaml"),
  odin: check("atma/api/utils/classifiers/router.py"),
  policy: check("atma/soul_tree/drift_policy.yaml"),
  pack: check("atma/exams/cfa.yaml"),
  groups: check("atma/soul_tree/dokim_groups.yaml"),
  engine: check("atma/api/utils/exams.py"),
  rules: check("atma/api/utils/dokim_rules.py"),
  smoke: check("atma/api/utils/classifiers/benchmark.json"),
}}));
"""
    )
    assert out["shard"] is None and out["groups"] is None
    for key in ("pack", "odin", "policy", "smoke"):
        assert "Omni scope fence" in out[key]
    assert "Omni scope fence" in out["engine"] and "Omni scope fence" in out["rules"]

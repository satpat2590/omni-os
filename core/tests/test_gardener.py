"""Validate The Gardener launcher script and Pi extension."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
GARDENER_SCRIPT = REPO_ROOT / "scripts" / "gardener"
GARDENER_TRACE_SCRIPT = REPO_ROOT / "scripts" / "gardener_trace.py"
GARDENER_EXT = REPO_ROOT / ".pi" / "extensions" / "gardener.ts"


def _run_gardener_node_ts(js_body: str, env_overrides: dict[str, str] | None = None) -> dict:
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
      return {{ shortCircuit: true, url: "data:text/javascript,export {{}};" }};
    }}
    if (specifier === "typebox") {{
      return {{
        shortCircuit: true,
        url: "data:text/javascript,const id = (x) => x; export const Type = {{ Object: id, Union: id, Literal: id, Optional: id, String: id, Number: id, Integer: id, Boolean: id, Array: id }};",
      }};
    }}
    return nextResolve(specifier, context);
  }},
}});
const mod = await import({json.dumps(str(GARDENER_EXT))});
{js_body}
"""
    env = dict(os.environ, OMNI_GARDENER_PYTHON=sys.executable, OMNI_GARDENER_HOME=str(REPO_ROOT))
    if env_overrides:
        env.update(env_overrides)
    proc = subprocess.run([node, "--input-type=module", "-e", wrapper], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    return json.loads(proc.stdout)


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
        "soul_tree_gaps",
        "soul_tree_add_nodes",
        "dharma_tasks",
        "dharma_audit",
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
    assert first.stdout.splitlines()[:2] == [str(tree.resolve()), "gardener"]
    assert str(GARDENER_EXT) in first.stdout and "omni-scope-fence.ts" in first.stdout
    assert "--continue" in first.stdout
    fresh = launch("--new")
    assert "--session-dir" in fresh.stdout and "--continue" not in fresh.stdout
    assert "--session-dir" not in launch("-p", "inspect").stdout
    assert launch("--branch", "unrelated").returncode == 2
    assert launch("--worktree", str(base)).returncode == 2
    assert launch("--worktree", str(tmp_path)).returncode == 2


def test_gardener_exports_python_and_telemetry_env_vars(tmp_path):
    base = tmp_path / "base"
    tree = tmp_path / "linked"
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$OMNI_GARDENER_PYTHON" "$ATMA_PYTHON" "$OMNI_PYTHON" "$OMNI_GARDENER_TELEMETRY_DIR"\n',
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)
    fake_gardener_py = tmp_path / "gardener-py"
    fake_gardener_py.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_gardener_py.chmod(0o755)

    subprocess.run(["git", "init", "-b", "main", str(base)], check=True)
    yaml = base / "atma/soul_tree/omni_soul_tree.yaml"
    yaml.parent.mkdir(parents=True)
    yaml.write_text("nodes: []", encoding="utf-8")
    subprocess.run(["git", "-C", str(base), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(base), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture"],
        check=True,
    )

    # Without core/.venv/bin/python -> OMNI_PYTHON falls back to OMNI_GARDENER_PYTHON.
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"ATMA_PYTHON", "OMNI_PYTHON", "OMNI_GARDENER_TELEMETRY_DIR"}
    }
    env.update(
        OMNI_DEV_ROOT=str(base),
        OMNI_HOST_ENV=str(tmp_path / "missing"),
        OMNI_GARDENER_WORKTREE=str(tree),
        OMNI_GARDENER_PYTHON=str(fake_gardener_py),
        PI_BIN=str(fake_pi),
    )
    res_fallback = subprocess.run([str(GARDENER_SCRIPT), "-p", "hi"], env=env, capture_output=True, text=True, check=False)
    assert res_fallback.returncode == 0, res_fallback.stderr
    g_py, atma_py, omni_py, telem_dir = res_fallback.stdout.splitlines()
    assert g_py == str(fake_gardener_py)
    assert atma_py == str(fake_gardener_py)
    assert omni_py == str(fake_gardener_py)
    assert telem_dir == str(Path.home() / ".local/share/omni/gardener/traces")

    # With executable core/.venv/bin/python -> OMNI_PYTHON prefers core/.venv/bin/python.
    core_py = base / "core/.venv/bin/python"
    core_py.parent.mkdir(parents=True)
    core_py.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    core_py.chmod(0o755)
    custom_traces = tmp_path / "custom-traces"
    env["OMNI_GARDENER_TELEMETRY_DIR"] = str(custom_traces)
    res_core = subprocess.run([str(GARDENER_SCRIPT), "-p", "hi"], env=env, capture_output=True, text=True, check=False)
    assert res_core.returncode == 0, res_core.stderr
    g_py2, atma_py2, omni_py2, telem_dir2 = res_core.stdout.splitlines()
    assert g_py2 == str(fake_gardener_py)
    assert atma_py2 == str(fake_gardener_py)
    assert omni_py2 == str(core_py)
    assert telem_dir2 == str(custom_traces)


def test_gardener_extension_telemetry_emission_and_context_guidance(tmp_path):
    assert GARDENER_TRACE_SCRIPT.is_file()
    telem_dir = tmp_path / "traces"
    secret_token = "sk" + "-or-v1-" + ("0" * 24)
    out = _run_gardener_node_ts(
        f"""
const handlers = new Map();
const pi = {{
  on(event, fn) {{
    if (!handlers.has(event)) handlers.set(event, []);
    handlers.get(event).push(fn);
  }},
  registerTool() {{}},
}};
mod.default(pi);
async function emit(name, event, ctx) {{
  for (const fn of handlers.get(name) || []) {{
    await fn(event, ctx);
  }}
}}
const ctx = {{
  cwd: {json.dumps(str(REPO_ROOT))},
  model: {{ id: "deepseek/deepseek-v4.1-flash-1214", provider: "openrouter" }},
  ui: {{ setStatus() {{}} }},
  sessionManager: {{
    getSessionId: () => "sess-telemetry-test",
    getSessionFile: () => "/tmp/fake.session.jsonl",
  }},
}};
await emit("session_start", {{ type: "session_start", reason: "startup" }}, ctx);
await emit("tool_execution_start", {{ type: "tool_execution_start", toolCallId: "c1", toolName: "soul_tree_inspect", args: {{ mode: "summary" }} }}, ctx);
await emit("tool_result", {{ type: "tool_result", toolCallId: "c1", toolName: "soul_tree_inspect", isError: false, content: [{{ type: "text", text: "ok total=167 OPENROUTER_API_KEY={secret_token}" }}] }}, ctx);
await emit("tool_execution_end", {{ type: "tool_execution_end", toolCallId: "c1", toolName: "soul_tree_inspect", isError: false, durationMs: 12, result: {{ content: [{{ type: "text", text: "ok" }}] }} }}, ctx);
// Simulate a fence-blocked bash call where Pi skips tool_result and only fires tool_execution_start + tool_execution_end.
await emit("tool_execution_start", {{ type: "tool_execution_start", toolCallId: "c2", toolName: "bash", args: {{ command: "uv pip install onnxscript" }} }}, ctx);
await emit("tool_execution_end", {{ type: "tool_execution_end", toolCallId: "c2", toolName: "bash", isError: true, result: {{ content: [{{ type: "text", text: "Omni scope fence (gardener): package installation (uv pip install) is forbidden in fenced scopes. Use the pre-installed $OMNI_GARDENER_PYTHON environment instead." }}] }} }}, ctx);
await emit("turn_end", {{
  type: "turn_end",
  turnIndex: 0,
  message: {{
    role: "assistant",
    model: "deepseek/deepseek-v4.1-flash-1214",
    provider: "openrouter",
    stopReason: "stop",
    durationMs: 450,
    usage: {{ input: 1000, output: 120, cacheRead: 200, cacheWrite: 0, reasoning: 10, totalTokens: 1320, cost: {{ total: 0.00042 }} }},
  }},
  toolResults: [],
}}, ctx);
const ctxPrompt = mod.formatGardenerContext({json.dumps(str(REPO_ROOT))}, "Unaudited");
console.log(JSON.stringify({{ ctxPrompt }}));
""",
        env_overrides={
            "OMNI_GARDENER": "1",
            "OMNI_SCOPE": "gardener",
            "OMNI_GARDENER_TELEMETRY_DIR": str(telem_dir),
            "OMNI_GARDENER_BRANCH": "agent/pi/gardener-soul-tree",
        },
    )

    prompt = out["ctxPrompt"]
    assert "gardener_sync_odin" in prompt
    assert "sync Odin" in prompt
    assert "ATMA_PYTHON" in prompt
    assert "OMNI_GARDENER_PYTHON" in prompt
    assert "OMNI_PYTHON" in prompt

    telem_file = telem_dir / "sess-telemetry-test.telemetry.jsonl"
    index_file = telem_dir / "index.jsonl"
    assert telem_file.is_file()
    assert index_file.is_file()

    raw_telem = telem_file.read_text(encoding="utf-8")
    assert secret_token not in raw_telem
    assert "[REDACTED]" in raw_telem

    events = [json.loads(line) for line in raw_telem.splitlines() if line.strip()]
    event_types = [e["event"] for e in events]
    assert event_types == ["session_start", "tool_call", "tool_result", "tool_call", "tool_result", "fence_block", "turn_end"]
    fence_ev = next(e for e in events if e["event"] == "fence_block")
    assert fence_ev["toolName"] == "bash"
    assert "Omni scope fence" in fence_ev["reason"]
    turn_ev = next(e for e in events if e["event"] == "turn_end")
    assert turn_ev["cost_usd"] == pytest.approx(0.00042)
    assert turn_ev["tokens"]["total"] == 1320

    index_rows = [json.loads(line) for line in index_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(index_rows) == 1
    assert index_rows[0]["session_id"] == "sess-telemetry-test"
    assert index_rows[0]["turns"] == 1
    assert index_rows[0]["tool_calls"] == 2
    assert index_rows[0]["tool_errors"] == 1
    assert index_rows[0]["fence_blocks"] == 1
    assert index_rows[0]["cost_usd"] == pytest.approx(0.00042)

    # Verify `gardener trace` CLI reads the emitted telemetry file cleanly.
    cli_env = {**os.environ, "OMNI_GARDENER_TELEMETRY_DIR": str(telem_dir), "OMNI_HOST_ENV": str(tmp_path / "missing")}
    latest = subprocess.run([str(GARDENER_SCRIPT), "trace", "latest", "--json"], env=cli_env, capture_output=True, text=True, check=False)
    assert latest.returncode == 0, latest.stderr
    parsed = json.loads(latest.stdout)
    assert parsed["format"] == "telemetry"
    assert parsed["session_id"] == "sess-telemetry-test"
    assert parsed["turns"] == 1
    assert parsed["tool_calls"] == 2
    assert parsed["tool_errors"] == 1
    assert parsed["fence_blocks"] == 1
    assert parsed["cost_usd"] == pytest.approx(0.00042)


def test_gardener_trace_cli_fallback_to_pi_session_jsonl_and_subcommands(tmp_path):
    base = tmp_path / "base"
    tree = tmp_path / "linked"
    subprocess.run(["git", "init", "-b", "main", str(base)], check=True)
    yaml = base / "atma/soul_tree/omni_soul_tree.yaml"
    yaml.parent.mkdir(parents=True)
    yaml.write_text("nodes: []", encoding="utf-8")
    subprocess.run(["git", "-C", str(base), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(base), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "fixture"],
        check=True,
    )
    subprocess.run(["git", "-C", str(base), "worktree", "add", "-b", "agent/pi/gardener-soul-tree", str(tree), "HEAD"], check=True)
    git_dir = Path(subprocess.check_output(["git", "-C", str(tree), "rev-parse", "--absolute-git-dir"], text=True).strip())
    sessions_dir = git_dir / "gardener-sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "2026-12-16T03-27-29-182Z_demo-session.jsonl"
    session_lines = [
        {"type": "session", "version": 3, "id": "demo-session", "timestamp": "2026-12-16T03:27:29.182Z", "cwd": str(tree)},
        {"type": "model_change", "provider": "openrouter", "modelId": "deepseek/deepseek-v4.1-flash-1214", "timestamp": "2026-12-16T03:27:29.200Z"},
        {
            "type": "message",
            "timestamp": "2026-12-16T03:27:31.000Z",
            "message": {
                "role": "assistant",
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "provider": "openrouter",
                "content": [{"type": "toolCall", "id": "call_1", "name": "bash", "arguments": {"command": "uv pip install foo"}}],
                "usage": {"input": 500, "output": 50, "cacheRead": 0, "totalTokens": 550, "cost": {"total": 0.0001}},
            },
        },
        {
            "type": "message",
            "timestamp": "2026-12-16T03:27:31.100Z",
            "message": {
                "role": "toolResult",
                "toolCallId": "call_1",
                "toolName": "bash",
                "isError": True,
                "content": [{"type": "text", "text": "Omni scope fence (gardener): package installation (uv pip install) is forbidden"}],
            },
        },
        {
            "type": "message",
            "timestamp": "2026-12-16T03:27:32.000Z",
            "message": {
                "role": "assistant",
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "provider": "openrouter",
                "content": [{"type": "toolCall", "id": "call_2", "name": "bash", "arguments": {"command": "echo retry"}}],
                "usage": {"input": 600, "output": 60, "cacheRead": 100, "totalTokens": 760, "cost": {"total": 0.0002}},
            },
        },
    ]
    session_file.write_text("\n".join(json.dumps(r) for r in session_lines) + "\n", encoding="utf-8")

    empty_telem = tmp_path / "empty-traces"
    env = {
        **os.environ,
        "OMNI_DEV_ROOT": str(base),
        "OMNI_GARDENER_WORKTREE": str(tree),
        "OMNI_GARDENER_TELEMETRY_DIR": str(empty_telem),
        "OMNI_HOST_ENV": str(tmp_path / "missing"),
    }

    latest_json = subprocess.run([str(GARDENER_SCRIPT), "trace", "latest", "--json"], env=env, capture_output=True, text=True, check=False)
    assert latest_json.returncode == 0, latest_json.stderr
    data = json.loads(latest_json.stdout)
    assert data["format"] == "pi_session"
    assert data["session_id"] == "demo-session"
    assert data["turns"] == 2
    assert data["tool_calls"] == 2
    assert data["tool_errors"] == 1
    assert data["fence_blocks"] == 1
    assert data["retries"] == 1
    assert data["tokens"]["total"] == 1310
    assert data["cost_usd"] == pytest.approx(0.0003)

    listed = subprocess.run([str(GARDENER_SCRIPT), "trace", "list", "--json"], env=env, capture_output=True, text=True, check=False)
    assert listed.returncode == 0, listed.stderr
    assert len(json.loads(listed.stdout)) == 1

    stats = subprocess.run([str(GARDENER_SCRIPT), "trace", "stats", "--json"], env=env, capture_output=True, text=True, check=False)
    assert stats.returncode == 0, stats.stderr
    stats_data = json.loads(stats.stdout)
    assert stats_data["sessions"] == 1
    assert stats_data["fence_blocks"] == 1
    assert stats_data["cost_usd"] == pytest.approx(0.0003)

    direct = subprocess.run([str(GARDENER_SCRIPT), "trace", str(session_file)], env=env, capture_output=True, text=True, check=False)
    assert direct.returncode == 0, direct.stderr
    assert "Gardener Trace: demo-session (pi_session)" in direct.stdout
    assert "fence_blocks=1" in direct.stdout


def test_gardener_theme_json_is_valid_and_green():
    theme_path = REPO_ROOT / ".pi" / "themes" / "gardener.json"
    assert theme_path.is_file()
    theme = json.loads(theme_path.read_text(encoding="utf-8"))
    assert theme["name"] == "gardener"
    assert theme["appearance"] == "dark"
    assert isinstance(theme.get("vars"), dict) and "emerald" in theme["vars"]
    colors = theme.get("colors") or {}
    for required in ("accent", "border", "borderAccent", "success", "error", "warning", "text", "muted", "dim", "bashMode"):
        assert required in colors, f"missing required theme color {required}"


def test_gardener_dharma_tasks_mock_and_header_rendering(tmp_path):
    mock_file = tmp_path / "mock_dharma.json"
    mock_file.write_text(
        json.dumps({
            "tasks": [
                {"id": 1, "title": "Cut dovetail joints", "category": "unclassified", "tags": []},
                {"id": 2, "title": "Run 5k tempo", "category": "physical", "tags": [{"name": "Running"}]},
                {"id": 3, "title": "[TEST] ignore me", "category": "unclassified", "tags": []},
                {"id": 4, "title": "Buy soap", "category": "errand", "tags": []},
            ]
        }),
        encoding="utf-8",
    )
    out = _run_gardener_node_ts(
        f"""
const all = mod.loadDharmaTasks({json.dumps(str(REPO_ROOT))}, {{ filter: "all" }});
const unc = mod.loadDharmaTasks({json.dumps(str(REPO_ROOT))}, {{ filter: "unclassified" }});
const withSamples = mod.loadDharmaTasks({json.dumps(str(REPO_ROOT))}, {{ filter: "all", include_samples: true }});
const banner = mod.buildGardenerHeaderLines(
  {{ fg: (_role, text) => text }},
  {{ nodeCount: 167, branch: "main", deltaTag: "+12 vs snap", auditState: "Unaudited" }},
);
console.log(JSON.stringify({{ all, unc, withSamples, banner }}));
""",
        env_overrides={"OMNI_GARDENER_DHARMA_MOCK": str(mock_file)},
    )
    assert out["all"]["source"] == "mock"
    assert out["all"]["returned"] == 3  # excludes [TEST]
    assert out["unc"]["returned"] == 1
    assert out["unc"]["tasks"][0]["title"] == "Cut dovetail joints"
    assert out["withSamples"]["returned"] == 4
    banner_text = "\n".join(out["banner"])
    assert "Atma Soul Tree Curator" in banner_text
    assert "167 nodes" in banner_text


def test_gardener_launcher_uses_green_theme_in_interactive_mode(tmp_path):
    base = tmp_path / "base"
    tree = tmp_path / "wt"
    subprocess.run(["git", "init", "-q", "-b", "main", str(base)], check=True)
    subprocess.run(["git", "-C", str(base), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(base), "config", "user.email", "test@example.invalid"], check=True)
    (base / "atma" / "soul_tree").mkdir(parents=True)
    (base / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(base), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(base), "commit", "-q", "-m", "init"], check=True)

    fake_pi = tmp_path / "fake-pi"
    fake_pi.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    fake_pi.chmod(0o755)
    env = {
        **os.environ,
        "OMNI_DEV_ROOT": str(base),
        "OMNI_GARDENER_WORKTREE": str(tree),
        "OMNI_HOST_ENV": str(tmp_path / "missing"),
        "PI_BIN": str(fake_pi),
    }
    interactive = subprocess.run([str(GARDENER_SCRIPT)], env=env, capture_output=True, text=True, check=False)
    assert interactive.returncode == 0, interactive.stderr
    assert "--use-theme" in interactive.stdout.splitlines()
    assert "gardener" in interactive.stdout.splitlines()

    headless = subprocess.run([str(GARDENER_SCRIPT), "-p", "hi"], env=env, capture_output=True, text=True, check=False)
    assert headless.returncode == 0, headless.stderr
    assert "--use-theme" not in headless.stdout.splitlines()


def test_gardener_tui_session_start_renders_header_without_error(tmp_path):
    telem_dir = tmp_path / "traces"
    out = _run_gardener_node_ts(
        f"""
const handlers = new Map();
const commands = new Map();
const pi = {{
  on(event, fn) {{
    if (!handlers.has(event)) handlers.set(event, []);
    handlers.get(event).push(fn);
  }},
  registerTool() {{}},
  registerCommand(name, def) {{ commands.set(name, def); }},
}};
mod.default(pi);
let headerFactory = null;
let footerFactory = null;
let statusText = "";
let titleText = "";
const ctx = {{
  cwd: {json.dumps(str(REPO_ROOT))},
  mode: "tui",
  model: {{ id: "deepseek/deepseek-v4.1-flash-1214", provider: "openrouter" }},
  ui: {{
    setStatus(_id, text) {{ statusText = text; }},
    setHeader(factory) {{ headerFactory = factory; }},
    setFooter(factory) {{ footerFactory = factory; }},
    setTitle(text) {{ titleText = text; }},
    notify() {{}},
  }},
  sessionManager: {{
    getSessionId: () => "sess-tui-header",
    getSessionFile: () => "/tmp/fake-tui.jsonl",
    getBranch: () => [
      {{
        type: "message",
        message: {{
          role: "assistant",
          usage: {{ input: 1500, output: 250, cost: {{ total: 0.012 }} }},
        }},
      }},
    ],
  }},
}};
for (const fn of handlers.get("session_start") || []) {{
  await fn({{ type: "session_start", reason: "startup" }}, ctx);
}}
const fakeTheme = {{ fg: (_role, text) => text }};
const renderedHeader80 = headerFactory ? headerFactory(null, fakeTheme).render(80) : null;
const renderedHeader120 = headerFactory ? headerFactory(null, fakeTheme).render(120) : null;
const footerComponent = footerFactory ? footerFactory(null, fakeTheme, {{ getGitBranch: () => "agent/pi/gardener-soul-tree", onBranchChange: () => () => {{}} }}) : null;
const renderedFooter = footerComponent ? footerComponent.render(120) : null;
console.log(JSON.stringify({{
  hasHeaderCommand: commands.has("gardener-header"),
  hasMenuCommand: commands.has("menu"),
  statusText,
  titleText,
  renderedHeader80,
  renderedHeader120,
  renderedFooter,
  maxHeader80Width: renderedHeader80 ? Math.max(...renderedHeader80.map(l => mod.visibleWidth(l))) : 999,
  maxFooterWidth: renderedFooter ? Math.max(...renderedFooter.map(l => mod.visibleWidth(l))) : 999,
}}));
""",
        env_overrides={
            "OMNI_GARDENER": "1",
            "OMNI_SCOPE": "gardener",
            "OMNI_GARDENER_NO_MENU": "1",
            "OMNI_GARDENER_TELEMETRY_DIR": str(telem_dir),
            "OMNI_GARDENER_BRANCH": "agent/pi/gardener-soul-tree",
        },
    )
    assert out["hasHeaderCommand"] is True
    assert out["hasMenuCommand"] is True
    assert "Gardener |" in out["statusText"]
    assert "The Gardener" in out["titleText"]
    assert isinstance(out["renderedHeader120"], list) and len(out["renderedHeader120"]) >= 6
    assert out["maxHeader80Width"] <= 80
    assert out["maxFooterWidth"] <= 120
    joined = "\n".join(out["renderedHeader120"])
    assert "Atma Soul Tree Curator" in joined
    assert "nodes" in joined
    assert "Atma:" in joined
    assert isinstance(out["renderedFooter"], list) and len(out["renderedFooter"]) == 1
    footer_line = out["renderedFooter"][0]
    assert "🌿 Gardener" in footer_line
    assert "↑1.5k ↓250 $0.012" in footer_line
    assert "deepseek-v4.1-flash-1214" in footer_line
    assert "(agent/pi/gardener-soul-tree)" in footer_line


def test_gardener_header_and_footer_fit_all_terminal_widths():
    out = _run_gardener_node_ts(
        """
const fakeTheme = { fg: (_role, text) => `\\x1b[32m${text}\\x1b[0m` };
const headerInfo = {
  nodeCount: 250,
  roots: { physical: 60, mental: 95, financial: 55, social: 40 },
  branch: "agent/pi/gardener-soul-tree-super-long-branch-name",
  deltaTag: "+83/-0 vs wave2-retrain",
  auditState: "Audited: PASS",
  atmaTarget: "Prod",
  dirtyCount: 2,
};
const footerInfo = {
  nodeCount: 250,
  atmaTarget: "Prod",
  inputTokens: 12400,
  outputTokens: 3200,
  costUsd: 0.045,
  modelId: "openrouter/deepseek/deepseek-v4.1-flash-1214",
  branch: "agent/pi/gardener-soul-tree",
};
const widths = [60, 80, 120, 160];
const results = widths.map((w) => {
  const hLines = mod.buildGardenerHeaderLines(fakeTheme, headerInfo, w);
  const fLines = mod.buildGardenerFooterLines(fakeTheme, footerInfo, w);
  return {
    width: w,
    headerMax: Math.max(...hLines.map((l) => mod.visibleWidth(l))),
    footerMax: Math.max(...fLines.map((l) => mod.visibleWidth(l))),
    headerPlain: mod.stripAnsi(hLines.join("\\n")),
    footerPlain: mod.stripAnsi(fLines.join("\\n")),
  };
});
console.log(JSON.stringify({ results }));
""",
    )
    for row in out["results"]:
        w = row["width"]
        assert row["headerMax"] <= w, f"header overflow at width {w}: {row['headerMax']}"
        assert row["footerMax"] <= w, f"footer overflow at width {w}: {row['footerMax']}"
        assert "250 nodes" in row["headerPlain"]
        assert "Atma: [Prod]" in row["headerPlain"]
        assert "🌿 Gardener" in row["footerPlain"]
        if w >= 80:
            assert "P:60 M:95 F:55 S:40" in row["headerPlain"]
            assert "↑12.4k ↓3.2k $0.045" in row["footerPlain"]


def test_gardener_detect_active_atma_target_variants(tmp_path):
    mock_file = tmp_path / "mock.json"
    mock_file.write_text("[]", encoding="utf-8")
    fake_uat = tmp_path / "uat-cli"
    fake_uat.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_uat.chmod(0o755)
    missing_uat = tmp_path / "no-such-uat-cli"

    def probe(env_overrides: dict[str, str]):
        base_env = {
            "OMNI_GARDENER_DHARMA_MOCK": "",
            "OMNI_GARDENER_DHARMA_CMD": "",
            "ATMA_DATABASE_URL": "",
            "OMNI_UAT_CLI": str(missing_uat),
            "OMNI_PERSONAL_USER": "",
        }
        base_env.update(env_overrides)
        return _run_gardener_node_ts(
            f"console.log(JSON.stringify(mod.detectActiveAtmaTarget({json.dumps(str(REPO_ROOT))})));",
            env_overrides=base_env,
        )

    assert probe({"OMNI_GARDENER_DHARMA_MOCK": str(mock_file)})["badge"] == "Mock"
    assert probe({"OMNI_GARDENER_DHARMA_CMD": "echo '[]'"})["badge"] == "Prod"
    assert probe({"ATMA_DATABASE_URL": "postgresql://prod.example.invalid/atma"}) == {
        "kind": "prod",
        "badge": "Prod",
        "source": "atma-prod",
        "cliBin": str(REPO_ROOT / "atma" / "bin" / "atma"),
    }
    assert probe({"OMNI_UAT_CLI": str(fake_uat)})["badge"] == "UAT"
    assert probe({"OMNI_UAT_CLI": str(fake_uat)})["source"] == "omni-uat"
    assert probe({"ATMA_DATABASE_URL": "postgresql://localhost:5434/omni_uat", "OMNI_UAT_CLI": str(fake_uat)})["badge"] == "UAT"
    assert probe({})["badge"] == "Local"
    assert probe({})["source"] == "atma-cli"

    current_user = subprocess.check_output(["whoami"], text=True).strip()
    assert probe({
        "ATMA_DATABASE_URL": "postgresql://prod.example.invalid/atma",
        "OMNI_PERSONAL_USER": current_user,
    })["badge"] == "Local"


def test_gardener_startup_menu_component_and_command_actions(tmp_path):
    telem_dir = tmp_path / "traces"
    out = _run_gardener_node_ts(
        f"""
const handlers = new Map();
const commands = new Map();
const userMessages = [];
const customMessages = [];
const notifications = [];
const pi = {{
  on(event, fn) {{
    if (!handlers.has(event)) handlers.set(event, []);
    handlers.get(event).push(fn);
  }},
  registerTool() {{}},
  registerCommand(name, def) {{ commands.set(name, def); }},
  sendUserMessage(msg) {{ userMessages.push(msg); }},
  sendMessage(msg) {{ customMessages.push(msg); }},
}};
mod.default(pi);

// 1. Verify shouldShowStartupMenu gating rules
const gateTui = mod.shouldShowStartupMenu({{ mode: "tui" }}, {{ reason: "startup" }});
const gatePrint = mod.shouldShowStartupMenu({{ mode: "print" }}, {{ reason: "startup" }});
const gateReload = mod.shouldShowStartupMenu({{ mode: "tui" }}, {{ reason: "reload" }});

// 2. Verify menu component rendering, navigation, and keyboard shortcuts
const fakeTheme = {{ fg: (_role, text) => text }};
const info = {{
  nodeCount: 167,
  roots: {{ physical: 31, mental: 94, financial: 27, social: 15 }},
  branch: "agent/pi/gardener-soul-tree",
  deltaTag: "+30/-0 vs wave1-stem",
  auditState: "Unaudited",
  atmaTarget: "UAT",
}};
let chosenNav = null;
const comp = mod.createGardenerMenuComponent(fakeTheme, info, (c) => {{ chosenNav = c; }});
const lines80 = comp.render(80);
const maxMenuWidth = Math.max(...lines80.map((l) => mod.visibleWidth(l)));
comp.handleInput("\\x1b[B"); // move down to item 2 (sweep)
comp.handleInput("\\r");      // confirm

let chosenKey4 = null;
const comp2 = mod.createGardenerMenuComponent(fakeTheme, info, (c) => {{ chosenKey4 = c; }});
comp2.handleInput("4");

let chosenEsc = "sentinel";
const comp3 = mod.createGardenerMenuComponent(fakeTheme, info, (c) => {{ chosenEsc = c; }});
comp3.handleInput("\\x1b");

// 3. Invoke /menu command with synthetic choices: sweep, sync, traces
const menuCmd = commands.get("menu");
for (const simulated of ["sweep", "sync", "traces"]) {{
  const ctx = {{
    cwd: {json.dumps(str(REPO_ROOT))},
    mode: "tui",
    ui: {{
      custom: async () => simulated,
      setStatus() {{}},
      notify(msg, lvl) {{ notifications.push({{ msg, lvl }}); }},
    }},
  }};
  await menuCmd.handler("", ctx);
}}

// 4. Verify session_start opens startup menu asynchronously in TUI mode (and not in headless)
let tuiCustomCalled = 0;
let headlessCustomCalled = 0;
for (const fn of handlers.get("session_start") || []) {{
  await fn({{ type: "session_start", reason: "startup" }}, {{
    cwd: {json.dumps(str(REPO_ROOT))},
    mode: "print",
    ui: {{ setStatus() {{}}, custom: async () => {{ headlessCustomCalled += 1; return null; }} }},
    sessionManager: {{ getSessionId: () => "headless-1", getSessionFile: () => "/tmp/h.jsonl" }},
  }});
  await fn({{ type: "session_start", reason: "startup" }}, {{
    cwd: {json.dumps(str(REPO_ROOT))},
    mode: "tui",
    ui: {{
      setStatus() {{}},
      setHeader() {{}},
      setFooter() {{}},
      setTitle() {{}},
      notify() {{}},
      custom: async () => {{ tuiCustomCalled += 1; return "chat"; }},
    }},
    sessionManager: {{ getSessionId: () => "tui-1", getSessionFile: () => "/tmp/t.jsonl" }},
  }});
}}
await new Promise((r) => setTimeout(r, 150));

console.log(JSON.stringify({{
  gateTui,
  gatePrint,
  gateReload,
  maxMenuWidth,
  menuJoined: lines80.join("\\n"),
  chosenNav,
  chosenKey4,
  chosenEsc,
  userMessages,
  customMessages,
  notifications,
  tuiCustomCalled,
  headlessCustomCalled,
}}));
""",
        env_overrides={
            "OMNI_GARDENER": "1",
            "OMNI_SCOPE": "gardener",
            "OMNI_GARDENER_HOME": str(REPO_ROOT),
            "OMNI_GARDENER_NO_MENU": "0",
            "OMNI_GARDENER_TELEMETRY_DIR": str(telem_dir),
        },
    )
    assert out["gateTui"] is True
    assert out["gatePrint"] is False
    assert out["gateReload"] is False
    assert out["maxMenuWidth"] <= 80
    assert "THE GARDENER · QUICK START" in out["menuJoined"]
    assert "P:31 M:94 F:27 S:15" in out["menuJoined"]
    assert "Atma: [UAT]" in out["menuJoined"]
    assert out["chosenNav"] == "sweep"
    assert out["chosenKey4"] == "sync"
    assert out["chosenEsc"] is None
    assert len(out["userMessages"]) == 2
    assert "dharma_tasks" in out["userMessages"][0]
    assert out["userMessages"][1] == "sync Odin"
    assert any(m["customType"] == "gardener-traces" for m in out["customMessages"])
    assert out["headlessCustomCalled"] == 0
    assert out["tuiCustomCalled"] == 1


def test_gardener_launcher_no_menu_and_headless_env_flag(tmp_path):
    base = tmp_path / "base"
    tree = tmp_path / "wt"
    subprocess.run(["git", "init", "-q", "-b", "main", str(base)], check=True)
    subprocess.run(["git", "-C", str(base), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(base), "config", "user.email", "test@example.invalid"], check=True)
    (base / "atma" / "soul_tree").mkdir(parents=True)
    (base / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(base), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(base), "commit", "-q", "-m", "init"], check=True)

    fake_pi = tmp_path / "fake-pi"
    fake_pi.write_text('#!/bin/sh\nprintf "NO_MENU=%s\\n" "${OMNI_GARDENER_NO_MENU:-}"\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    fake_pi.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "OMNI_GARDENER_NO_MENU"}
    env.update(
        OMNI_DEV_ROOT=str(base),
        OMNI_GARDENER_WORKTREE=str(tree),
        OMNI_HOST_ENV=str(tmp_path / "missing"),
        PI_BIN=str(fake_pi),
    )

    normal = subprocess.run([str(GARDENER_SCRIPT)], env=env, capture_output=True, text=True, check=False)
    assert normal.returncode == 0, normal.stderr
    assert "NO_MENU=" in normal.stdout.splitlines()

    no_menu = subprocess.run([str(GARDENER_SCRIPT), "--no-menu"], env=env, capture_output=True, text=True, check=False)
    assert no_menu.returncode == 0, no_menu.stderr
    assert "NO_MENU=1" in no_menu.stdout.splitlines()
    assert "--no-menu" not in no_menu.stdout.splitlines()

    headless = subprocess.run([str(GARDENER_SCRIPT), "-p", "hi"], env=env, capture_output=True, text=True, check=False)
    assert headless.returncode == 0, headless.stderr
    assert "NO_MENU=1" in headless.stdout.splitlines()


def _inspect_tree(root, mode, query):
    return _run_gardener_node_ts(
        f"""
let inspect;
mod.default({{
  on() {{}},
  registerTool(tool) {{ if (tool.name === "soul_tree_inspect") inspect = tool; }},
}});
const result = await inspect.execute("test", {json.dumps(dict(mode=mode, query=query))},
  undefined, undefined, {{ cwd: {json.dumps(str(root))} }});
console.log(result.content[0].text);
""",
        {"OMNI_GARDENER": "1", "OMNI_SCOPE": "gardener", "OMNI_GARDENER_SUBAGENT": "0"},
    )


def test_gardener_inspect_reads_multiline_yaml(tmp_path):
    tree = tmp_path / "atma/soul_tree"
    tree.mkdir(parents=True)
    (tree / "omni_soul_tree.yaml").write_text("""shards: [branch.yaml]
nodes:
  - id: mental/art
    description: Plain text
      across lines
""")
    (tree / "branch.yaml").write_text("""nodes:
  - id: mental/art/paint
    name: Painting
    category: mental
    parent: mental/art
    description: 'An artist''s study:
      ultramarine and ochre.'
    examples: [mix, paint]
    tag_dependencies: [mental/art]
  - id: mental/art/draw
    description: >-
      Pencil
      shading
  - id: mental/art/print
    description: |-
      First
      second
""")
    nodes = _inspect_tree(tmp_path, "branch", "mental/art")["nodes"]
    assert [n["description"] for n in nodes] == [
        "Plain text across lines", "An artist's study: ultramarine and ochre.",
        "Pencil shading", "First\nsecond",
    ]
    paint = nodes[1]
    assert (paint["name"], paint["category"], paint["parent"]) == ("Painting", "mental", "mental/art")
    assert paint["exampleCount"] == 2 and paint["hasDependencies"]
    assert _inspect_tree(tmp_path, "search", "ochre ULTRAMARINE")["nodes"] == [paint]
    assert _inspect_tree(tmp_path, "search", "ultramarine pencil")["nodes"] == []


def test_gardener_sees_second_homes_rubrics_and_examples():
    yoga = _inspect_tree(REPO_ROOT, "node", "physical/movement/yoga")
    assert yoga["secondHome"] == "mental/mindfulness-and-focus"
    assert yoga["examples"] and yoga["excludes"]
    styles = {n["id"]: n for n in _inspect_tree(REPO_ROOT, "branch", "physical/movement/yoga/")["nodes"]}
    # a style inherits Yoga's second home unless it names its own
    assert styles["physical/movement/yoga/vinyasa-and-power-yoga"]["secondHome"] == "mental/mindfulness-and-focus"
    assert "examples" not in styles["physical/movement/yoga/vinyasa-and-power-yoga"]


def test_gardener_context_survives_unfinished_yaml(tmp_path):
    tree = tmp_path / "atma/soul_tree"
    tree.mkdir(parents=True)
    (tree / "omni_soul_tree.yaml").write_text("nodes: [")
    result = _run_gardener_node_ts(
        f'console.log(JSON.stringify({{prompt: mod.formatGardenerContext({json.dumps(str(tmp_path))}, "Unaudited")}}));'
    )
    assert "Live Tree unavailable" in result["prompt"]


def test_gardener_inspect_matches_current_shard():
    shard = REPO_ROOT / "atma/soul_tree/tree/mental/arts-and-visual-craft.yaml"
    node = yaml.safe_load(shard.read_text(encoding="utf-8"))["nodes"][0]
    actual = _inspect_tree(REPO_ROOT, "node", node["id"])
    assert actual["description"] == node["description"]
    assert actual["exampleCount"] == len(node["examples"])


def test_gardener_shows_the_proof_dokim_would_use():
    groups = yaml.safe_load((REPO_ROOT / "atma/soul_tree/dokim_groups.yaml").read_text(encoding="utf-8"))["groups"]
    tree_dir = REPO_ROOT / "atma/soul_tree"
    tree_doc = yaml.safe_load((tree_dir / "omni_soul_tree.yaml").read_text(encoding="utf-8"))
    raw_nodes = list(tree_doc.get("nodes") or [])
    for rel in tree_doc.get("shards") or []:
        raw_nodes.extend(yaml.safe_load((tree_dir / rel).read_text(encoding="utf-8")).get("nodes") or [])
    nodes = [n["id"] for n in raw_nodes]
    claimed = {node: (f"none ({g['name']})" if g["rule"] is None else f"{g['proof']}: {g['name']}")
               for g in groups for node in g["nodes"]}

    def expected(node):
        while "/" in node:
            if node in claimed:
                return claimed[node]
            node = node.rsplit("/", 1)[0]
        return "none"

    shown = _run_gardener_node_ts(
        f"const proof = mod.loadProof({json.dumps(str(REPO_ROOT))});"
        f"console.log(JSON.stringify(Object.fromEntries({json.dumps(nodes)}.map((id) => [id, proof(id)]))));"
    )
    assert shown == {node: expected(node) for node in nodes}


@pytest.fixture
def gardener_review(tmp_path):
    """Exercise the registered tools with local evidence and a stand-in Pi process."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-q", "--allow-empty", "-m", "baseline"], cwd=tmp_path, check=True,
    )
    (tmp_path / "scripts").mkdir()
    for check in ("hygiene.py", "check_trailers.py"):
        (tmp_path / "scripts" / check).touch()
    (tmp_path / "scripts/gardener_sync.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "if len(sys.argv) > 1: Path('sync-args').write_text(' '.join(sys.argv[1:]))\n"
        "print(Path('fingerprint').read_text())\n"
    )
    (tmp_path / "fingerprint").write_text("initial")
    atma = tmp_path / "atma/bin/atma"
    atma.parent.mkdir(parents=True)
    atma.write_text("""#!/bin/sh
case "$2" in
  validate) echo '{"node_count":1}' ;;
  audit) echo '{"strict_passed":true,"diagnostics":{"semantic_audit":{"enabled":true,"available":true,"nodes_embedded":1}}}' ;;
  drift) echo '{"action":"none"}' ;;
  expand-check) echo '{"passed":true}' ;;
  *) exit 1 ;;
esac
""")
    atma.chmod(0o755)
    pi = tmp_path / "pi"
    pi.write_text("""#!/bin/sh
cat >/dev/null
env | cut -d= -f1 > reviewer-keys
printf '%s\\n' "$OPENROUTER_API_KEY" "$OMNI_SCOPE" "$OMNI_GARDENER_SUBAGENT" > reviewer-markers
if test -f change-during-review; then echo changed > fingerprint; fi
cat verdict
""")
    pi.chmod(0o755)
    (tmp_path / "verdict").write_text("VERDICT: PASS\n")

    def run(body, **env):
        return _run_gardener_node_ts("""
const tools = new Map(), handlers = new Map();
mod.default({
  on(name, fn) { handlers.set(name, fn); },
  registerTool(tool) { tools.set(tool.name, tool); },
});
const ctx = { cwd: process.env.OMNI_GARDENER_HOME };
const turn = (prompt, messageType = "user") =>
  handlers.get("before_agent_start")({ prompt, messageType, systemPrompt: "" }, ctx);
const execute = (name, args = {}) => tools.get(name).execute("test", args, undefined, undefined, ctx);
""" + body, {
            "OMNI_GARDENER": "1", "OMNI_SCOPE": "gardener", "OMNI_GARDENER_SUBAGENT": "0",
            "OMNI_GARDENER_HOME": str(tmp_path), "OMNI_GARDENER_PYTHON": sys.executable,
            "OMNI_GARDENER_TELEMETRY_DIR": str(tmp_path / "traces"), "PI_BIN": str(pi),
            "OPENROUTER_API_KEY": "test-provider", **env,
        })

    return run


def test_gardener_reviewer_receives_only_required_environment(gardener_review, tmp_path):
    private = {key: "sentinel" for key in (
        "ATMA_DATABASE_URL", "OMNI_DATABASE_URL", "GH_TOKEN", "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY", "OMNI_BOARD_URL", "UNRELATED_PRIVATE_VALUE",
    )}
    result = gardener_review(
        'console.log(JSON.stringify((await execute("soul_tree_audit_subagent")).details));',
        **private,
    )
    assert result["passed"]
    keys = set((tmp_path / "reviewer-keys").read_text().splitlines())
    assert {"HOME", "PATH"} <= keys
    assert keys.isdisjoint(private)
    assert (tmp_path / "reviewer-markers").read_text().splitlines() == ["test-provider", "gardener", "1"]


def test_gardener_blocks_publication_and_protected_writes(gardener_review, tmp_path):
    tree = tmp_path / "atma/soul_tree"
    tree.mkdir()
    (tree / "branch.yaml").touch()
    (tree / "link.yaml").symlink_to(tree / "branch.yaml")
    (tree / "alias").symlink_to(tree, target_is_directory=True)
    result = gardener_review("""
const blocked = async (toolName, input) =>
  (await handlers.get("tool_call")({ toolName, input }, ctx))?.block === true;
const denied = {};
for (const command of ["git push origin HEAD", "gh pr create", "gh pr merge 1"]) {
  denied[command] = await blocked("bash", { command });
}
for (const file of ["snapshots/latest.json", "soul-tree-pack.json", "link.yaml", "alias/new.yaml"]) {
  for (const tool of ["edit", "write"]) {
    denied[tool + " " + file] = await blocked(tool, { path: "atma/soul_tree/" + file });
  }
}
const ordinary = await blocked("edit", { path: "atma/soul_tree/branch.yaml" });
console.log(JSON.stringify({ denied, ordinary }));
""")
    assert all(result["denied"].values()), result["denied"]
    assert not result["ordinary"]


def test_gardener_cannot_write_its_own_test_cases(gardener_review):
    result = gardener_review("""
const blocked = async (toolName, input) =>
  (await handlers.get("tool_call")({ toolName, input }, ctx))?.reason || "";
const bench = "atma/api/utils/classifiers/benchmark_real.json";
console.log(JSON.stringify({
  denied: [
    await blocked("edit", { path: bench }), await blocked("write", { path: bench }),
    await blocked("bash", { command: "echo '{}' > " + bench }),
    await blocked("bash", { command: "atma/bin/atma soul-tree import batch.yaml" }),
    await blocked("bash", { command: "python scripts/gardener_batch.py add" }),
  ],
  allowed: [
    await blocked("bash", { command: "atma/bin/atma soul-tree import batch.yaml --dry-run" }),
    await blocked("bash", { command: "grep -c title " + bench }),
  ],
}));
""")
    assert all("Use soul_tree_add_nodes" in reason for reason in result["denied"]), result["denied"]
    assert result["allowed"] == ["", ""]


def test_gardener_adds_nodes_with_cases_from_a_separate_writer(gardener_review, tmp_path):
    (tmp_path / "scripts/gardener_batch.py").write_text("""
import json, sys
command, request = sys.argv[1], json.load(sys.stdin)
with open("batch-calls", "a") as log: log.write(json.dumps([command, request]) + "\\n")
if command == "route":
    print(json.dumps([{"title": t, "result": "lands", "node": "mental/a", "also": "social/b"} for t in request["titles"]]))
elif command == "draft" and not request["nodes"]:
    print(json.dumps({"ok": False, "problems": [{"code": "already_covered"}]}))
elif command == "draft":
    print(json.dumps({"ok": True, "draft": ["mental/a"], "problems": [], "need_cases": [{"node": "mental/a"}]}))
else:
    print(json.dumps({"ok": True, "added": ["mental/a"]}))
""")
    (tmp_path / "verdict").write_text('["draw a cat"]')
    result = gardener_review("""
const text = (r) => JSON.parse(r.content[0].text);
const gaps = text(await execute("soul_tree_gaps", { theme: "drawing", titles: ["sketch a hand"] }));
const refused = text(await execute("soul_tree_add_nodes", {}));
const added = text(await execute("soul_tree_add_nodes", { nodes: [{ name: "A" }] }));
console.log(JSON.stringify({ gaps, refused, added }));
""")
    assert result["gaps"]["lands"] == ["sketch a hand -> mental/a; also social/b", "draw a cat -> mental/a; also social/b"]
    assert not result["refused"]["ok"] and result["added"]["added"] == ["mental/a"]
    calls = [json.loads(line) for line in (tmp_path / "batch-calls").read_text().splitlines()]
    assert [c[0] for c in calls] == ["route", "draft", "draft", "add"]  # a refused draft never reaches the writer
    assert calls[-1][1] == {"written": '["draw a cat"]'}


def test_gardener_sync_needs_current_explicit_user_turn(gardener_review, tmp_path):
    result = gardener_review("""
const sync = () => execute("gardener_sync_odin", { card: 7, notes: "fixture" })
  .then(result => result.details.reviewed, error => error.message);
const initial = await sync();
await turn("sync Odin", "custom");
const custom = await sync();
await turn("sync Odin");
await turn("explain how to sync Odin");
const expired = await sync();
await turn("please sync Odin now");
const requested = await sync();
const reused = await sync();
console.log(JSON.stringify({ initial, custom, expired, requested, reused }));
""")
    for key in ("initial", "custom", "expired", "reused"):
        assert "explicit sync Odin request" in result[key]
    assert result["requested"] == "initial"
    assert (tmp_path / "sync-args").read_text() == "--card 7 --reviewed initial"


@pytest.mark.parametrize("verdict", [
    "VERDICT: FAIL", "No findings", "VERDICT: PASS\nVERDICT: PASS",
    "VERDICT: FAIL\nVERDICT: PASS", "VERDICT: PASS\nVERDICT: FAIL", "VERDICT: PASS\nMore text",
])
def test_gardener_rejects_invalid_review_verdict(gardener_review, tmp_path, verdict):
    (tmp_path / "verdict").write_text(verdict)
    result = gardener_review("""
const error = await execute("soul_tree_audit_subagent").then(() => "", e => e.message);
console.log(JSON.stringify({ error }));
""")
    assert "Independent review failed or missing final verdict" in result["error"]


def test_gardener_invalidates_pass_after_edit(gardener_review, tmp_path):
    (tmp_path / "verdict").write_text("No findings.\nVERDICT: PASS\n")
    result = gardener_review("""
const fs = await import("node:fs");
await execute("soul_tree_audit_subagent");
const before = (await turn("status")).systemPrompt;
fs.writeFileSync(ctx.cwd + "/fingerprint", "edited");
const after = (await turn("status")).systemPrompt;
console.log(JSON.stringify({ before, after }));
""")
    assert "audit=Audited: PASS" in result["before"]
    assert "audit=Unaudited" in result["after"]


@pytest.mark.parametrize("sync", [False, True])
def test_gardener_rejects_changes_during_review(gardener_review, tmp_path, sync):
    (tmp_path / "change-during-review").touch()
    result = gardener_review("""
await turn("sync Odin");
const error = await execute(process.env.TEST_TOOL, { card: 7, notes: "fixture" })
  .then(() => "", e => e.message);
console.log(JSON.stringify({ error }));
""", TEST_TOOL="gardener_sync_odin" if sync else "soul_tree_audit_subagent")
    assert ("Review failed or stale" if sync else "Files changed during audit") in result["error"]
    assert not (tmp_path / "sync-args").exists()


def _init_gardener_checkout(path: Path, branch: str = "main") -> None:
    subprocess.run(["git", "init", "-q", "-b", branch, str(path)], check=True)
    for rel in ("scripts/gardener", ".pi/extensions/gardener.ts", ".pi/extensions/omni-scope-fence.ts"):
        dst = path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, dst)
    (path / "atma/soul_tree").mkdir(parents=True, exist_ok=True)
    (path / "atma/soul_tree/omni_soul_tree.yaml").write_text("nodes: []\n", encoding="utf-8")
    board = path / "core/bin/omni-board"
    board.parent.mkdir(parents=True, exist_ok=True)
    board.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    board.chmod(0o755)
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-q", "-m", "init"],
        check=True,
    )


def test_gardener_launcher_derives_dev_root_without_home_fallback(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    # A decoy ~/omni-main must never be touched when scripts/gardener is run from another checkout.
    decoy = fake_home / "omni-main"
    decoy.mkdir()
    base = tmp_path / "derived-base"
    _init_gardener_checkout(base, branch="main")
    link = tmp_path / "bin/gardener"
    link.parent.mkdir()
    link.symlink_to(base / "scripts/gardener")

    fake_pi = tmp_path / "pi"
    fake_pi.write_text('#!/bin/sh\nprintf "DEV_ROOT=%s\\nPWD=%s\\n" "$OMNI_DEV_ROOT" "$PWD"\n', encoding="utf-8")
    fake_pi.chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k not in {"OMNI_DEV_ROOT", "OMNI_WORKTREES_DIR", "OMNI_GARDENER_WORKTREE", "OMNI_ROOT"}}
    env.update(HOME=str(fake_home), OMNI_HOST_ENV=str(tmp_path / "missing"), PI_BIN=str(fake_pi))
    res = subprocess.run([str(link), "-p", "hi"], env=env, capture_output=True, text=True, check=True)
    assert f"DEV_ROOT={base.resolve()}" in res.stdout
    assert f"PWD={(tmp_path / 'omni-worktrees/gardener').resolve()}" in res.stdout
    assert not (decoy / ".git").exists()


def test_gardener_launcher_refuses_instance_and_omni_root_checkouts(tmp_path):
    inst = tmp_path / "live-instance"
    _init_gardener_checkout(inst, branch="instance/prod")
    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k not in {"OMNI_DEV_ROOT", "OMNI_WORKTREES_DIR", "OMNI_GARDENER_WORKTREE", "OMNI_ROOT"}}
    env.update(OMNI_HOST_ENV=str(tmp_path / "missing"), PI_BIN=str(fake_pi))

    # 1. Refuses checkout on an instance/* branch.
    res = subprocess.run([str(inst / "scripts/gardener"), "-p", "hi"], env=env, capture_output=True, text=True)
    assert res.returncode == 2
    assert "instance checkout" in res.stderr and "OMNI_DEV_ROOT" in res.stderr

    # 2. Refuses checkout matching OMNI_ROOT even if on main.
    base = tmp_path / "omni-live"
    _init_gardener_checkout(base, branch="main")
    res_root = subprocess.run(
        [str(base / "scripts/gardener"), "-p", "hi"],
        env={**env, "OMNI_ROOT": str(base)},
        capture_output=True,
        text=True,
    )
    assert res_root.returncode == 2
    assert "OMNI_ROOT" in res_root.stderr


def test_gardener_sync_board_path_uses_explicit_or_derived_root_and_refuses_unsafe(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("gardener_sync_test", REPO_ROOT / "scripts/gardener_sync.py")
    assert spec and spec.loader
    gardener_sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gardener_sync)

    # 1. Explicit OMNI_DEV_ROOT override works for a valid base checkout.
    explicit = tmp_path / "explicit-base"
    _init_gardener_checkout(explicit, branch="main")
    monkeypatch.setenv("OMNI_DEV_ROOT", str(explicit))
    monkeypatch.delenv("OMNI_ROOT", raising=False)
    assert gardener_sync.board_path() == (explicit / "core/bin/omni-board").resolve()

    # 2. Explicit OMNI_DEV_ROOT on an instance/* branch is refused.
    inst = tmp_path / "inst-checkout"
    _init_gardener_checkout(inst, branch="instance/prod")
    monkeypatch.setenv("OMNI_DEV_ROOT", str(inst))
    with pytest.raises(ValueError, match="instance checkout"):
        gardener_sync.board_path()

    # 3. Missing checkout fails with an actionable error instead of falling back to ~/omni-main.
    monkeypatch.setenv("OMNI_DEV_ROOT", str(tmp_path / "nonexistent"))
    with pytest.raises(ValueError, match="OMNI_DEV_ROOT"):
        gardener_sync.board_path()

    # 4. Unset OMNI_DEV_ROOT derives the base from this checkout, not HOME/omni-main.
    monkeypatch.delenv("OMNI_DEV_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    derived = gardener_sync.board_path()
    assert derived.name == "omni-board" and derived.exists()
    assert str(tmp_path / "empty-home") not in str(derived)

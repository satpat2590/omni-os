"""Validate The Gardener launcher script and Pi extension."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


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
    env = dict(os.environ)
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
let statusText = "";
const ctx = {{
  cwd: {json.dumps(str(REPO_ROOT))},
  mode: "tui",
  model: {{ id: "deepseek/deepseek-v4.1-flash-1214", provider: "openrouter" }},
  ui: {{
    setStatus(_id, text) {{ statusText = text; }},
    setHeader(factory) {{ headerFactory = factory; }},
    notify() {{}},
  }},
  sessionManager: {{
    getSessionId: () => "sess-tui-header",
    getSessionFile: () => "/tmp/fake-tui.jsonl",
  }},
}};
for (const fn of handlers.get("session_start") || []) {{
  await fn({{ type: "session_start", reason: "startup" }}, ctx);
}}
const fakeTheme = {{ fg: (_role, text) => text }};
const rendered = headerFactory ? headerFactory(null, fakeTheme).render(100) : null;
console.log(JSON.stringify({{ hasCommand: commands.has("gardener-header"), statusText, rendered }}));
""",
        env_overrides={
            "OMNI_GARDENER": "1",
            "OMNI_SCOPE": "gardener",
            "OMNI_GARDENER_TELEMETRY_DIR": str(telem_dir),
            "OMNI_GARDENER_BRANCH": "agent/pi/gardener-soul-tree",
        },
    )
    assert out["hasCommand"] is True
    assert "Gardener |" in out["statusText"]
    assert isinstance(out["rendered"], list) and len(out["rendered"]) >= 6
    joined = "\n".join(out["rendered"])
    assert "Atma Soul Tree Curator" in joined
    assert "nodes" in joined

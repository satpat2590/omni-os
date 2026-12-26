"""Gardener dharma_audit stays read-only and returns aggregates only."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GARDENER_EXT = ROOT / ".pi" / "extensions" / "gardener.ts"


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


def test_dharma_audit_mock_returns_aggregates_only(tmp_path):
    mock = tmp_path / "audit.json"
    mock.write_text(json.dumps({
        "read_only": True,
        "total_scanned": 4,
        "counts": {"untagged": 1, "manual_conflict": 1, "resolved": 2},
        "signals": {"untagged": 1},
        "clusters": [{"bucket": "untagged", "count": 1}],
        "tasks": [{"title": "secret task text", "manual": True}],
    }), encoding="utf-8")
    out = _run_gardener_node_ts(
        f"""
const audit = mod.loadDharmaAudit({json.dumps(str(ROOT))}, {{ limit: 10 }});
console.log(JSON.stringify(audit));
""",
        env_overrides={"OMNI_GARDENER_DHARMA_AUDIT_MOCK": str(mock)},
    )
    assert out["read_only"] is True
    assert out["total_scanned"] == 4
    assert out["counts"]["untagged"] == 1
    assert out["counts"]["manual_conflict"] == 1
    assert "tasks" not in out
    assert "secret task text" not in json.dumps(out)

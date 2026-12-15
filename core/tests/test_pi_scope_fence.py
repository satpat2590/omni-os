"""Validate repo-level .pi configuration (settings, prompts, and scope-fence extension)."""
from __future__ import annotations

import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
PI_DIR = REPO_ROOT / ".pi"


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

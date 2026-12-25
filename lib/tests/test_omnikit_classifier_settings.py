"""Canonical classifier.json vocabulary, migration, validation, and writers."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from omnikit import classifier_settings as settings  # noqa: E402


LEGACY = {
    "mode": "offline",
    "endpoint": "https://openrouter.ai/api/v1",
    "model": "",
    "limit": 15,
    "daily": True,
    "currentState": "recovering",
    "idealState": "steady mornings",
    "shareContext": True,
    "key": "legacy-token",
}


def test_legacy_file_migrates_to_canonical_vocabulary(tmp_path):
    path = tmp_path / "classifier.json"
    path.write_text(json.dumps(LEGACY), encoding="utf-8")

    loaded = settings.load(path)
    on_disk = json.loads(path.read_text(encoding="utf-8"))

    assert loaded["mode"] == "local"
    assert loaded["max_calls_per_pass"] == 15
    assert loaded["share_growth_context"] is True
    assert loaded["currentState"] == "recovering"
    assert loaded["key"] == "legacy-token"
    assert on_disk["mode"] == "local"
    assert on_disk["max_calls_per_pass"] == 15
    assert on_disk["share_growth_context"] is True
    assert "limit" not in on_disk
    assert "shareContext" not in on_disk
    assert settings.needs_migration(on_disk) is False


def test_compatible_mode_migrates_to_hybrid(tmp_path):
    path = tmp_path / "classifier.json"
    path.write_text(json.dumps({"mode": "compatible", "model": "example-model", "limit": 4}), encoding="utf-8")
    loaded = settings.load(path)
    assert loaded["mode"] == "hybrid"
    assert json.loads(path.read_text(encoding="utf-8"))["mode"] == "hybrid"


def test_canonical_keys_win_when_legacy_aliases_disagree():
    normalized = settings.normalize({
        "mode": "hybrid",
        "max_calls_per_pass": 7,
        "limit": 99,
        "share_growth_context": False,
        "shareContext": True,
        "model": "example-model",
    })
    assert normalized["max_calls_per_pass"] == 7
    assert normalized["share_growth_context"] is False


def test_round_trip_write_keeps_canonical_keys_only(tmp_path):
    path = tmp_path / "classifier.json"
    saved = settings.save(path, {
        "mode": "compatible",
        "limit": 12,
        "shareContext": True,
        "model": "example-model",
        "endpoint": "https://models.example/v1/",
        "daily": False,
    })
    reloaded = settings.load(path)
    assert saved["mode"] == "hybrid"
    assert reloaded["mode"] == "hybrid"
    assert reloaded["max_calls_per_pass"] == 12
    assert reloaded["share_growth_context"] is True
    assert reloaded["endpoint"] == "https://models.example/v1"
    assert reloaded["daily"] is False
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert "limit" not in on_disk and "shareContext" not in on_disk
    assert path.stat().st_mode & 0o777 == 0o600


def test_desktop_update_accepts_legacy_and_canonical_payloads():
    current = settings.normalize(LEGACY)
    legacy = settings.apply_desktop_update(current, {
        "mode": "compatible",
        "model": "example-model",
        "limit": 8,
        "shareContext": True,
        "endpoint": "https://openrouter.ai/api/v1",
        "daily": True,
        "currentState": "recovering",
        "idealState": "steady mornings",
        "key": "",
    })
    canonical = settings.apply_desktop_update(current, {
        "mode": "hybrid",
        "model": "example-model",
        "max_calls_per_pass": 8,
        "share_growth_context": True,
        "endpoint": "https://openrouter.ai/api/v1",
        "daily": True,
        "currentState": "recovering",
        "idealState": "steady mornings",
        "key": "",
    })
    assert legacy == canonical
    assert legacy["mode"] == "hybrid"
    assert legacy["max_calls_per_pass"] == 8
    assert "limit" not in legacy


def test_desktop_update_rejects_invalid_mode_limit_and_sharing():
    current = settings.normalize({})
    with pytest.raises(ValueError, match="supported mode"):
        settings.apply_desktop_update(current, {"mode": "turbo"})
    with pytest.raises(ValueError, match="limit between 1 and 100"):
        settings.apply_desktop_update(current, {"limit": 0})
    with pytest.raises(ValueError, match="Invalid sharing preference"):
        settings.apply_desktop_update(current, {"shareContext": "yes"})
    with pytest.raises(ValueError, match="Enter the model ID"):
        settings.apply_desktop_update(current, {"mode": "hybrid", "model": ""})
    with pytest.raises(ValueError, match="1,000 characters"):
        settings.apply_desktop_update(current, {"currentState": "x" * 1001})


def test_host_patch_and_desktop_configure_write_the_same_canonical_settings():
    raw = dict(LEGACY)
    desktop = settings.apply_desktop_update(raw, {
        "mode": "hybrid",
        "provider": "openrouter",
        "endpoint": "https://api.example.test/v1",
        "model": "example-model",
        "max_calls_per_pass": 25,
        "share_growth_context": True,
        "daily": True,
        "currentState": "recovering",
        "idealState": "steady mornings",
        "key": "",
    })
    hosted = settings.apply_host_patch(raw, {
        "mode": "hybrid",
        "provider": "openrouter",
        "endpoint": "https://api.example.test/v1/",
        "model": "example-model",
        "max_calls_per_pass": 25,
        "share_growth_context": True,
    })
    for key in ("mode", "provider", "endpoint", "model", "max_calls_per_pass", "share_growth_context"):
        assert desktop[key] == hosted[key]
    # Destination change clears the previous key and consent on both writers.
    assert "key" not in desktop and "key" not in hosted
    assert desktop["share_growth_context"] is False
    assert hosted["share_growth_context"] is False
    assert settings.public_host(desktop)["mode"] == "hybrid"
    assert settings.public_desktop(desktop)["canonical_mode"] == "hybrid"
    assert settings.public_desktop(desktop)["mode"] == "compatible"
    assert settings.runtime_mode("hybrid") == "compatible"
    assert settings.runtime_mode("local") == "offline"


def test_host_patch_preserves_desktop_only_fields_and_migrates_aliases():
    updated = settings.apply_host_patch(LEGACY, {"max_calls_per_pass": 11})
    assert updated["daily"] is True
    assert updated["currentState"] == "recovering"
    assert updated["idealState"] == "steady mornings"
    assert updated["mode"] == "local"
    assert updated["max_calls_per_pass"] == 11
    assert updated["share_growth_context"] is True
    assert updated["key"] == "legacy-token"
    assert "limit" not in updated
    assert "shareContext" not in updated


def test_host_patch_validation():
    with pytest.raises(ValueError, match="Enter a classifier provider"):
        settings.apply_host_patch({}, {"provider": "  "})
    with pytest.raises(ValueError, match="Hybrid or API"):
        settings.apply_host_patch({}, {"mode": "hybrid", "model": "  "})
    with pytest.raises(ValueError, match="either api_key or clear_api_key"):
        settings.apply_host_patch({}, {"api_key": "abc", "clear_api_key": True})
    with pytest.raises(ValueError, match="cannot be empty"):
        settings.apply_host_patch({}, {"api_key": "  "})
    with pytest.raises(ValueError, match="HTTPS endpoint"):
        settings.apply_host_patch({}, {"endpoint": "http://remote.example.test/v1"})

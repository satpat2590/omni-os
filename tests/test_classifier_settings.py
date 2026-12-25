"""Classifier settings stay compatible across Studio and the classic desktop app."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def classifier(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.syspath_prepend(str(ROOT / "lib" / "src"))
    module = importlib.import_module("classifier")
    monkeypatch.setattr(module, "CONFIG", tmp_path / "classifier.json")
    monkeypatch.setattr(module, "REPORT", tmp_path / "classification-report.json")
    return module


def _stored(classifier) -> dict:
    return json.loads(classifier.CONFIG.read_text(encoding="utf-8"))


def test_studio_mode_aliases_are_accepted_and_stored_canonically(classifier):
    classifier.configure({"mode": "local"})
    assert _stored(classifier)["mode"] == "local"

    classifier.configure({"mode": "hybrid", "model": "example-model"})
    assert _stored(classifier)["mode"] == "hybrid"
    assert classifier.config()["mode"] == "hybrid"
    assert classifier.public()["canonical_mode"] == "hybrid"
    # Installed Omni.app still decodes the historical desktop mode names.
    assert classifier.public()["mode"] == "compatible"


def test_legacy_on_disk_file_is_migrated_on_load(classifier):
    classifier.CONFIG.write_text(json.dumps({
        "mode": "offline",
        "limit": 15,
        "shareContext": True,
        "endpoint": "https://openrouter.ai/api/v1",
        "model": "",
        "daily": True,
        "currentState": "",
        "idealState": "",
    }), encoding="utf-8")
    cfg = classifier.config()
    stored = _stored(classifier)
    assert cfg["mode"] == "local"
    assert cfg["max_calls_per_pass"] == 15
    assert cfg["share_growth_context"] is True
    assert stored["mode"] == "local"
    assert "limit" not in stored
    assert "shareContext" not in stored
    public = classifier.public()
    assert public["mode"] == "offline"
    assert public["limit"] == 15
    assert public["shareContext"] is True
    assert public["max_calls_per_pass"] == 15
    assert public["share_growth_context"] is True


def test_changing_destination_clears_key_and_consent(classifier):
    classifier.configure({
        "mode": "compatible",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "provider": "openrouter",
    })
    classifier.configure({
        "mode": "compatible",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "key": "secret-token",
        "shareContext": True,
    })
    stored = _stored(classifier)
    assert stored["key"] == "secret-token"
    assert stored["share_growth_context"] is True
    assert "shareContext" not in stored

    # Unrelated edits keep the credential and opt-in on the same destination.
    classifier.configure({
        "mode": "compatible",
        "endpoint": "https://models.example/v1",
        "model": "cheaper-model",
        "key": "",
    })
    assert _stored(classifier)["key"] == "secret-token"
    assert _stored(classifier)["share_growth_context"] is True

    # A new endpoint clears both, even if the UI still sends the old opt-in.
    classifier.configure({
        "mode": "compatible",
        "endpoint": "https://other.example/v1",
        "model": "cheaper-model",
        "key": "",
        "shareContext": True,
    })
    stored = _stored(classifier)
    assert "key" not in stored
    assert stored["share_growth_context"] is False

    # A new provider is also a new destination; a key supplied in the same request is
    # accepted for the new provider, while the old consent is still cleared.
    classifier.configure({
        "mode": "compatible",
        "endpoint": "https://other.example/v1",
        "model": "cheaper-model",
        "provider": "anthropic",
        "key": "next-token",
        "shareContext": True,
    })
    assert _stored(classifier)["key"] == "next-token"
    assert _stored(classifier)["share_growth_context"] is False
    classifier.configure({
        "mode": "compatible",
        "endpoint": "https://other.example/v1",
        "model": "cheaper-model",
        "provider": "openai",
        "key": "",
    })
    stored = _stored(classifier)
    assert stored["provider"] == "openai"
    assert "key" not in stored
    assert stored["share_growth_context"] is False


def test_key_rotation_and_explicit_removal(classifier):
    classifier.configure({
        "mode": "api",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "key": "first-token",
    })
    classifier.configure({
        "mode": "api",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "key": "second-token",
    })
    assert _stored(classifier)["key"] == "second-token"

    classifier.configure({
        "mode": "api",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "forgetKey": True,
    })
    assert "key" not in _stored(classifier)


def test_api_modes_require_a_model(classifier):
    with pytest.raises(ValueError, match="Enter the model ID"):
        classifier.configure({"mode": "hybrid", "model": "  "})
    with pytest.raises(ValueError, match="Enter the model ID"):
        classifier.configure({"mode": "api", "model": ""})
    classifier.configure({"mode": "local", "model": ""})
    assert _stored(classifier)["mode"] == "local"


def test_cli_configure_matches_canonical_host_fields(classifier):
    sys.path.insert(0, str(ROOT / "lib" / "src"))
    from omnikit.classifier_settings import apply_host_patch, public_host

    classifier.configure({
        "mode": "hybrid",
        "provider": "openrouter",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "max_calls_per_pass": 9,
        "share_growth_context": True,
        "key": "cli-token",
    })
    stored = _stored(classifier)
    hosted = apply_host_patch({}, {
        "mode": "hybrid",
        "provider": "openrouter",
        "endpoint": "https://models.example/v1",
        "model": "example-model",
        "max_calls_per_pass": 9,
        "share_growth_context": True,
        "api_key": "cli-token",
    })
    assert public_host(stored) == public_host(hosted)
    assert stored["mode"] == "hybrid"
    assert "limit" not in stored

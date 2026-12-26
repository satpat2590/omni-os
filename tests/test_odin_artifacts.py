"""Deterministic tests for trained Odin artifact retrievability."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odin_artifacts  # noqa: E402


def _candidate(tmp_path: Path) -> Path:
    directory = tmp_path / "candidate"
    directory.mkdir()
    (directory / "manifest.json").write_text('{"backend_type":"prototype_head"}\n', encoding="utf-8")
    (directory / "model.onnx").write_bytes(b"candidate-bytes")
    return directory


def test_machine_local_locator_is_rejected(tmp_path):
    local = tmp_path / "gardener-candidates" / "pack"
    local.mkdir(parents=True)
    (local / "model.onnx").write_bytes(b"x")
    assert odin_artifacts.is_machine_local(str(local))
    with pytest.raises(ValueError, match="originating machine"):
        odin_artifacts.assert_retrievable({"artifact_locator": str(local)})


def test_publish_then_retrieve_by_hash(tmp_path):
    store = tmp_path / "store"
    receipt = odin_artifacts.publish(_candidate(tmp_path), store=store)
    assert receipt["artifact_locator"].startswith("odin-artifact:")
    retrieved = odin_artifacts.retrieve(receipt["artifact_locator"], store=store)
    assert (retrieved / "model.onnx").read_bytes() == b"candidate-bytes"
    odin_artifacts.assert_retrievable(receipt, store=store)


def test_missing_store_entry_is_not_retrievable(tmp_path):
    store = tmp_path / "store"
    receipt = odin_artifacts.publish(_candidate(tmp_path), store=store)
    shutil.rmtree(store)
    with pytest.raises(FileNotFoundError, match="not retrievable"):
        odin_artifacts.retrieve(receipt["artifact_locator"], store=store)


def test_verify_snapshot_after_merge(tmp_path):
    store = tmp_path / "store"
    receipt = odin_artifacts.publish(_candidate(tmp_path), store=store)
    snapshot = tmp_path / "pack-1.2.0.json"
    snapshot.write_text(json.dumps({
        "trained_manifest": {
            "marked_trained": True,
            "artifact_locator": receipt["artifact_locator"],
            "artifact_hashes": receipt["artifact_hashes"],
        }
    }), encoding="utf-8")
    result = odin_artifacts.verify_snapshot(snapshot, store=store)
    assert result["trained"] is True
    assert result["retrievable"] is True

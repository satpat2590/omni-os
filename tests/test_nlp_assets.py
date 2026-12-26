"""Architecture-specific ONNX asset selection for Intel Macs, Linux and Windows."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import nlp_assets  # noqa: E402


@pytest.mark.parametrize(
    "machine,arch,encoder,verifier",
    [
        ("arm64", "arm64", "onnx/model_qint8_arm64.onnx", "onnx/model_qint8_arm64.onnx"),
        ("aarch64", "arm64", "onnx/model_qint8_arm64.onnx", "onnx/model_qint8_arm64.onnx"),
        ("x86_64", "x86_64", "onnx/model_quint8_avx2.onnx", "onnx/model_quint8_avx2.onnx"),
        ("AMD64", "x86_64", "onnx/model_quint8_avx2.onnx", "onnx/model_quint8_avx2.onnx"),
    ],
)
def test_standard_assets_pick_the_cpu_build(machine, arch, encoder, verifier):
    assets = nlp_assets.standard_assets(machine)
    assert nlp_assets.onnx_arch(machine) == arch
    assert assets["encoder.onnx"][1] == encoder
    assert assets["verifier.onnx"][1] == verifier
    assert assets["tokenizer.json"][1] == "tokenizer.json"
    assert assets["verifier.json"][1] == "tokenizer.json"
    assert len(assets["encoder.onnx"][2]) == 64
    assert len(assets["verifier.onnx"][2]) == 64


def test_unsupported_architecture_is_refused():
    with pytest.raises(ValueError, match="No pinned ONNX NLP build"):
        nlp_assets.onnx_arch("ppc64le")
    with pytest.raises(ValueError, match="--static-only"):
        nlp_assets.standard_assets("riscv64")


def test_install_resolves_x86_assets_without_downloading(monkeypatch, tmp_path):
    seen = []

    def fake_urlopen(url, timeout=90):
        seen.append(url)
        raise AssertionError("install should not download when checksums already match")

    expected = {name: digest for name, (_repo, _remote, digest) in nlp_assets.standard_assets("x86_64").items()}
    monkeypatch.setattr(nlp_assets, "urlopen", fake_urlopen)
    monkeypatch.setattr(nlp_assets, "digest", lambda path: expected[path.name])
    for name in expected:
        (tmp_path / name).write_bytes(b"placeholder")

    nlp_assets.install(tmp_path, machine="x86_64")
    assert seen == []
    marker = (tmp_path / nlp_assets.PROFILE_MARKER).read_text(encoding="utf-8")
    assert '"onnx_arch": "x86_64"' in marker

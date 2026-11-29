"""Deterministic unit tests for runtime.py and training.py (hardware-agnostic)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

from utils.classifiers.base import SoulTreeView, TreeNode
from utils.classifiers.flat_discriminative import enforce_hierarchy_coherence
from utils.classifiers.memory import HashingTextEncoder
from utils.classifiers.runtime import (
    ComputeDevice,
    HostedClassifierClient,
    ModelArtifactManifest,
    compute_tree_hash,
    detect_compute_device,
    detect_onnx_providers,
)
from utils.classifiers.training import (
    OptionalMLXTrainerAdapter,
    PrototypeHeadModel,
    PrototypeHeadTrainer,
    PyTorchEncoderTrainer,
    TrainingConfig,
    TrainingExample,
    get_training_backend,
    load_training_examples,
    main as train_cli_main,
)


def _mini_tree() -> SoulTreeView:
    nodes = [
        TreeNode("physical/movement", "Movement", "physical", None, ("Movement",), "General movement.", examples=("Work out",)),
        TreeNode("physical/movement/walking", "Walking", "physical", "physical/movement", ("Movement", "Walking"), "Walking steps.", examples=("Go for a walk",)),
        TreeNode("physical/movement/hiking", "Hiking", "physical", "physical/movement", ("Movement", "Hiking"), "Trail hiking.", examples=("Hike a mountain trail",)),
        TreeNode("mental/cs", "Computer Science", "mental", None, ("Computer Science",), "Software and CS.", examples=("Code review",)),
        TreeNode("mental/cs/python", "Python", "mental", "mental/cs", ("Computer Science", "Python"), "Python programming.", examples=("Write pytest tests",)),
        TreeNode("mental/cs/databases", "Databases", "mental", "mental/cs", ("Computer Science", "Databases"), "SQL and Postgres.", examples=("Tune SQL query",)),
        TreeNode("financial/taxes", "Taxes", "financial", None, ("Taxes",), "Tax preparation.", examples=("File tax return",)),
    ]
    return SoulTreeView(name="mini-tree", roots=("physical", "mental", "financial"), nodes=nodes)


def _math_exam_tree() -> SoulTreeView:
    """Verifies opt-out exam / quiz question classification on a non-task subtree."""
    nodes = [
        TreeNode("math/algebra", "Algebra", "math", None, ("Algebra",), "Linear equations, polynomials, and factoring."),
        TreeNode("math/algebra/quadratics", "Quadratics", "math", "math/algebra", ("Algebra", "Quadratics"), "Quadratic formula, roots, and parabolas."),
        TreeNode("math/calculus", "Calculus", "math", None, ("Calculus",), "Derivatives, integrals, and limits."),
        TreeNode("math/calculus/derivatives", "Derivatives", "math", "math/calculus", ("Calculus", "Derivatives"), "Differentiation, chain rule, and rates of change."),
        TreeNode("math/calculus/integrals", "Integrals", "math", "math/calculus", ("Calculus", "Integrals"), "Integration by parts and definite integrals."),
    ]
    return SoulTreeView(name="math-exam-tree", roots=("math",), nodes=nodes)


# ---------------------------------------------------------------------------
# runtime.py tests
# ---------------------------------------------------------------------------


def test_detect_onnx_providers_hardware_cascades() -> None:
    all_eps = [
        "CUDAExecutionProvider",
        "ROCMExecutionProvider",
        "CoreMLExecutionProvider",
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert detect_onnx_providers("auto", available=all_eps) == all_eps
    assert detect_onnx_providers("cpu", available=all_eps) == ["CPUExecutionProvider"]
    assert detect_onnx_providers("cuda", available=all_eps) == [
        "CUDAExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert detect_onnx_providers("rocm", available=all_eps) == [
        "ROCMExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert detect_onnx_providers("mps", available=all_eps) == [
        "CoreMLExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert detect_onnx_providers("dml", available=all_eps) == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    # Always falls back to CPU when requested accelerator is missing.
    assert detect_onnx_providers("cuda", available=["CPUExecutionProvider"]) == [
        "CPUExecutionProvider"
    ]
    with pytest.raises(ValueError):
        detect_onnx_providers("tpu-invalid")


def test_detect_compute_device_across_nvidia_amd_apple_and_cpu() -> None:
    nvidia = detect_compute_device(
        "auto",
        torch_probe={
            "installed": True,
            "cuda_available": True,
            "is_rocm": False,
            "mps_available": False,
            "cuda_device_name": "RTX 4090",
        },
        onnx_available=["CUDAExecutionProvider", "CPUExecutionProvider"],
        mlx_probe=False,
    )
    assert nvidia.kind == "cuda"
    assert nvidia.torch_device == "cuda"
    assert nvidia.is_rocm is False
    assert nvidia.onnx_providers[0] == "CUDAExecutionProvider"
    assert nvidia.mlx_available is False

    amd = detect_compute_device(
        "auto",
        torch_probe={
            "installed": True,
            "cuda_available": True,
            "is_rocm": True,
            "mps_available": False,
            "cuda_device_name": "AMD Instinct MI300X",
        },
        onnx_available=["ROCMExecutionProvider", "CPUExecutionProvider"],
        mlx_probe=False,
    )
    assert amd.kind == "rocm"
    assert amd.torch_device == "cuda"
    assert amd.is_rocm is True
    assert amd.onnx_providers[0] == "ROCMExecutionProvider"

    apple = detect_compute_device(
        "auto",
        torch_probe={"installed": True, "cuda_available": False, "is_rocm": False, "mps_available": True},
        onnx_available=["CoreMLExecutionProvider", "CPUExecutionProvider"],
        mlx_probe=True,
    )
    assert apple.kind == "mps"
    assert apple.torch_device == "mps"
    assert apple.mlx_available is True

    cpu_only = detect_compute_device(
        "auto",
        torch_probe={"installed": False, "cuda_available": False, "is_rocm": False, "mps_available": False},
        onnx_available=["CPUExecutionProvider"],
        mlx_probe=False,
    )
    assert cpu_only.kind == "cpu"
    assert cpu_only.torch_device == "cpu"
    assert cpu_only.onnx_providers == ("CPUExecutionProvider",)

    # Graceful fallback vs strict error
    fallback = detect_compute_device(
        "rocm",
        torch_probe={"installed": False},
        onnx_available=["CPUExecutionProvider"],
        mlx_probe=False,
    )
    assert fallback.kind == "cpu"
    with pytest.raises(RuntimeError):
        detect_compute_device(
            "cuda",
            strict=True,
            torch_probe={"installed": False},
            onnx_available=["CPUExecutionProvider"],
            mlx_probe=False,
        )


def test_tree_hash_and_manifest_roundtrip(tmp_path: Path) -> None:
    tree = _mini_tree()
    other = _math_exam_tree()
    h1 = compute_tree_hash(tree)
    h2 = compute_tree_hash(tree)
    assert h1 == h2
    assert h1 != compute_tree_hash(other)

    # Verify dynamic-int8 ONNX detection guard for CoreML EP
    from utils.classifiers.runtime import _is_dynamic_int8_onnx

    qint8_file = tmp_path / "quantized.onnx"
    qint8_file.write_bytes(b"\x08\x07...DynamicQuantizeLinear...")
    fp32_file = tmp_path / "fp32.onnx"
    fp32_file.write_bytes(b"\x08\x07...MatMul...Add...")
    assert _is_dynamic_int8_onnx(qint8_file) is True
    assert _is_dynamic_int8_onnx(fp32_file) is False

    manifest = ModelArtifactManifest(
        backend_type="prototype_head",
        model_id="hashing-384",
        tree_hash=h1,
        tree_name=tree.name,
        hardware_target="cpu",
        calibration_params={"a": 1.1, "b": -0.2},
        node_ids=[n.id for n in tree.nodes],
    )
    path = manifest.save(tmp_path / "manifest.json")
    loaded = ModelArtifactManifest.load(path)
    assert loaded.matches_tree(tree) is True
    assert loaded.matches_tree(other) is False
    assert loaded.calibration_params == {"a": 1.1, "b": -0.2}


def test_hosted_classifier_client_contract_and_safety(monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _mini_tree()
    monkeypatch.delenv("ATMA_HOSTED_CLASSIFIER_URL", raising=False)
    monkeypatch.delenv("ATMA_HOSTED_CLASSIFIER_TOKEN", raising=False)

    unconfigured = HostedClassifierClient()
    res = unconfigured.classify("Write pytest tests", tree=tree)
    assert res.method == "needs_context"
    assert res.abstain_reason == "hosted_unconfigured"

    captured: list[dict] = []

    def fake_transport(url: str, payload: dict, headers: dict, timeout: float) -> dict:
        captured.append({"url": url, "payload": payload, "headers": headers})
        if url.endswith("/v1/score"):
            return {"scores": {"mental/cs/python": 0.91, "mental/cs/databases": 0.15, "abstain": 0.04}}
        return {
            "category": "mental",
            "path": ["Computer Science", "Python"],
            "node_id": "mental/cs/python",
            "confidence": 0.92,
            "method": "hosted:v1",
            "secondary": [
                {
                    "category": "mental",
                    "path": ["Computer Science", "Databases"],
                    "node_id": "mental/cs/databases",
                    "confidence": 0.78,
                }
            ],
        }

    monkeypatch.setenv("ATMA_HOSTED_CLASSIFIER_URL", "https://classifier.example.invalid")
    monkeypatch.setenv("ATMA_HOSTED_CLASSIFIER_TOKEN", "test-bearer-placeholder")
    client = HostedClassifierClient(transport=fake_transport)
    out = client.classify("Build Python Postgres migration", tree=tree)
    assert out.category == "mental"
    assert out.node_id == "mental/cs/python"
    assert len(out.secondary) == 1
    assert out.secondary[0].node_id == "mental/cs/databases"
    assert captured[0]["headers"]["Authorization"] == "Bearer test-bearer-placeholder"
    assert captured[0]["payload"]["tree_hash"] == compute_tree_hash(tree)

    # System-2 score_candidates endpoint
    scores = client.score_candidates(
        "Write async SQL test",
        candidates=[tree.get_node("mental/cs/python"), tree.get_node("mental/cs/databases")],
        tree=tree,
    )
    assert scores is not None
    assert scores["mental/cs/python"] == pytest.approx(0.91)

    # Unknown node returned by hosted server must fail safe to needs_context
    bad_client = HostedClassifierClient(
        base_url="https://classifier.example.invalid",
        transport=lambda u, p, h, t: {"category": "mental", "path": ["Nonexistent"], "confidence": 0.99},
    )
    bad_res = bad_client.classify("Anything", tree=tree)
    assert bad_res.method == "needs_context"
    assert bad_res.abstain_reason == "hosted_unknown_node"


# ---------------------------------------------------------------------------
# training.py & scripts/atma-train tests
# ---------------------------------------------------------------------------


def test_prototype_head_trainer_and_coherence_on_tasks_and_exam_questions(tmp_path: Path) -> None:
    tree = _math_exam_tree()
    examples = [
        TrainingExample(
            title="Solve x^2 - 5x + 6 = 0 using the quadratic formula",
            node_ids=("math/algebra/quadratics",),
        ),
        TrainingExample(
            title="Find the vertex and roots of parabola y = 2x^2 + 4x - 1",
            node_ids=("math/algebra/quadratics",),
        ),
        TrainingExample(
            title="Compute the derivative of sin(3x^2) using the chain rule",
            node_ids=("math/calculus/derivatives",),
        ),
        TrainingExample(
            title="Differentiate f(x) = e^(2x) * ln(x)",
            node_ids=("math/calculus/derivatives",),
        ),
        TrainingExample(
            title="Evaluate the definite integral of x * cos(x) from 0 to pi",
            node_ids=("math/calculus/integrals",),
        ),
    ]
    trainer = PrototypeHeadTrainer(encoder=HashingTextEncoder(dim=256))
    result = trainer.train(
        tree,
        examples,
        tmp_path / "math-model",
        TrainingConfig(device="cpu", epochs=120, learning_rate=0.4, export_onnx=True),
    )
    assert (tmp_path / "math-model" / "manifest.json").is_file()
    assert (tmp_path / "math-model" / "prototypes.npz").is_file()
    assert result.manifest.matches_tree(tree)

    model = PrototypeHeadModel.load(tmp_path / "math-model", encoder=HashingTextEncoder(dim=256))
    scores = model.predict_scores("Find the derivative of cos(4x) using the chain rule", tree=tree)
    assert scores["math/calculus/derivatives"] > scores["math/algebra/quadratics"]
    # C-HMCNN coherence invariant: parent >= child for every node
    for node in tree.nodes:
        if node.parent is not None:
            assert scores[node.parent] >= scores[node.id] - 1e-6


def test_optional_backends_raise_actionable_errors_when_missing(tmp_path: Path) -> None:
    tree = _mini_tree()
    examples = [TrainingExample(title="Write pytest unit tests", node_ids=("mental/cs/python",))]

    # Optional MLX adapter must never be required and raises a clear message when absent.
    mlx_adapter = OptionalMLXTrainerAdapter()
    with mock.patch.object(OptionalMLXTrainerAdapter, "is_available", return_value=False):
        with pytest.raises(ImportError, match="optional Apple Silicon"):
            mlx_adapter.train(tree, examples, tmp_path / "mlx")

    # PyTorchEncoderTrainer fails cleanly with actionable install instructions if torch is absent.
    pt_trainer = PyTorchEncoderTrainer()
    with mock.patch.dict(sys.modules, {"torch": None, "transformers": None}):
        with pytest.raises(ImportError, match="pip install torch transformers"):
            pt_trainer.train(tree, examples, tmp_path / "pt")

    assert isinstance(get_training_backend("prototype_head"), PrototypeHeadTrainer)
    with pytest.raises(KeyError):
        get_training_backend("unknown_backend")


def test_train_cli_and_script_invocation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = train_cli_main(["--check-device", "--device", "cpu", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["device"]["kind"] == "cpu"

    # Train via CLI on a JSONL dataset with split filtering
    dataset_path = tmp_path / "train.jsonl"
    rows = [
        {"title": "Go for a 5 mile hike on the ridge trail", "expected_category": "physical", "expected_path": ["Movement", "Hiking"], "split": "dev_cal"},
        {"title": "Write Python script to parse JSON", "expected_category": "mental", "expected_path": ["Computer Science", "Python"], "split": "dev_cal"},
        {"title": "Holdout item ignored", "expected_category": "financial", "expected_path": ["Taxes"], "split": "holdout"},
    ]
    dataset_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    # Verify load_training_examples split filtering
    default_tree = SoulTreeView.load_default()
    loaded = load_training_examples(dataset_path, default_tree, split="dev_cal")
    assert len(loaded) == 2

    out_dir = tmp_path / "cli-artifact"
    rc = train_cli_main([
        "--backend", "prototype_head",
        "--dataset", str(dataset_path),
        "--split", "dev_cal",
        "--output-dir", str(out_dir),
        "--device", "cpu",
        "--epochs", "20",
        "--json",
    ])
    assert rc == 0
    train_out = json.loads(capsys.readouterr().out)
    assert train_out["manifest"]["backend_type"] == "prototype_head"
    assert train_out["metrics"]["num_examples"] == 2
    assert (out_dir / "manifest.json").is_file()

    # Verify scripts/atma-train wrapper runs cleanly
    repo_root = Path(__file__).resolve().parents[3]
    script = repo_root / "scripts" / "atma-train"
    proc = subprocess.run(
        ["bash", str(script), "--check-device", "--device", "cpu", "--json"],
        env={**os.environ, "OMNI_PYTHON": sys.executable},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout)["device"]["kind"] == "cpu"

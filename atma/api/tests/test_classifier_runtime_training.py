"""Deterministic unit tests for runtime.py and training.py (hardware-agnostic)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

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


def test_pytorch_encoder_trainer_multifacet_seed_and_onnx_export(tmp_path: Path) -> None:
    """Offline end-to-end test of PyTorchEncoderTrainer multi-facet bank, excludes, and ONNX export."""
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    tokenizers = pytest.importorskip("tokenizers")
    onnxruntime = pytest.importorskip("onnxruntime")

    # Build a tiny offline local BERT backbone + fast WordLevel tokenizer (zero network access).
    model_dir = tmp_path / "tiny-bert"
    model_dir.mkdir()
    vocab = {
        "[PAD]": 0, "[UNK]": 1, "[CLS]": 2, "[SEP]": 3,
        "walk": 4, "hike": 5, "trail": 6, "python": 7, "pytest": 8,
        "sql": 9, "postgres": 10, "tax": 11, "return": 12, "buy": 13, "milk": 14,
    }
    tok_backend = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocab=vocab, unk_token="[UNK]"))
    tok_backend.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tok_backend.post_processor = tokenizers.processors.TemplateProcessing(
        single="[CLS] $A [SEP]",
        special_tokens=[("[CLS]", 2), ("[SEP]", 3)],
    )
    fast_tok = transformers.PreTrainedTokenizerFast(
        tokenizer_object=tok_backend,
        unk_token="[UNK]",
        pad_token="[PAD]",
        cls_token="[CLS]",
        sep_token="[SEP]",
    )
    fast_tok.save_pretrained(str(model_dir))
    cfg_bert = transformers.BertConfig(
        vocab_size=len(vocab),
        hidden_size=16,
        num_hidden_layers=1,
        num_attention_heads=2,
        intermediate_size=32,
        max_position_embeddings=64,
    )
    transformers.BertModel(cfg_bert).save_pretrained(str(model_dir))

    tree = _mini_tree()
    examples = [
        TrainingExample(title="Write pytest tests in python", node_ids=("mental/cs/python",)),
        TrainingExample(title="Tune postgres sql query", node_ids=("mental/cs/databases",)),
        TrainingExample(title="Hike mountain trail", node_ids=("physical/movement/hiking",)),
        TrainingExample(title="File tax return", node_ids=("financial/taxes",)),
        TrainingExample(title="Buy milk", expect_abstain=True),
    ]

    out_dir = tmp_path / "pt-out"
    trainer = PyTorchEncoderTrainer(base_model=str(model_dir))
    result = trainer.train(
        tree,
        examples,
        out_dir,
        TrainingConfig(
            device="cpu",
            epochs=2,
            batch_size=4,
            learning_rate=1e-3,
            calibrate_head=False,
            export_onnx=True,
        ),
    )

    assert result.manifest.backend_type == "pytorch_encoder"
    assert result.manifest.matches_tree(tree)
    assert result.manifest.node_ids == [n.id for n in tree.nodes]
    assert result.metrics["num_examples"] == len(examples)
    assert result.metrics["num_tree_seed_examples"] >= len(tree.nodes)
    assert (out_dir / "model.pt").is_file()
    assert (out_dir / "model.onnx").is_file()
    assert (out_dir / "tokenizer" / "tokenizer.json").is_file()

    # Verify exported ONNX runs cleanly with onnxruntime and emits finite (1, num_nodes) logits.
    rt_tok = tokenizers.Tokenizer.from_file(str(out_dir / "tokenizer" / "tokenizer.json"))
    rt_tok.enable_truncation(max_length=128)
    enc = rt_tok.encode("Write pytest tests in python")
    sess = onnxruntime.InferenceSession(str(out_dir / "model.onnx"), providers=["CPUExecutionProvider"])
    (logits,) = sess.run(
        ["logits"],
        {
            "input_ids": np.array([enc.ids], dtype=np.int64),
            "attention_mask": np.array([enc.attention_mask], dtype=np.int64),
        },
    )
    assert logits.shape == (1, len(tree.nodes))
    assert np.isfinite(logits).all()
    assert torch.load(out_dir / "model.pt", map_location="cpu", weights_only=False)["node_ids"] == [
        n.id for n in tree.nodes
    ]


def test_prototype_head_trainer_balanced_under_high_class_imbalance(tmp_path: Path) -> None:
    """Verify PrototypeHeadTrainer does not collapse under 60:1+ class imbalance."""
    nodes: list[TreeNode] = []
    examples: list[TrainingExample] = []
    domains = [
        ("physical", "athletics", ["sprinting", "hurdles", "javelin", "swimming", "rowing"]),
        ("physical", "gymnastics", ["rings", "vault", "pommel", "handstand", "splits"]),
        ("mental", "algebra", ["polynomials", "matrices", "eigenvalues", "vectors", "factoring"]),
        ("mental", "biology", ["mitosis", "genetics", "enzymes", "ecology", "botany"]),
        ("mental", "computing", ["compilers", "networking", "cryptography", "kubernetes", "rustlang"]),
        ("financial", "banking", ["mortgages", "checking", "treasuries", "annuities", "auditing"]),
        ("financial", "trading", ["options", "futures", "dividends", "bonds", "commodities"]),
        ("social", "civic", ["mentoring", "fundraising", "debating", "hosting", "mediating"]),
    ]
    for root, pillar, leaves in domains:
        pid = f"{root}/{pillar}"
        nodes.append(TreeNode(pid, pillar.title(), root, None, (pillar.title(),), f"{pillar} domain."))
        for leaf in leaves:
            lid = f"{pid}/{leaf}"
            nodes.append(
                TreeNode(
                    lid,
                    leaf.title(),
                    root,
                    pid,
                    (pillar.title(), leaf.title()),
                    f"Dedicated practice in {leaf} under {pillar}.",
                    examples=(f"Practice {leaf} drills for {pillar}",),
                )
            )
            examples.append(
                TrainingExample(
                    title=f"Study {leaf} fundamentals and solve {leaf} exercises",
                    node_ids=(lid,),
                )
            )
    # Add abstain negatives
    for vague in ("drop off dry cleaning", "pick up spare house key", "remember to do it later"):
        examples.append(TrainingExample(title=vague, node_ids=(), expect_abstain=True))

    tree = SoulTreeView(
        name="imbalance-48-node-tree",
        roots=("physical", "mental", "financial", "social"),
        nodes=nodes,
    )
    assert tree.total_nodes == 48  # ~48:1 negative-to-positive ratio per leaf!

    enc = HashingTextEncoder(dim=256)
    trainer = PrototypeHeadTrainer(encoder=enc)
    out_dir = tmp_path / "balanced-proto"
    res = trainer.train(
        tree,
        examples,
        out_dir,
        TrainingConfig(device="cpu", epochs=100, learning_rate=0.30, max_pos_weight=48.0),
    )
    assert res.manifest.matches_tree(tree)
    model = PrototypeHeadModel.load(out_dir, encoder=enc)
    assert model.weights is not None and model.biases is not None

    # Verify linear head itself did NOT collapse to near-zero on true positives!
    q_vec = enc.encode(["Solve eigenvalues and eigenvectors exercises"])[0]
    eig_idx = model.node_ids.index("mental/algebra/eigenvalues")
    head_prob_eig = float(1.0 / (1.0 + np.exp(-(model.weights[eig_idx] @ q_vec + model.biases[eig_idx]))))
    assert head_prob_eig > 0.55

    scores = model.predict_scores("Solve eigenvalues and eigenvectors exercises", tree=tree)
    assert scores["mental/algebra/eigenvalues"] > 0.55
    assert scores["mental/algebra/eigenvalues"] > scores["mental/biology/mitosis"] + 0.25

    # Verify C-HMCNN coherence invariant across all 48 nodes.
    for node in tree.nodes:
        if node.parent is not None:
            assert scores[node.parent] >= scores[node.id] - 1e-6

    # Verify backwards-compatibility loading legacy prototypes.npz without facet/calibration arrays.
    legacy_dir = tmp_path / "legacy-proto"
    legacy_dir.mkdir()
    (legacy_dir / "manifest.json").write_text((out_dir / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    np.savez(
        legacy_dir / "prototypes.npz",
        node_ids=np.asarray(model.node_ids),
        prototypes=model.prototypes,
        has_linear_head=np.asarray([1], dtype=np.int8),
        prototype_blend=np.asarray([0.5], dtype=np.float32),
        weights=model.weights,
        biases=model.biases,
    )
    legacy_model = PrototypeHeadModel.load(legacy_dir, encoder=enc)
    legacy_scores = legacy_model.predict_scores("Solve eigenvalues exercises", tree=tree)
    assert legacy_scores["mental/algebra/eigenvalues"] > legacy_scores["mental/biology/mitosis"]


def test_select_oof_logit_shift_maximizes_min_safety_margin() -> None:
    """OOF logit-shift selector centers safely between >=90% coverage and <=7% wrong gates."""
    from utils.classifiers.training import _select_oof_logit_shift

    # High-headroom curve: 0.75 hugs 90% cliff (cov=0.904, wrong=0.040 -> margin 0.004)
    # while 1.375 centers cleanly (cov=0.936, wrong=0.044 -> min(0.036, 0.039) = 0.036).
    high_headroom = [
        (0.75, 0.904, 0.040, 0.893),
        (1.00, 0.920, 0.042, 0.905),
        (1.375, 0.936, 0.044, 0.916),
        (1.875, 0.952, 0.064, 0.910),
    ]
    picked = _select_oof_logit_shift(high_headroom)
    assert picked is not None
    assert picked[0] == pytest.approx(1.375)

    # Tighter curve: preserves balanced operating point rather than pushing near 7% wrong cliff.
    tighter = [
        (1.50, 0.910, 0.054, 0.890),
        (1.625, 0.928, 0.048, 0.924),
        (1.875, 0.940, 0.066, 0.912),
    ]
    picked2 = _select_oof_logit_shift(tighter)
    assert picked2 is not None
    assert picked2[0] == pytest.approx(1.625)

    # Fallback when no candidate clears 90% coverage: picks highest safe coverage.
    low_cov = [
        (0.50, 0.84, 0.03, 0.82),
        (1.00, 0.88, 0.05, 0.85),
        (1.50, 0.92, 0.09, 0.86),
    ]
    picked3 = _select_oof_logit_shift(low_cov)
    assert picked3 is not None
    assert picked3[0] == pytest.approx(1.50)  # best_cov_floor (cov >= 0.90)

    # Fallback when no candidate reaches 90% coverage at all: picks highest safe coverage.
    all_low = [
        (0.50, 0.84, 0.03, 0.82),
        (1.00, 0.88, 0.05, 0.85),
    ]
    picked4 = _select_oof_logit_shift(all_low)
    assert picked4 is not None
    assert picked4[0] == pytest.approx(1.00)


@pytest.mark.parametrize("status", [301, 302, 303])
def test_hosted_classifier_redirect_never_carries_the_key_elsewhere(status):
    from utils.classifiers.runtime import _default_http_post_json

    seen = []

    class Elsewhere(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Location", f"http://localhost:{elsewhere.server_port}/")
            self.end_headers()

        def log_message(self, *args):
            pass

    elsewhere, redirect = (HTTPServer(("127.0.0.1", 0), handler) for handler in (Elsewhere, Redirect))
    for server in (elsewhere, redirect):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(HTTPError) as refused:
            _default_http_post_json(f"http://127.0.0.1:{redirect.server_port}/", {"task": "x"},
                                    {"Authorization": "Bearer secret"}, 5)
        assert refused.value.code == status
        assert seen == []
    finally:
        for server in (elsewhere, redirect):
            server.shutdown()
            server.server_close()

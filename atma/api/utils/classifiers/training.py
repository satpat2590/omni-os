"""Hardware-agnostic training abstraction for Atma Soul Tree classifiers.

Supports NVIDIA CUDA, AMD ROCm (via PyTorch HIP/CUDA), Apple Silicon MPS/CoreML,
and CPU through one uniform ``TrainingBackend`` contract:
- ``PrototypeHeadTrainer``: builds normalized node prototypes + optional regularized
  multi-label logistic head with C-HMCNN hierarchical coherence over ANY text encoder
  (works out-of-the-box on CPU/CUDA/ROCm/MPS with pure NumPy!).
- ``PyTorchEncoderTrainer``: standard PyTorch/HuggingFace multi-label fine-tuning with
  automatic device selection (CUDA / ROCm / MPS / CPU) + ONNX export hook.
- ``OptionalMLXTrainerAdapter``: strictly optional Apple Silicon MLX adapter slot (never
  required by base; raises an actionable message when MLX is not installed).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

import numpy as np

from .base import SoulTreeView
from .flat_discriminative import (
    ONNXTextEncoder,
    build_node_document,
    build_node_facets,
    enforce_hierarchy_coherence,
)
from .memory import HashingTextEncoder, TextEncoder, format_input_text
from .runtime import (
    ComputeDevice,
    ModelArtifactManifest,
    compute_tree_hash,
    detect_compute_device,
)


@dataclass(frozen=True)
class TrainingExample:
    """One labeled short-text training example (personal task, exam question, etc.)."""

    title: str
    description: str = ""
    node_ids: tuple[str, ...] = ()
    expect_abstain: bool = False
    split: str = "train"
    source: str = ""

    @property
    def text(self) -> str:
        return format_input_text(self.title, self.description)


@dataclass
class TrainingConfig:
    """Portable hyperparameters and hardware target for any TrainingBackend."""

    device: str = "auto"
    epochs: int = 120
    batch_size: int = 16
    learning_rate: float = 0.30
    l2_reg: float = 2e-2
    use_linear_head: bool = True
    prototype_blend: float = 0.50
    max_pos_weight: float = 48.0
    exclude_penalty: float = 0.25
    calibrate_head: bool = True
    export_onnx: bool = False
    seed: int = 42
    model_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TrainingResult:
    """Summary returned by any TrainingBackend.train() invocation."""

    output_dir: Path
    manifest: ModelArtifactManifest
    device: ComputeDevice
    metrics: dict[str, Any]
    artifacts: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_dir": str(self.output_dir),
            "manifest": self.manifest.to_dict(),
            "device": self.device.to_dict(),
            "metrics": dict(self.metrics),
            "artifacts": dict(self.artifacts),
        }


@runtime_checkable
class TrainingBackend(Protocol):
    """Hardware-agnostic protocol for training and exporting Soul Tree classifiers."""

    backend_type: str

    def train(
        self,
        tree: SoulTreeView,
        examples: Sequence[TrainingExample],
        output_dir: str | Path,
        config: TrainingConfig | None = None,
    ) -> TrainingResult:
        ...


# ---------------------------------------------------------------------------
# Dataset Loader (benchmark JSON, JSONL training files, or feedback JSONL)
# ---------------------------------------------------------------------------


def _extract_node_ids_from_record(
    record: Mapping[str, Any],
    tree: SoulTreeView,
) -> tuple[str, ...]:
    ids: list[str] = []
    seen: set[str] = set()

    for nid in record.get("node_ids") or ():
        s = str(nid).strip()
        if s and tree.get_node(s) is not None and s not in seen:
            seen.add(s)
            ids.append(s)

    raw_paths = record.get("expected_paths") or record.get("paths") or []
    for item in raw_paths:
        if isinstance(item, Mapping) and item.get("path"):
            cat = str(item.get("category") or "").strip().lower()
            path = [str(p) for p in item["path"]]
            node = tree.find_by_path(cat, path)
            if node is not None and node.id not in seen:
                seen.add(node.id)
                ids.append(node.id)

    if not ids and record.get("expected_path"):
        cat = str(record.get("expected_category") or "").strip().lower()
        path = [str(p) for p in record["expected_path"]]
        node = tree.find_by_path(cat, path)
        if node is not None:
            ids.append(node.id)

    return tuple(ids)


def load_training_examples(
    path: str | Path,
    tree: SoulTreeView,
    *,
    split: str | None = None,
) -> list[TrainingExample]:
    """Load training examples from benchmark JSON or JSONL into canonical ``TrainingExample`` rows."""
    target = Path(path)
    text = target.read_text(encoding="utf-8").strip()
    if not text:
        return []

    records: list[dict[str, Any]] = []
    if target.suffix.lower() == ".jsonl":
        for line in text.splitlines():
            line = line.strip()
            if line:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    records.append(parsed)
    else:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("cases"), list):
            records = [r for r in parsed["cases"] if isinstance(r, dict)]
        elif isinstance(parsed, list):
            records = [r for r in parsed if isinstance(r, dict)]
        else:
            raise ValueError(f"Unsupported dataset format: {target}")

    examples: list[TrainingExample] = []
    for rec in records:
        rec_split = str(rec.get("split") or "train")
        if split is not None and rec_split != split:
            continue
        title = str(rec.get("title") or "").strip()
        if not title:
            continue
        description = str(rec.get("description") or "").strip()
        expect_abstain = bool(rec.get("expect_abstain", False))
        node_ids = () if expect_abstain else _extract_node_ids_from_record(rec, tree)
        if not expect_abstain and not node_ids:
            continue
        examples.append(
            TrainingExample(
                title=title,
                description=description,
                node_ids=node_ids,
                expect_abstain=expect_abstain,
                split=rec_split,
                source=str(rec.get("source") or target.name),
            )
        )
    return examples


def _ancestor_chain(node_id: str, tree: SoulTreeView) -> list[str]:
    chain: list[str] = []
    cur: str | None = node_id
    while cur is not None:
        node = tree.get_node(cur)
        if node is None:
            break
        chain.append(node.id)
        cur = node.parent
    return chain


def _sigmoid(x: np.ndarray) -> np.ndarray:
    clipped = np.clip(x, -30.0, 30.0)
    return 1.0 / (1.0 + np.exp(-clipped))


def _encode_normalized(
    encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray],
    texts: Sequence[str],
) -> np.ndarray:
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    if hasattr(encoder, "encode") and callable(encoder.encode):
        vecs = np.asarray(encoder.encode(texts), dtype=np.float32)
    else:
        vecs = np.asarray(encoder(texts), dtype=np.float32)  # type: ignore[operator]
    if vecs.ndim == 1:
        vecs = vecs.reshape(1, -1)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return (vecs / np.maximum(norms, 1e-12)).astype(np.float32)


def _export_linear_head_onnx(
    weights: np.ndarray,
    biases: np.ndarray,
    output_path: Path,
) -> tuple[bool, str]:
    """Export the multi-label linear head (sigmoid(X @ W.T + b)) to ONNX if ``onnx`` is installed."""
    try:
        import onnx  # type: ignore[import-not-found]
        from onnx import TensorProto, helper, numpy_helper  # type: ignore[import-not-found]
    except ImportError:
        return False, "skipped: optional 'onnx' package not installed (portable prototypes.npz saved)"

    num_classes, dim = weights.shape
    w_init = numpy_helper.from_array(weights.T.astype(np.float32), name="W")
    b_init = numpy_helper.from_array(biases.astype(np.float32), name="B")

    x_in = helper.make_tensor_value_info("embeddings", TensorProto.FLOAT, ["batch", dim])
    y_out = helper.make_tensor_value_info("probabilities", TensorProto.FLOAT, ["batch", num_classes])

    matmul_node = helper.make_node("MatMul", inputs=["embeddings", "W"], outputs=["logits_mm"])
    add_node = helper.make_node("Add", inputs=["logits_mm", "B"], outputs=["logits"])
    sig_node = helper.make_node("Sigmoid", inputs=["logits"], outputs=["probabilities"])

    graph = helper.make_graph(
        [matmul_node, add_node, sig_node],
        "atma_prototype_multilabel_head",
        [x_in],
        [y_out],
        initializer=[w_init, b_init],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    onnx.save(model, str(output_path))
    return True, f"exported:{output_path.name}"


# ---------------------------------------------------------------------------
# Concrete Trainer 1: Hardware-Agnostic Prototype + Regularized Multi-Label Head
# ---------------------------------------------------------------------------


def _fit_balanced_linear_head(
    x64: np.ndarray,
    y64: np.ndarray,
    prototypes: np.ndarray,
    sample_weights: np.ndarray,
    *,
    epochs: int,
    learning_rate: float,
    l2_reg: float,
    max_pos_weight: float,
    init_scale: float = 4.5,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Fit a class-balanced, prototype-anchored multi-label logistic head in pure NumPy.

    Fixes severe N:1 negative-to-positive class imbalance on large Soul Trees by:
    1. Initializing weights around normalized node prototypes (``init_scale * proto``)
       with per-class midpoint biases instead of a collapsed global negative bias.
    2. Applying capped inverse-frequency ``pos_weight`` with effective-mass normalization
       so rare leaves are never drowned out by 100+ negative classes.
    3. Anchoring L2 regularization to the prototype prior (``l2 * (w - w_init)``) so
       low-count nodes refine smoothly without shrinking toward zero.
    """
    num_examples, _ = x64.shape
    num_classes = y64.shape[1]
    w_init = prototypes.astype(np.float64) * float(init_scale)
    w = w_init.copy()

    # Initialize per-class bias near the midpoint between positive and hard-negative sims.
    init_sims = x64 @ prototypes.astype(np.float64).T  # (N, C)
    b = np.full((num_classes,), -float(init_scale) * 0.46, dtype=np.float64)
    for c in range(num_classes):
        pos_mask = y64[:, c] > 0.5
        neg_mask = ~pos_mask
        if np.any(pos_mask) and np.any(neg_mask):
            pos_mean = float(init_sims[pos_mask, c].mean())
            neg_vals = init_sims[neg_mask, c]
            hard_neg = float(np.percentile(neg_vals, 90))
            midpoint = max(0.28, min(0.62, 0.52 * pos_mean + 0.48 * hard_neg))
            b[c] = -float(init_scale) * midpoint

    sw = sample_weights.astype(np.float64)[:, None]  # (N, 1)
    pos_counts = (y64 * sw).sum(axis=0)
    neg_counts = ((1.0 - y64) * sw).sum(axis=0)
    raw_ratio = np.where(
        pos_counts > 1e-6,
        np.maximum(neg_counts, 1.0) / np.maximum(pos_counts, 1.0),
        1.0,
    )
    pos_weight = np.clip(raw_ratio, 1.0, max(1.0, float(max_pos_weight)))
    # Normalize each class by its effective sample mass so gradients stay well-scaled
    # across both broad parents and rare deep leaves.
    eff_mass = np.maximum(pos_weight * pos_counts + neg_counts, 1.0)  # (C,)
    class_sample_w = sw * np.where(y64 > 0.5, pos_weight[None, :], 1.0) / eff_mass[None, :]

    lr = float(learning_rate)
    l2 = float(l2_reg)
    # Momentum-accelerated gradient descent for crisp convergence in <100ms on CPU.
    v_w = np.zeros_like(w)
    v_b = np.zeros_like(b)
    momentum = 0.80
    total_epochs = max(1, int(epochs))

    for epoch in range(total_epochs):
        logits = x64 @ w.T + b[None, :]  # (N, C)
        probs = _sigmoid(logits)
        # Hard-negative focus: modestly upweight negatives currently scoring > 0.20
        # so sibling confusion and errand false positives sharpen rapidly.
        hard_neg_boost = np.where((y64 < 0.5) & (probs > 0.20), 1.5, 1.0)
        diff = (probs - y64) * class_sample_w * hard_neg_boost
        grad_w = (diff.T @ x64) + l2 * (w - w_init)
        grad_b = diff.sum(axis=0) + 0.25 * l2 * b
        step_lr = lr * (0.5 + 0.5 * float(np.cos(np.pi * epoch / max(total_epochs, 1))))
        v_w = momentum * v_w + grad_w
        v_b = momentum * v_b + grad_b
        w -= step_lr * v_w
        b -= step_lr * v_b

    logits = x64 @ w.T + b[None, :]
    probs = _sigmoid(logits)
    eps = 1e-7
    bce = -(
        y64 * np.log(np.clip(probs, eps, 1.0)) * pos_weight[None, :]
        + (1.0 - y64) * np.log(np.clip(1.0 - probs, eps, 1.0))
    )
    final_loss = float((bce * sw / eff_mass[None, :]).sum() / max(num_classes, 1))
    return w.astype(np.float32), b.astype(np.float32), final_loss


def _compute_multifacet_proto_sims(
    vec: np.ndarray,
    prototypes: np.ndarray,
    pos_facet_vecs: np.ndarray | None,
    pos_facet_spans: np.ndarray | None,
    neg_facet_vecs: np.ndarray | None,
    neg_facet_spans: np.ndarray | None,
    *,
    exclude_penalty: float = 0.25,
) -> np.ndarray:
    """Compute sharp multi-facet cosine-prototype similarity + contrastive excludes penalty."""
    base_sims = np.clip(prototypes @ vec, 0.0, 1.0).astype(np.float32)
    if (
        pos_facet_vecs is None
        or pos_facet_spans is None
        or len(pos_facet_vecs) == 0
        or len(pos_facet_spans) != len(prototypes)
    ):
        return base_sims

    all_pos = pos_facet_vecs @ vec
    all_neg = (
        neg_facet_vecs @ vec
        if neg_facet_vecs is not None and len(neg_facet_vecs) > 0
        else np.zeros((0,), dtype=np.float32)
    )
    out = np.empty_like(base_sims)
    has_neg = neg_facet_spans is not None and len(neg_facet_spans) == len(prototypes)
    for idx in range(len(prototypes)):
        ps, pe = int(pos_facet_spans[idx, 0]), int(pos_facet_spans[idx, 1])
        if pe > ps:
            max_f = max(0.0, float(all_pos[ps:pe].max()))
            sim = min(1.0, 0.72 * max_f + 0.28 * float(base_sims[idx]))
        else:
            max_f = float(base_sims[idx])
            sim = max_f
        if has_neg and len(all_neg) > 0:
            ns, ne = int(neg_facet_spans[idx, 0]), int(neg_facet_spans[idx, 1])
            if ne > ns:
                neg_max = max(0.0, float(all_neg[ns:ne].max()))
                if neg_max > max_f * 0.90:
                    sim = max(0.0, sim - float(exclude_penalty) * neg_max)
        out[idx] = sim
    return out


class PrototypeHeadModel:
    """Portable inference model loaded from a ``PrototypeHeadTrainer`` artifact directory."""

    def __init__(
        self,
        *,
        manifest: ModelArtifactManifest,
        node_ids: Sequence[str],
        prototypes: np.ndarray,
        weights: np.ndarray | None,
        biases: np.ndarray | None,
        prototype_blend: float,
        encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray],
        pos_facet_vecs: np.ndarray | None = None,
        pos_facet_spans: np.ndarray | None = None,
        neg_facet_vecs: np.ndarray | None = None,
        neg_facet_spans: np.ndarray | None = None,
        exclude_penalty: float = 0.25,
        cal_a: float = 1.0,
        cal_b: float = 0.0,
        cal_min_raw: float = 0.0,
        cal_enabled: bool = False,
        recommended_threshold: float = 0.50,
    ) -> None:
        self.manifest = manifest
        self.node_ids = list(node_ids)
        self.prototypes = np.asarray(prototypes, dtype=np.float32)
        self.weights = np.asarray(weights, dtype=np.float32) if weights is not None else None
        self.biases = np.asarray(biases, dtype=np.float32) if biases is not None else None
        self.prototype_blend = float(prototype_blend)
        self.encoder = encoder
        self.pos_facet_vecs = (
            np.asarray(pos_facet_vecs, dtype=np.float32) if pos_facet_vecs is not None else None
        )
        self.pos_facet_spans = (
            np.asarray(pos_facet_spans, dtype=np.int32) if pos_facet_spans is not None else None
        )
        self.neg_facet_vecs = (
            np.asarray(neg_facet_vecs, dtype=np.float32) if neg_facet_vecs is not None else None
        )
        self.neg_facet_spans = (
            np.asarray(neg_facet_spans, dtype=np.int32) if neg_facet_spans is not None else None
        )
        self.exclude_penalty = float(exclude_penalty)
        self.cal_a = float(cal_a)
        self.cal_b = float(cal_b)
        self.cal_min_raw = float(cal_min_raw)
        self.cal_enabled = bool(cal_enabled)
        self.recommended_threshold = float(recommended_threshold)

    @classmethod
    def load(
        cls,
        artifact_dir: str | Path,
        *,
        encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray] | None = None,
        nlp_dir: str | Path | None = None,
        device: str = "auto",
    ) -> "PrototypeHeadModel":
        directory = Path(artifact_dir)
        manifest = ModelArtifactManifest.load(directory / "manifest.json")
        data = np.load(directory / "prototypes.npz", allow_pickle=False)
        node_ids = [str(nid) for nid in data["node_ids"].tolist()]
        prototypes = data["prototypes"].astype(np.float32)
        has_head = bool(int(data["has_linear_head"][0])) if "has_linear_head" in data else False
        weights = data["weights"].astype(np.float32) if has_head and "weights" in data else None
        biases = data["biases"].astype(np.float32) if has_head and "biases" in data else None
        blend = float(data["prototype_blend"][0]) if "prototype_blend" in data else 0.50
        pos_facet_vecs = data["pos_facet_vecs"].astype(np.float32) if "pos_facet_vecs" in data else None
        pos_facet_spans = data["pos_facet_spans"].astype(np.int32) if "pos_facet_spans" in data else None
        neg_facet_vecs = data["neg_facet_vecs"].astype(np.float32) if "neg_facet_vecs" in data else None
        neg_facet_spans = data["neg_facet_spans"].astype(np.int32) if "neg_facet_spans" in data else None
        exclude_penalty = float(data["exclude_penalty"][0]) if "exclude_penalty" in data else 0.25
        cal_params = data["calibration_params"].astype(np.float32) if "calibration_params" in data else None
        if cal_params is not None and len(cal_params) >= 4:
            cal_a, cal_b, cal_min_raw = float(cal_params[0]), float(cal_params[1]), float(cal_params[2])
            cal_enabled = bool(cal_params[3] > 0.5)
        else:
            cal_a, cal_b, cal_min_raw, cal_enabled = 1.0, 0.0, 0.0, False
        rec_thresh = (
            float(data["recommended_threshold"][0]) if "recommended_threshold" in data else 0.50
        )

        resolved_encoder = encoder
        if resolved_encoder is None:
            if nlp_dir is not None and (Path(nlp_dir) / "encoder.onnx").is_file():
                resolved_encoder = ONNXTextEncoder(nlp_dir, device=device)
            else:
                dim = int(prototypes.shape[1]) if prototypes.ndim == 2 and prototypes.shape[1] > 0 else 384
                resolved_encoder = HashingTextEncoder(dim=dim)

        return cls(
            manifest=manifest,
            node_ids=node_ids,
            prototypes=prototypes,
            weights=weights,
            biases=biases,
            prototype_blend=blend,
            encoder=resolved_encoder,
            pos_facet_vecs=pos_facet_vecs,
            pos_facet_spans=pos_facet_spans,
            neg_facet_vecs=neg_facet_vecs,
            neg_facet_spans=neg_facet_spans,
            exclude_penalty=exclude_penalty,
            cal_a=cal_a,
            cal_b=cal_b,
            cal_min_raw=cal_min_raw,
            cal_enabled=cal_enabled,
            recommended_threshold=rec_thresh,
        )

    def predict_raw_vector(self, vec: np.ndarray) -> np.ndarray:
        """Compute pre-coherence per-node scores from a normalized embedding vector."""
        proto_sims = _compute_multifacet_proto_sims(
            vec,
            self.prototypes,
            self.pos_facet_vecs,
            self.pos_facet_spans,
            self.neg_facet_vecs,
            self.neg_facet_spans,
            exclude_penalty=self.exclude_penalty,
        )
        if self.weights is not None and self.biases is not None:
            head_probs = _sigmoid(self.weights @ vec + self.biases).astype(np.float32)
            alpha = max(0.0, min(1.0, self.prototype_blend))
            combined = alpha * proto_sims + (1.0 - alpha) * head_probs
        else:
            combined = proto_sims

        if self.cal_enabled:
            eps = 1e-4
            clipped = np.clip(combined.astype(np.float64), eps, 1.0 - eps)
            logits = np.log(clipped / (1.0 - clipped))
            cal_vals = _sigmoid(self.cal_a * logits + self.cal_b).astype(np.float32)
            combined = np.where(
                combined < self.cal_min_raw,
                np.minimum(combined, cal_vals),
                cal_vals,
            )
        return np.clip(combined, 0.0, 1.0)

    def predict_scores(
        self,
        text: str,
        *,
        tree: SoulTreeView | None = None,
    ) -> dict[str, float]:
        """Predict C-HMCNN coherent probabilities for a single input text."""
        vec = _encode_normalized(self.encoder, [text])[0]  # (D,)
        combined = self.predict_raw_vector(vec)

        scores = {
            nid: round(max(0.0, min(1.0, float(val))), 6)
            for nid, val in zip(self.node_ids, combined)
        }
        if tree is not None:
            return enforce_hierarchy_coherence(scores, tree)
        return scores


class PrototypeHeadTrainer:
    """Hardware-agnostic trainer building normalized node prototypes + multi-label logistic head.

    Works out-of-the-box on CPU, CUDA, ROCm, or MPS using any pluggable ``TextEncoder``
    and pure NumPy L2-regularized multi-label BCE optimization with hierarchical ancestor
    propagation and C-HMCNN max-constraint enforcement.
    """

    backend_type = "prototype_head"

    def __init__(
        self,
        *,
        encoder: TextEncoder | Callable[[Sequence[str]], np.ndarray] | None = None,
        nlp_dir: str | Path | None = None,
        encoder_name: str = "",
    ) -> None:
        self._encoder = encoder
        self.nlp_dir = Path(nlp_dir) if nlp_dir else None
        self.encoder_name = encoder_name

    def _resolve_encoder(self, device: ComputeDevice) -> tuple[Any, str]:
        if self._encoder is not None:
            return self._encoder, self.encoder_name or type(self._encoder).__name__
        if self.nlp_dir is not None and (self.nlp_dir / "encoder.onnx").is_file():
            return ONNXTextEncoder(self.nlp_dir, device=device.kind), "onnx:all-MiniLM-L6-v2"
        return HashingTextEncoder(dim=384), "hashing-384"

    def train(
        self,
        tree: SoulTreeView,
        examples: Sequence[TrainingExample],
        output_dir: str | Path,
        config: TrainingConfig | None = None,
    ) -> TrainingResult:
        cfg = config or TrainingConfig()
        device = detect_compute_device(cfg.device)
        encoder, enc_id = self._resolve_encoder(device)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        nodes = list(tree.nodes)
        node_ids = [n.id for n in nodes]
        id_to_idx = {nid: idx for idx, nid in enumerate(node_ids)}

        # 1. Build base node prototypes from multi-facet Soul Tree node representations
        #    (keeping `excludes` strictly in a separate contrastive channel).
        all_facets: list[str] = []
        facet_spans: list[tuple[int, int]] = []
        all_neg_facets: list[str] = []
        neg_facet_spans: list[tuple[int, int]] = []
        node_docs: list[str] = []
        tree_seed_examples: list[TrainingExample] = []
        for n in nodes:
            node_docs.append(build_node_document(n, tree)[0])
            pf, nf = build_node_facets(n, tree)
            st = len(all_facets)
            all_facets.extend(pf)
            facet_spans.append((st, len(all_facets)))
            nst = len(all_neg_facets)
            all_neg_facets.extend(nf)
            neg_facet_spans.append((nst, len(all_neg_facets)))
            for ex_text in n.examples:
                tree_seed_examples.append(
                    TrainingExample(title=ex_text, node_ids=(n.id,), source="soul_tree")
                )

        doc_vecs = _encode_normalized(encoder, node_docs)
        dim = int(doc_vecs.shape[1]) if doc_vecs.ndim == 2 else 384
        facet_vecs = (
            _encode_normalized(encoder, all_facets)
            if all_facets
            else np.zeros((0, dim), dtype=np.float32)
        )
        neg_facet_vecs = (
            _encode_normalized(encoder, all_neg_facets)
            if all_neg_facets
            else np.zeros((0, dim), dtype=np.float32)
        )
        pos_spans_arr = np.asarray(facet_spans, dtype=np.int32)
        neg_spans_arr = np.asarray(neg_facet_spans, dtype=np.int32)

        proto_vecs = np.zeros_like(doc_vecs)
        for idx, (st, en) in enumerate(facet_spans):
            if en > st:
                mean_f = facet_vecs[st:en].mean(axis=0)
                mean_f = mean_f / max(float(np.linalg.norm(mean_f)), 1e-12)
                blended_p = 0.65 * mean_f + 0.35 * doc_vecs[idx]
                proto_vecs[idx] = blended_p / max(float(np.linalg.norm(blended_p)), 1e-12)
            else:
                proto_vecs[idx] = doc_vecs[idx]

        # 2. Encode labeled training examples + Soul Tree seed examples (propagating
        #    positives up to ancestors for hierarchical consistency).
        user_examples = [ex for ex in examples if ex.text]
        valid_examples = [*tree_seed_examples, *user_examples]
        n_seed = len(tree_seed_examples)
        x_train = (
            _encode_normalized(encoder, [ex.text for ex in valid_examples])
            if valid_examples
            else np.zeros((0, dim), dtype=np.float32)
        )
        num_examples = len(valid_examples)
        num_classes = len(node_ids)
        y_train = np.zeros((num_examples, num_classes), dtype=np.float32)
        sample_weights = np.ones((num_examples,), dtype=np.float32)

        for row_idx, ex in enumerate(valid_examples):
            is_user = row_idx >= n_seed
            if ex.expect_abstain:
                sample_weights[row_idx] = 2.5 if is_user else 1.5
                continue
            sample_weights[row_idx] = 2.0 if is_user else 1.0
            for nid in ex.node_ids:
                for anc_id in _ancestor_chain(nid, tree):
                    if anc_id in id_to_idx:
                        y_train[row_idx, id_to_idx[anc_id]] = 1.0

        # Blend node document prototypes with empirical mean embeddings of positive examples.
        prototypes = proto_vecs.copy()
        if num_examples > 0:
            for cls_idx in range(num_classes):
                pos_mask = y_train[:, cls_idx] > 0.5
                if np.any(pos_mask):
                    emp_mean = x_train[pos_mask].mean(axis=0)
                    emp_norm = float(np.linalg.norm(emp_mean))
                    if emp_norm > 1e-12:
                        emp_mean = emp_mean / emp_norm
                        blended = 0.50 * prototypes[cls_idx] + 0.50 * emp_mean
                        prototypes[cls_idx] = blended / max(float(np.linalg.norm(blended)), 1e-12)

        # 3. Train balanced, prototype-anchored multi-label logistic head.
        weights: np.ndarray | None = None
        biases: np.ndarray | None = None
        final_loss = 0.0
        if cfg.use_linear_head and num_examples > 0 and num_classes > 0:
            weights, biases, final_loss = _fit_balanced_linear_head(
                x_train.astype(np.float64),
                y_train.astype(np.float64),
                prototypes,
                sample_weights,
                epochs=cfg.epochs,
                learning_rate=cfg.learning_rate,
                l2_reg=cfg.l2_reg,
                max_pos_weight=cfg.max_pos_weight,
            )

        # 3b. Cross-validated threshold & Platt probability calibration strictly on
        #     the supplied training/dev_cal user_examples (zero holdout leakage!).
        cal_a, cal_b, cal_min_raw, cal_enabled = 1.0, 0.0, 0.0, False
        recommended_threshold = 0.50
        if cfg.calibrate_head and len(user_examples) >= 15 and num_classes > 0:
            from .calibration import fit_platt
            from .flat_discriminative import select_multilabel_nodes

            rng = np.random.default_rng(int(cfg.seed))
            user_indices = np.arange(n_seed, num_examples)
            perm = rng.permutation(len(user_indices))
            n_folds = min(5, max(2, len(user_indices) // 5))
            oof_scores_list: list[tuple[TrainingExample, dict[str, float]]] = []
            abstain_oof_max: list[float] = []
            seed_indices = np.arange(0, n_seed)

            for fold in range(n_folds):
                val_pos = perm[fold::n_folds]
                tr_pos = np.setdiff1d(perm, val_pos)
                tr_rows = np.concatenate([seed_indices, user_indices[tr_pos]])
                val_rows = user_indices[val_pos]

                if cfg.use_linear_head:
                    w_f, b_f, _ = _fit_balanced_linear_head(
                        x_train[tr_rows].astype(np.float64),
                        y_train[tr_rows].astype(np.float64),
                        proto_vecs,
                        sample_weights[tr_rows],
                        epochs=max(40, int(cfg.epochs * 0.75)),
                        learning_rate=cfg.learning_rate,
                        l2_reg=cfg.l2_reg,
                        max_pos_weight=cfg.max_pos_weight,
                    )
                else:
                    w_f, b_f = None, None

                fold_model = PrototypeHeadModel(
                    manifest=ModelArtifactManifest(
                        backend_type=self.backend_type,
                        model_id=cfg.model_id or enc_id,
                        tree_hash=compute_tree_hash(tree),
                        hardware_target=device.kind,
                    ),
                    node_ids=node_ids,
                    prototypes=proto_vecs,
                    weights=w_f,
                    biases=b_f,
                    prototype_blend=cfg.prototype_blend,
                    encoder=encoder,
                    pos_facet_vecs=facet_vecs,
                    pos_facet_spans=pos_spans_arr,
                    neg_facet_vecs=neg_facet_vecs,
                    neg_facet_spans=neg_spans_arr,
                    exclude_penalty=cfg.exclude_penalty,
                )
                for ridx in val_rows:
                    ex = valid_examples[int(ridx)]
                    vec = x_train[int(ridx)]
                    raw_vec = fold_model.predict_raw_vector(vec)
                    raw_map = {nid: float(v) for nid, v in zip(node_ids, raw_vec)}
                    coh = enforce_hierarchy_coherence(raw_map, tree)
                    oof_scores_list.append((ex, coh))
                    if ex.expect_abstain:
                        abstain_oof_max.append(max(coh.values(), default=0.0))

            # Pick the global raw score threshold that maximizes strict full-set exact
            # match on out-of-fold user_examples, then fit a bounded Platt map on the
            # answered OOF points above the floor so probabilities align with the 0.80 gate.
            best_th = 0.45
            best_score = -1.0
            for th in np.linspace(0.32, 0.72, 21):
                hits = 0
                for ex, coh in oof_scores_list:
                    sel = select_multilabel_nodes(
                        coh,
                        tree,
                        primary_threshold=float(th),
                        secondary_threshold=float(th),
                        secondary_min_ratio=0.85,
                        max_tags=2,
                    )
                    pred_ids = {n.id for n, _ in sel}
                    if ex.expect_abstain:
                        if not pred_ids:
                            hits += 1
                    else:
                        if pred_ids == set(ex.node_ids):
                            hits += 1
                acc = hits / max(len(oof_scores_list), 1)
                if acc > best_score:
                    best_score = acc
                    best_th = float(th)

            recommended_threshold = round(best_th, 4)
            # Compute raw floor from abstains + best threshold so Platt never lifts errands.
            cal_min_raw = round(
                max(
                    best_th * 0.92,
                    float(np.percentile(abstain_oof_max, 80)) if abstain_oof_max else best_th * 0.92,
                ),
                4,
            )
            platt_points: list[tuple[float, bool]] = []
            for ex, coh in oof_scores_list:
                sel = select_multilabel_nodes(
                    coh,
                    tree,
                    primary_threshold=best_th,
                    secondary_threshold=best_th,
                    secondary_min_ratio=0.85,
                    max_tags=2,
                )
                if not sel:
                    continue
                pred_ids = {n.id for n, _ in sel}
                top_conf = float(sel[0][1])
                ok = (not ex.expect_abstain) and (pred_ids == set(ex.node_ids))
                platt_points.append((top_conf, ok))
            if len(platt_points) >= 10:
                a_fit, b_fit = fit_platt(platt_points, l2=0.15)
                if a_fit > 0.1:
                    cal_a = round(float(a_fit), 4)
                    cal_b = round(float(b_fit), 4)
                    cal_enabled = True

        # Evaluate training-set C-HMCNN coherent fit metrics for visibility.
        train_exact = 0
        if num_examples > 0:
            temp_model = PrototypeHeadModel(
                manifest=ModelArtifactManifest(
                    backend_type=self.backend_type,
                    model_id=cfg.model_id or enc_id,
                    tree_hash=compute_tree_hash(tree),
                    hardware_target=device.kind,
                ),
                node_ids=node_ids,
                prototypes=prototypes,
                weights=weights,
                biases=biases,
                prototype_blend=cfg.prototype_blend,
                encoder=encoder,
                pos_facet_vecs=facet_vecs,
                pos_facet_spans=pos_spans_arr,
                neg_facet_vecs=neg_facet_vecs,
                neg_facet_spans=neg_spans_arr,
                exclude_penalty=cfg.exclude_penalty,
                cal_a=cal_a,
                cal_b=cal_b,
                cal_min_raw=cal_min_raw,
                cal_enabled=cal_enabled,
                recommended_threshold=recommended_threshold,
            )
            for row_idx, ex in enumerate(valid_examples):
                raw_vec = temp_model.predict_raw_vector(x_train[row_idx])
                scores = enforce_hierarchy_coherence(
                    {nid: float(v) for nid, v in zip(node_ids, raw_vec)}, tree
                )
                if ex.expect_abstain:
                    if not scores or max(scores.values()) < 0.5:
                        train_exact += 1
                else:
                    top_id = max(scores.items(), key=lambda kv: kv[1])[0] if scores else ""
                    if top_id in ex.node_ids or any(top_id in _ancestor_chain(nid, tree) for nid in ex.node_ids):
                        train_exact += 1

        # 4. Save portable artifacts + optional ONNX export.
        npz_path = out_dir / "prototypes.npz"
        save_kwargs: dict[str, Any] = {
            "node_ids": np.asarray(node_ids),
            "prototypes": prototypes.astype(np.float32),
            "has_linear_head": np.asarray([1 if weights is not None else 0], dtype=np.int8),
            "prototype_blend": np.asarray([float(cfg.prototype_blend)], dtype=np.float32),
            "pos_facet_vecs": facet_vecs.astype(np.float32),
            "pos_facet_spans": pos_spans_arr,
            "neg_facet_vecs": neg_facet_vecs.astype(np.float32),
            "neg_facet_spans": neg_spans_arr,
            "exclude_penalty": np.asarray([float(cfg.exclude_penalty)], dtype=np.float32),
            "calibration_params": np.asarray(
                [cal_a, cal_b, cal_min_raw, 1.0 if cal_enabled else 0.0], dtype=np.float32
            ),
            "recommended_threshold": np.asarray([float(recommended_threshold)], dtype=np.float32),
        }
        if weights is not None and biases is not None:
            save_kwargs["weights"] = weights
            save_kwargs["biases"] = biases
        np.savez(npz_path, **save_kwargs)

        artifacts: dict[str, str] = {"prototypes": str(npz_path)}
        onnx_status = "not_requested"
        if cfg.export_onnx and weights is not None and biases is not None:
            onnx_path = out_dir / "head.onnx"
            exported, onnx_status = _export_linear_head_onnx(weights, biases, onnx_path)
            if exported:
                artifacts["onnx_head"] = str(onnx_path)

        metrics = {
            "num_examples": len(user_examples),
            "num_tree_seed_examples": len(tree_seed_examples),
            "num_nodes": num_classes,
            "embedding_dim": dim,
            "train_bce_loss": round(final_loss, 5),
            "train_top1_hierarchy_acc": round(train_exact / num_examples, 4) if num_examples else None,
            "recommended_threshold": recommended_threshold,
            "calibration_enabled": cal_enabled,
        }
        manifest = ModelArtifactManifest(
            backend_type=self.backend_type,
            model_id=cfg.model_id or enc_id,
            tree_hash=compute_tree_hash(tree),
            tree_name=tree.name,
            hardware_target=device.kind,
            node_ids=node_ids,
            calibration_params={
                "a": cal_a,
                "b": cal_b,
                "min_raw": cal_min_raw,
                "enabled": cal_enabled,
                "recommended_threshold": recommended_threshold,
            },
            metrics=metrics,
            extra={
                "encoder": enc_id,
                "use_linear_head": bool(weights is not None),
                "prototype_blend": float(cfg.prototype_blend),
                "max_pos_weight": float(cfg.max_pos_weight),
                "onnx_export_status": onnx_status,
            },
        )
        manifest_path = manifest.save(out_dir / "manifest.json")
        artifacts["manifest"] = str(manifest_path)

        return TrainingResult(
            output_dir=out_dir,
            manifest=manifest,
            device=device,
            metrics=metrics,
            artifacts=artifacts,
        )


# ---------------------------------------------------------------------------
# Concrete Trainer 2: Standard PyTorch / HuggingFace Multi-Label Fine-Tuner
# ---------------------------------------------------------------------------


class PyTorchEncoderTrainer:
    """Hardware-agnostic PyTorch/HuggingFace multi-label BCE fine-tuner with ONNX export.

    Runs identically across NVIDIA CUDA, AMD ROCm (via ``torch.cuda``), Apple Silicon MPS,
    and CPU. PyTorch and Transformers are imported lazily so base CI remains lightweight.
    """

    backend_type = "pytorch_encoder"

    def __init__(self, *, base_model: str = "sentence-transformers/all-MiniLM-L6-v2") -> None:
        self.base_model = base_model

    def train(
        self,
        tree: SoulTreeView,
        examples: Sequence[TrainingExample],
        output_dir: str | Path,
        config: TrainingConfig | None = None,
    ) -> TrainingResult:
        cfg = config or TrainingConfig(epochs=3, learning_rate=2e-5, batch_size=16)
        device = detect_compute_device(cfg.device)
        try:
            import torch  # type: ignore[import-not-found]
            import torch.nn as nn  # type: ignore[import-not-found]
            from transformers import AutoModel, AutoTokenizer  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "PyTorchEncoderTrainer requires optional packages 'torch' and 'transformers'. "
                "Install with: pip install torch transformers "
                "(supports NVIDIA CUDA, AMD ROCm, Apple Silicon MPS, and CPU)."
            ) from exc

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        model_id = cfg.model_id or self.base_model
        torch.manual_seed(cfg.seed)
        torch_dev = torch.device(device.torch_device)

        nodes = list(tree.nodes)
        node_ids = [n.id for n in nodes]
        id_to_idx = {nid: idx for idx, nid in enumerate(node_ids)}
        valid_examples = [ex for ex in examples if ex.text]
        if not valid_examples:
            raise ValueError("PyTorchEncoderTrainer requires at least one labeled training example.")

        tokenizer = AutoTokenizer.from_pretrained(model_id)
        backbone = AutoModel.from_pretrained(model_id)
        hidden_size = int(backbone.config.hidden_size)

        class MultiLabelSoulTreeNet(nn.Module):
            def __init__(self, enc: Any, num_labels: int) -> None:
                super().__init__()
                self.encoder = enc
                self.head = nn.Linear(hidden_size, num_labels)

            def forward(self, input_ids: Any, attention_mask: Any) -> Any:
                out = self.encoder(input_ids=input_ids, attention_mask=attention_mask)
                token_emb = out.last_hidden_state
                mask = attention_mask.unsqueeze(-1).float()
                pooled = (token_emb * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-6)
                return self.head(pooled)

        net = MultiLabelSoulTreeNet(backbone, len(node_ids)).to(torch_dev)
        optimizer = torch.optim.AdamW(
            net.parameters(), lr=float(cfg.learning_rate), weight_decay=float(cfg.l2_reg)
        )
        criterion = nn.BCEWithLogitsLoss()

        # Build parent-propagated multi-label targets.
        targets = torch.zeros((len(valid_examples), len(node_ids)), dtype=torch.float32)
        for row_idx, ex in enumerate(valid_examples):
            if ex.expect_abstain:
                continue
            for nid in ex.node_ids:
                for anc_id in _ancestor_chain(nid, tree):
                    if anc_id in id_to_idx:
                        targets[row_idx, id_to_idx[anc_id]] = 1.0

        texts = [ex.text for ex in valid_examples]
        net.train()
        final_loss = 0.0
        bs = max(1, int(cfg.batch_size))
        for _ in range(max(1, int(cfg.epochs))):
            epoch_loss = 0.0
            steps = 0
            for start in range(0, len(texts), bs):
                batch_texts = texts[start : start + bs]
                batch_y = targets[start : start + bs].to(torch_dev)
                encoded = tokenizer(
                    batch_texts,
                    padding=True,
                    truncation=True,
                    max_length=256,
                    return_tensors="pt",
                )
                input_ids = encoded["input_ids"].to(torch_dev)
                attention_mask = encoded["attention_mask"].to(torch_dev)
                optimizer.zero_grad()
                logits = net(input_ids=input_ids, attention_mask=attention_mask)
                loss = criterion(logits, batch_y)
                loss.backward()
                optimizer.step()
                epoch_loss += float(loss.item())
                steps += 1
            final_loss = epoch_loss / max(steps, 1)

        # Save PyTorch weights + tokenizer.
        weights_path = out_dir / "model.pt"
        torch.save(
            {"state_dict": net.state_dict(), "model_id": model_id, "node_ids": node_ids},
            weights_path,
        )
        tokenizer.save_pretrained(str(out_dir / "tokenizer"))

        artifacts: dict[str, str] = {
            "weights": str(weights_path),
            "tokenizer_dir": str(out_dir / "tokenizer"),
        }
        onnx_status = "not_requested"
        if cfg.export_onnx:
            onnx_path = out_dir / "model.onnx"
            net.eval()
            sample = tokenizer(
                [texts[0]], padding=True, truncation=True, max_length=128, return_tensors="pt"
            )
            torch.onnx.export(
                net.to("cpu"),
                (sample["input_ids"], sample["attention_mask"]),
                str(onnx_path),
                input_names=["input_ids", "attention_mask"],
                output_names=["logits"],
                dynamic_axes={
                    "input_ids": {0: "batch", 1: "seq"},
                    "attention_mask": {0: "batch", 1: "seq"},
                    "logits": {0: "batch"},
                },
                opset_version=14,
            )
            artifacts["onnx_model"] = str(onnx_path)
            onnx_status = f"exported:{onnx_path.name}"

        metrics = {
            "num_examples": len(valid_examples),
            "num_nodes": len(node_ids),
            "train_bce_loss": round(final_loss, 5),
        }
        manifest = ModelArtifactManifest(
            backend_type=self.backend_type,
            model_id=model_id,
            tree_hash=compute_tree_hash(tree),
            tree_name=tree.name,
            hardware_target=device.kind,
            node_ids=node_ids,
            metrics=metrics,
            extra={"onnx_export_status": onnx_status, "torch_device": device.torch_device},
        )
        manifest_path = manifest.save(out_dir / "manifest.json")
        artifacts["manifest"] = str(manifest_path)

        return TrainingResult(
            output_dir=out_dir,
            manifest=manifest,
            device=device,
            metrics=metrics,
            artifacts=artifacts,
        )


# ---------------------------------------------------------------------------
# Concrete Trainer 3: Optional Apple Silicon MLX Plugin Adapter Slot
# ---------------------------------------------------------------------------


class OptionalMLXTrainerAdapter:
    """Strictly optional Apple Silicon MLX adapter slot.

    Atma's base training stack is hardware-agnostic (NumPy/ONNX/PyTorch across CUDA,
    ROCm, MPS, and CPU). This adapter exists only as an optional plugin slot if a user
    explicitly installs ``mlx`` on Apple Silicon and passes ``--backend mlx_optional``.
    """

    backend_type = "mlx_optional"

    def __init__(self, *, delegate: Callable[..., TrainingResult] | None = None) -> None:
        self._delegate = delegate

    @staticmethod
    def is_available() -> bool:
        try:
            return importlib.util.find_spec("mlx") is not None
        except (ImportError, ValueError):
            return False

    def train(
        self,
        tree: SoulTreeView,
        examples: Sequence[TrainingExample],
        output_dir: str | Path,
        config: TrainingConfig | None = None,
    ) -> TrainingResult:
        if self._delegate is not None:
            return self._delegate(tree, examples, output_dir, config)
        if not self.is_available():
            raise ImportError(
                "MLX is an optional Apple Silicon accelerator plugin and is not installed. "
                "Use '--backend prototype_head' or '--backend pytorch_encoder' for hardware-agnostic "
                "training on NVIDIA CUDA, AMD ROCm, Apple Silicon MPS, or CPU — or install 'mlx' "
                "locally on Apple Silicon to enable this optional adapter."
            )
        # When MLX is installed locally, delegate through PrototypeHeadTrainer while
        # tagging the manifest with mlx_optional accelerator metadata unless a custom
        # MLX fine-tune plugin is registered.
        cfg = config or TrainingConfig()
        base = PrototypeHeadTrainer().train(tree, examples, output_dir, cfg)
        manifest = ModelArtifactManifest.from_dict(base.manifest.to_dict())
        manifest.backend_type = self.backend_type
        manifest.extra["mlx_available"] = True
        manifest.save(Path(output_dir) / "manifest.json")
        return TrainingResult(
            output_dir=base.output_dir,
            manifest=manifest,
            device=base.device,
            metrics=base.metrics,
            artifacts=base.artifacts,
        )


def get_training_backend(name: str, **kwargs: Any) -> TrainingBackend:
    """Resolve a hardware-agnostic training backend by name."""
    key = (name or "").strip().lower()
    if key in ("prototype_head", "prototype"):
        return PrototypeHeadTrainer(**kwargs)
    if key in ("pytorch_encoder", "pytorch", "hf"):
        return PyTorchEncoderTrainer(**kwargs)
    if key in ("mlx_optional", "mlx"):
        return OptionalMLXTrainerAdapter(**kwargs)
    raise KeyError(
        f"Unknown training backend {name!r}. Choose one of: prototype_head, pytorch_encoder, mlx_optional."
    )


# ---------------------------------------------------------------------------
# CLI entrypoint (invoked by scripts/atma-train)
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atma-train",
        description="Hardware-agnostic Soul Tree classifier trainer (CUDA / ROCm / MPS / CPU).",
    )
    parser.add_argument(
        "--backend",
        default="prototype_head",
        choices=["prototype_head", "pytorch_encoder", "mlx_optional"],
        help="Training backend (default: prototype_head).",
    )
    parser.add_argument("--tree", default=None, help="Path to Soul Tree YAML file.")
    parser.add_argument("--dataset", default=None, help="Path to benchmark JSON or training JSONL.")
    parser.add_argument("--split", default=None, help="Optional split filter (e.g. dev_cal, train).")
    parser.add_argument("--output-dir", default=None, help="Directory to write portable model artifacts.")
    parser.add_argument(
        "--device",
        default="auto",
        choices=["auto", "cpu", "cuda", "rocm", "mps"],
        help="Target compute device (default: auto).",
    )
    parser.add_argument("--epochs", type=int, default=80, help="Training epochs.")
    parser.add_argument("--batch-size", type=int, default=16, help="Mini-batch size.")
    parser.add_argument("--lr", type=float, default=0.25, help="Learning rate.")
    parser.add_argument("--l2-reg", type=float, default=1e-2, help="L2 regularization strength.")
    parser.add_argument("--no-linear-head", action="store_true", help="Build prototypes only (skip linear head).")
    parser.add_argument("--export-onnx", action="store_true", help="Export trained model/head to ONNX.")
    parser.add_argument("--nlp-dir", default=None, help="Optional local ONNX encoder directory.")
    parser.add_argument("--model-id", default="", help="Optional backbone model id.")
    parser.add_argument(
        "--check-device",
        action="store_true",
        help="Inspect detected compute device and ONNX Execution Providers, then exit.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    device = detect_compute_device(args.device)
    if args.check_device:
        if args.json:
            print(json.dumps({"device": device.to_dict()}, indent=2))
        else:
            print(f"Device kind:      {device.kind}")
            print(f"Accelerator:      {device.accelerator_name}")
            print(f"PyTorch device:   {device.torch_device}")
            print(f"ONNX providers:   {', '.join(device.onnx_providers)}")
            print(f"Optional MLX:     {'available' if device.mlx_available else 'not installed'}")
        return 0

    if not args.dataset or not args.output_dir:
        parser.error("--dataset and --output-dir are required unless --check-device is set.")

    tree = SoulTreeView.load_default(args.tree)
    examples = load_training_examples(args.dataset, tree, split=args.split)

    backend_kwargs: dict[str, Any] = {}
    if args.backend == "prototype_head" and args.nlp_dir:
        backend_kwargs["nlp_dir"] = args.nlp_dir
    elif args.backend == "pytorch_encoder" and args.model_id:
        backend_kwargs["base_model"] = args.model_id

    backend = get_training_backend(args.backend, **backend_kwargs)
    cfg = TrainingConfig(
        device=args.device,
        epochs=args.epochs,
        batch_size=args.batch_size,
        learning_rate=args.lr,
        l2_reg=args.l2_reg,
        use_linear_head=not args.no_linear_head,
        export_onnx=args.export_onnx,
        model_id=args.model_id,
    )
    try:
        result = backend.train(tree, examples, args.output_dir, cfg)
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, indent=2))
        else:
            print(f"atma-train: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(f"Backend:          {result.manifest.backend_type}")
        print(f"Device:           {result.device.kind} ({result.device.accelerator_name})")
        print(f"Soul Tree:        {result.manifest.tree_name} ({result.manifest.tree_hash[:12]}...)")
        print(f"Examples:         {result.metrics.get('num_examples', 0)}")
        print(f"Output dir:       {result.output_dir}")
        for name, path in sorted(result.artifacts.items()):
            print(f"  - {name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

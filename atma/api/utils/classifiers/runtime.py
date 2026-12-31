"""Hardware-agnostic compute runtime, hosted classifier client, and portable model manifest.

This module decouples Atma classifiers and trainers from any single hardware vendor:
- Detects accelerators across NVIDIA CUDA, AMD ROCm (via PyTorch HIP/CUDA & ONNX ROCm EP),
  Apple Silicon (MPS / CoreML EP), DirectML, and CPU.
- Probes optional MLX availability without ever importing ``mlx`` as a hard dependency.
- Provides ``HostedClassifierClient`` implementing ``SoulTreeClassifier`` over HTTP JSON
  for future centralized hosted classifier services.
- Defines ``ModelArtifactManifest`` for portable local model saving/loading across machines.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .base import (
    ClassificationResult,
    DrillStep,
    SoulTreeView,
    TreeNode,
    register_classifier,
)

SUPPORTED_DEVICE_TARGETS: frozenset[str] = frozenset(
    {"auto", "cpu", "cuda", "rocm", "mps", "coreml", "dml"}
)

DEFAULT_ONNX_EP_CASCADE: tuple[str, ...] = (
    "CUDAExecutionProvider",
    "ROCMExecutionProvider",
    "CoreMLExecutionProvider",
    "DmlExecutionProvider",
    "CPUExecutionProvider",
)

_PREFERRED_TO_ONNX_EP: dict[str, tuple[str, ...]] = {
    "auto": DEFAULT_ONNX_EP_CASCADE,
    "cpu": ("CPUExecutionProvider",),
    "cuda": ("CUDAExecutionProvider", "CPUExecutionProvider"),
    "rocm": ("ROCMExecutionProvider", "CPUExecutionProvider"),
    "mps": ("CoreMLExecutionProvider", "CPUExecutionProvider"),
    "coreml": ("CoreMLExecutionProvider", "CPUExecutionProvider"),
    "dml": ("DmlExecutionProvider", "CPUExecutionProvider"),
}


@dataclass(frozen=True)
class ComputeDevice:
    """Normalized hardware compute description across PyTorch, ONNX Runtime, and optional MLX."""

    kind: str  # "cuda" | "rocm" | "mps" | "dml" | "cpu"
    torch_device: str  # "cuda" | "mps" | "cpu"
    onnx_providers: tuple[str, ...]
    mlx_available: bool = False
    is_rocm: bool = False
    accelerator_name: str = "CPU"
    requested: str = "auto"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "torch_device": self.torch_device,
            "onnx_providers": list(self.onnx_providers),
            "mlx_available": self.mlx_available,
            "is_rocm": self.is_rocm,
            "accelerator_name": self.accelerator_name,
            "requested": self.requested,
        }


def is_mlx_available() -> bool:
    """Check whether optional ``mlx`` is installed without importing it."""
    try:
        return importlib.util.find_spec("mlx") is not None
    except (ImportError, ValueError):
        return False


def _available_onnx_providers() -> list[str]:
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]

        providers = list(ort.get_available_providers())
        if "CPUExecutionProvider" not in providers:
            providers.append("CPUExecutionProvider")
        return providers
    except Exception:
        return ["CPUExecutionProvider"]


def detect_onnx_providers(
    preferred: str = "auto",
    *,
    available: Sequence[str] | None = None,
) -> list[str]:
    """Resolve an ordered ONNX Runtime Execution Provider cascade ending with CPU."""
    target = (preferred or "auto").strip().lower()
    if target not in SUPPORTED_DEVICE_TARGETS:
        raise ValueError(
            f"Unsupported device target {preferred!r}. Choose from: {sorted(SUPPORTED_DEVICE_TARGETS)}"
        )
    avail = list(available) if available is not None else _available_onnx_providers()
    avail_set = set(avail)
    cascade = _PREFERRED_TO_ONNX_EP[target]
    selected = [ep for ep in cascade if ep in avail_set]
    if "CPUExecutionProvider" not in selected:
        selected.append("CPUExecutionProvider")
    return selected


def _probe_torch_backend() -> dict[str, Any]:
    """Inspect PyTorch accelerator availability without failing when PyTorch is absent."""
    info: dict[str, Any] = {
        "installed": False,
        "cuda_available": False,
        "is_rocm": False,
        "mps_available": False,
        "cuda_device_name": "",
    }
    try:
        import torch  # type: ignore[import-not-found]
    except Exception:
        return info

    info["installed"] = True
    try:
        hip_ver = getattr(getattr(torch, "version", None), "hip", None)
        info["is_rocm"] = bool(hip_ver)
    except Exception:
        info["is_rocm"] = False

    try:
        if torch.cuda.is_available():
            info["cuda_available"] = True
            try:
                info["cuda_device_name"] = str(torch.cuda.get_device_name(0))
            except Exception:
                info["cuda_device_name"] = "AMD ROCm GPU" if info["is_rocm"] else "NVIDIA CUDA GPU"
    except Exception:
        pass

    try:
        mps_mod = getattr(getattr(torch, "backends", None), "mps", None)
        if mps_mod is not None and mps_mod.is_available():
            info["mps_available"] = True
    except Exception:
        pass

    return info


def detect_compute_device(
    preferred: str = "auto",
    *,
    strict: bool = False,
    torch_probe: Mapping[str, Any] | None = None,
    onnx_available: Sequence[str] | None = None,
    mlx_probe: bool | None = None,
) -> ComputeDevice:
    """Detect the best available compute device across CUDA, ROCm, MPS, DirectML, and CPU.

    ``torch_probe``, ``onnx_available``, and ``mlx_probe`` may be supplied in tests to
    deterministically verify behavior across all hardware platforms on any CI machine.
    """
    target = (preferred or "auto").strip().lower()
    if target not in SUPPORTED_DEVICE_TARGETS:
        raise ValueError(
            f"Unsupported device target {preferred!r}. Choose from: {sorted(SUPPORTED_DEVICE_TARGETS)}"
        )

    tinfo = dict(torch_probe) if torch_probe is not None else _probe_torch_backend()
    onnx_eps = tuple(detect_onnx_providers(target, available=onnx_available))
    mlx_ok = bool(mlx_probe) if mlx_probe is not None else is_mlx_available()

    cuda_ok = bool(tinfo.get("cuda_available"))
    is_rocm = bool(tinfo.get("is_rocm"))
    mps_ok = bool(tinfo.get("mps_available"))
    cuda_name = str(tinfo.get("cuda_device_name") or ("AMD ROCm GPU" if is_rocm else "NVIDIA CUDA GPU"))

    if target == "cpu":
        return ComputeDevice(
            kind="cpu",
            torch_device="cpu",
            onnx_providers=("CPUExecutionProvider",),
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="CPU",
            requested=target,
        )

    if target == "cuda":
        if cuda_ok and not is_rocm:
            return ComputeDevice(
                kind="cuda",
                torch_device="cuda",
                onnx_providers=onnx_eps,
                mlx_available=mlx_ok,
                is_rocm=False,
                accelerator_name=cuda_name,
                requested=target,
            )
        if "CUDAExecutionProvider" in onnx_eps:
            return ComputeDevice(
                kind="cuda",
                torch_device="cuda" if cuda_ok else "cpu",
                onnx_providers=onnx_eps,
                mlx_available=mlx_ok,
                is_rocm=False,
                accelerator_name=cuda_name if cuda_ok else "CUDA (ONNX Runtime)",
                requested=target,
            )
        if strict:
            raise RuntimeError("Requested device 'cuda' is not available on this host.")
        return ComputeDevice(
            kind="cpu",
            torch_device="cpu",
            onnx_providers=("CPUExecutionProvider",),
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="CPU (fallback from cuda)",
            requested=target,
        )

    if target == "rocm":
        if cuda_ok and is_rocm:
            return ComputeDevice(
                kind="rocm",
                torch_device="cuda",  # PyTorch addresses ROCm via the 'cuda' device string
                onnx_providers=onnx_eps,
                mlx_available=mlx_ok,
                is_rocm=True,
                accelerator_name=cuda_name,
                requested=target,
            )
        if "ROCMExecutionProvider" in onnx_eps:
            return ComputeDevice(
                kind="rocm",
                torch_device="cuda" if (cuda_ok and is_rocm) else "cpu",
                onnx_providers=onnx_eps,
                mlx_available=mlx_ok,
                is_rocm=True,
                accelerator_name=cuda_name if cuda_ok else "AMD ROCm (ONNX Runtime)",
                requested=target,
            )
        if strict:
            raise RuntimeError("Requested device 'rocm' is not available on this host.")
        return ComputeDevice(
            kind="cpu",
            torch_device="cpu",
            onnx_providers=("CPUExecutionProvider",),
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="CPU (fallback from rocm)",
            requested=target,
        )

    if target in ("mps", "coreml"):
        if mps_ok or "CoreMLExecutionProvider" in onnx_eps:
            return ComputeDevice(
                kind="mps",
                torch_device="mps" if mps_ok else "cpu",
                onnx_providers=onnx_eps,
                mlx_available=mlx_ok,
                is_rocm=False,
                accelerator_name="Apple Silicon (MPS/CoreML)",
                requested=target,
            )
        if strict:
            raise RuntimeError(f"Requested device '{target}' is not available on this host.")
        return ComputeDevice(
            kind="cpu",
            torch_device="cpu",
            onnx_providers=("CPUExecutionProvider",),
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name=f"CPU (fallback from {target})",
            requested=target,
        )

    if target == "dml":
        if "DmlExecutionProvider" in onnx_eps:
            return ComputeDevice(
                kind="dml",
                torch_device="cpu",
                onnx_providers=onnx_eps,
                mlx_available=mlx_ok,
                is_rocm=False,
                accelerator_name="DirectML (ONNX Runtime)",
                requested=target,
            )
        if strict:
            raise RuntimeError("Requested device 'dml' is not available on this host.")
        return ComputeDevice(
            kind="cpu",
            torch_device="cpu",
            onnx_providers=("CPUExecutionProvider",),
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="CPU (fallback from dml)",
            requested=target,
        )

    # target == "auto"
    if cuda_ok:
        return ComputeDevice(
            kind="rocm" if is_rocm else "cuda",
            torch_device="cuda",
            onnx_providers=onnx_eps,
            mlx_available=mlx_ok,
            is_rocm=is_rocm,
            accelerator_name=cuda_name,
            requested=target,
        )
    if mps_ok:
        return ComputeDevice(
            kind="mps",
            torch_device="mps",
            onnx_providers=onnx_eps,
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="Apple Silicon (MPS)",
            requested=target,
        )
    if "CUDAExecutionProvider" in onnx_eps:
        return ComputeDevice(
            kind="cuda",
            torch_device="cpu",
            onnx_providers=onnx_eps,
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="CUDA (ONNX Runtime)",
            requested=target,
        )
    if "ROCMExecutionProvider" in onnx_eps:
        return ComputeDevice(
            kind="rocm",
            torch_device="cpu",
            onnx_providers=onnx_eps,
            mlx_available=mlx_ok,
            is_rocm=True,
            accelerator_name="AMD ROCm (ONNX Runtime)",
            requested=target,
        )
    if "CoreMLExecutionProvider" in onnx_eps:
        return ComputeDevice(
            kind="mps",
            torch_device="cpu",
            onnx_providers=onnx_eps,
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="Apple Silicon (CoreML ONNX)",
            requested=target,
        )
    if "DmlExecutionProvider" in onnx_eps:
        return ComputeDevice(
            kind="dml",
            torch_device="cpu",
            onnx_providers=onnx_eps,
            mlx_available=mlx_ok,
            is_rocm=False,
            accelerator_name="DirectML (ONNX Runtime)",
            requested=target,
        )
    return ComputeDevice(
        kind="cpu",
        torch_device="cpu",
        onnx_providers=onnx_eps,
        mlx_available=mlx_ok,
        is_rocm=False,
        accelerator_name="CPU",
        requested=target,
    )


def _is_dynamic_int8_onnx(model_path: str | Path) -> bool:
    """Detect CPU-targeted dynamic int8 quantized ONNX graphs (e.g. DynamicQuantizeLinear)."""
    try:
        raw = Path(model_path).read_bytes()
    except OSError:
        return False
    return b"DynamicQuantizeLinear" in raw or b"MatMulInteger" in raw


def create_onnx_session(
    model_path: str | Path,
    *,
    device: str = "auto",
    intra_op_threads: int = 2,
) -> Any:
    """Create an ONNX Runtime InferenceSession using the hardware-agnostic EP cascade.

    Falls back gracefully to ``CPUExecutionProvider`` if a quantized model operator
    cannot be placed on an accelerator EP, and avoids CoreML graph-partitioning
    regressions on CPU-targeted dynamic-int8 ONNX graphs when ``device='auto'``.
    """
    import onnxruntime as ort  # type: ignore[import-not-found]

    providers = detect_onnx_providers(device)
    if (
        device.strip().lower() == "auto"
        and "CoreMLExecutionProvider" in providers
        and _is_dynamic_int8_onnx(model_path)
    ):
        providers = [p for p in providers if p != "CoreMLExecutionProvider"]
        if "CPUExecutionProvider" not in providers:
            providers.append("CPUExecutionProvider")
    options = ort.SessionOptions()
    if intra_op_threads > 0:
        options.intra_op_num_threads = int(intra_op_threads)
    try:
        return ort.InferenceSession(str(model_path), options, providers=providers)
    except Exception:
        if providers != ["CPUExecutionProvider"]:
            return ort.InferenceSession(
                str(model_path), options, providers=["CPUExecutionProvider"]
            )
        raise


# ---------------------------------------------------------------------------
# Soul Tree schema fingerprint & portable model artifact manifest
# ---------------------------------------------------------------------------


def compute_tree_hash(tree: SoulTreeView) -> str:
    """Compute a deterministic SHA-256 fingerprint of a Soul Tree structure."""
    payload = {
        "name": tree.name,
        "version": tree.version,
        "roots": list(tree.roots),
        "nodes": [
            {
                "id": n.id,
                "name": n.name,
                "category": n.category,
                "parent": n.parent,
                "path": list(n.path),
            }
            for n in sorted(tree.nodes, key=lambda item: item.id)
        ],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class ModelArtifactManifest:
    """Portable metadata manifest for locally trained or exported Atma classifiers."""

    backend_type: str
    model_id: str
    tree_hash: str
    hardware_target: str
    calibration_params: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now_iso)
    tree_name: str = ""
    tree_id: str = ""
    tree_version: str = ""
    tree_content_hash: str = ""
    node_ids: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    schema_version: int = 1

    def matches_tree(
        self,
        tree: SoulTreeView,
        *,
        tree_id: str | None = None,
        tree_version: str | None = None,
        tree_content_hash: str | None = None,
    ) -> bool:
        """Return True when the manifest matches the target Soul Tree structure and version identity."""
        if self.tree_hash != compute_tree_hash(tree):
            return False
        if self.tree_id and tree_id and self.tree_id != tree_id:
            return False
        if self.tree_version and tree_version and self.tree_version != tree_version:
            return False
        if self.tree_content_hash and tree_content_hash and self.tree_content_hash != tree_content_hash:
            return False
        return True

    def validate_for_tree(
        self,
        tree: SoulTreeView,
        *,
        tree_id: str | None = None,
        tree_version: str | None = None,
        tree_content_hash: str | None = None,
    ) -> None:
        """Raise ``ValueError`` when this artifact does not match the target Soul Tree release."""
        if self.tree_id and tree_id and self.tree_id != tree_id:
            raise ValueError(
                f"Odin artifact {self.model_id!r} targets tree_id {self.tree_id!r}, not {tree_id!r}."
            )
        if self.tree_version and tree_version and self.tree_version != tree_version:
            raise ValueError(
                f"Odin artifact {self.model_id!r} targets tree_version {self.tree_version!r}, not {tree_version!r}."
            )
        if self.tree_content_hash and tree_content_hash and self.tree_content_hash != tree_content_hash:
            raise ValueError(
                f"Odin artifact {self.model_id!r} content hash {self.tree_content_hash!r} "
                f"does not match {tree_content_hash!r}."
            )
        actual_hash = compute_tree_hash(tree)
        if self.tree_hash != actual_hash:
            raise ValueError(
                f"Odin artifact {self.model_id!r} tree_hash {self.tree_hash!r} does not match {actual_hash!r}."
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "backend_type": self.backend_type,
            "model_id": self.model_id,
            "tree_hash": self.tree_hash,
            "tree_name": self.tree_name,
            "hardware_target": self.hardware_target,
            "calibration_params": dict(self.calibration_params),
            "created_at": self.created_at,
            "node_ids": list(self.node_ids),
            "metrics": dict(self.metrics),
            "extra": dict(self.extra),
        }
        if self.tree_id:
            payload["tree_id"] = self.tree_id
        if self.tree_version:
            payload["tree_version"] = self.tree_version
        if self.tree_content_hash:
            payload["tree_content_hash"] = self.tree_content_hash
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ModelArtifactManifest":
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            backend_type=str(data["backend_type"]),
            model_id=str(data["model_id"]),
            tree_hash=str(data["tree_hash"]),
            hardware_target=str(data["hardware_target"]),
            calibration_params=dict(data.get("calibration_params") or {}),
            created_at=str(data.get("created_at") or _utc_now_iso()),
            tree_name=str(data.get("tree_name") or ""),
            tree_id=str(data.get("tree_id") or ""),
            tree_version=str(data.get("tree_version") or ""),
            tree_content_hash=str(data.get("tree_content_hash") or ""),
            node_ids=[str(nid) for nid in (data.get("node_ids") or [])],
            metrics=dict(data.get("metrics") or {}),
            extra=dict(data.get("extra") or {}),
        )

    def save(self, path: str | Path) -> Path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return dest

    @classmethod
    def load(cls, path: str | Path) -> "ModelArtifactManifest":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Artifact manifest must be a JSON object: {path}")
        return cls.from_dict(raw)


# ---------------------------------------------------------------------------
# Hosted Classifier HTTP Client (future centralized Atma classifier service)
# ---------------------------------------------------------------------------

HttpTransport = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


def _default_http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    from omnikit.providers import NoRedirect

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers=headers, method="POST")
    # No redirects: urllib would carry the Authorization header to the new host.
    with build_opener(NoRedirect).open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Hosted classifier response must be a JSON object.")
    return parsed


def _parse_single_result(
    data: Mapping[str, Any],
    tree: SoulTreeView,
    *,
    default_method: str,
) -> ClassificationResult:
    category = str(data.get("category") or "unclassified").strip().lower()
    raw_path = data.get("path") or []
    path = [str(seg) for seg in raw_path if str(seg).strip()]
    node_id = data.get("node_id")
    if node_id is not None:
        node_id = str(node_id).strip() or None

    # Validate returned node_id / path against the local Soul Tree so stale hosted trees
    # never inject invalid tags.
    resolved: TreeNode | None = None
    if node_id:
        resolved = tree.get_node(node_id)
    if resolved is None and path and category in tree.roots:
        resolved = tree.find_by_path(category, path)

    if resolved is not None:
        category = resolved.category
        path = list(resolved.path)
        node_id = resolved.id
    elif path:
        # Unrecognized path on current tree -> safe abstain
        return ClassificationResult(
            category="unclassified",
            path=[],
            node_id=None,
            confidence=0.0,
            method="needs_context",
            abstain_reason="hosted_unknown_node",
            tree_name=tree.name,
        )

    confidence = max(0.0, min(1.0, float(data.get("confidence") or 0.0)))
    method = str(data.get("method") or (default_method if path else "needs_context"))
    abstain_reason = data.get("abstain_reason")
    if not path and not abstain_reason:
        abstain_reason = "hosted_abstain"

    raw_secondary = data.get("secondary") or []
    secondary: list[ClassificationResult] = []
    for item in raw_secondary:
        if isinstance(item, Mapping):
            sec = _parse_single_result(item, tree, default_method=default_method)
            if sec.path and sec.node_id != node_id:
                secondary.append(sec)

    trace_steps: list[DrillStep] = []
    for step in data.get("trace") or []:
        if isinstance(step, Mapping):
            trace_steps.append(
                DrillStep(
                    level=int(step.get("level", 0)),
                    scope=str(step.get("scope", "hosted")),
                    candidates_count=int(step.get("candidates_count", 0)),
                    chosen=step.get("chosen"),
                    score=float(step.get("score", 0.0)),
                    scores={str(k): float(v) for k, v in (step.get("scores") or {}).items()},
                    reason=str(step.get("reason", "")),
                )
            )

    return ClassificationResult(
        category=category if path else "unclassified",
        path=path,
        node_id=node_id if path else None,
        confidence=confidence,
        method=method if path else "needs_context",
        trace=trace_steps,
        abstain_reason=str(abstain_reason) if abstain_reason else None,
        candidates_evaluated=int(data.get("candidates_evaluated", 0)),
        tree_name=tree.name,
        secondary=tuple(secondary),
    )


class HostedClassifierClient:
    """HTTP JSON client implementing ``SoulTreeClassifier`` for a centralized Atma service.

    Reads ``ATMA_HOSTED_CLASSIFIER_URL`` and optional ``ATMA_HOSTED_CLASSIFIER_TOKEN`` from
    the environment when not passed explicitly. Contains zero hardcoded URLs or credentials.
    """

    name = "hosted"

    def __init__(
        self,
        base_url: str | None = None,
        *,
        token: str | None = None,
        timeout: float = 10.0,
        endpoint_path: str = "/v1/classify",
        score_endpoint_path: str = "/v1/score",
        extra_headers: Mapping[str, str] | None = None,
        fail_open: bool = True,
        transport: HttpTransport | None = None,
        name: str | None = None,
    ) -> None:
        resolved_url = (
            base_url
            if base_url is not None
            else os.environ.get("ATMA_HOSTED_CLASSIFIER_URL", "")
        ).strip()
        self.base_url = resolved_url.rstrip("/")
        resolved_token = (
            token
            if token is not None
            else os.environ.get("ATMA_HOSTED_CLASSIFIER_TOKEN", "")
        ).strip()
        self._token = resolved_token
        self.timeout = float(timeout)
        self.endpoint_path = endpoint_path if endpoint_path.startswith("/") else f"/{endpoint_path}"
        self.score_endpoint_path = (
            score_endpoint_path if score_endpoint_path.startswith("/") else f"/{score_endpoint_path}"
        )
        self.extra_headers = dict(extra_headers or {})
        self.fail_open = bool(fail_open)
        self._transport = transport or _default_http_post_json
        if name:
            self.name = name

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        headers.update(self.extra_headers)
        return headers

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        tree = tree or SoulTreeView.load_default()
        if not self.configured:
            if not self.fail_open:
                raise RuntimeError(
                    "HostedClassifierClient is not configured. Set ATMA_HOSTED_CLASSIFIER_URL."
                )
            return ClassificationResult(
                category="unclassified",
                path=[],
                node_id=None,
                confidence=0.0,
                method="needs_context",
                abstain_reason="hosted_unconfigured",
                tree_name=tree.name,
            )

        payload: dict[str, Any] = {
            "title": str(title),
            "description": str(description or ""),
            "hint": hint,
            "tree_name": tree.name,
            "tree_hash": compute_tree_hash(tree),
        }
        url = f"{self.base_url}{self.endpoint_path}"
        try:
            response = self._transport(url, payload, self._build_headers(), self.timeout)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            if not self.fail_open:
                raise
            return ClassificationResult(
                category="unclassified",
                path=[],
                node_id=None,
                confidence=0.0,
                method="needs_context",
                abstain_reason=f"hosted_error:{type(exc).__name__}",
                tree_name=tree.name,
            )

        return _parse_single_result(response, tree, default_method="hosted")

    def score_candidates(
        self,
        title: str,
        description: str = "",
        *,
        candidates: Sequence[TreeNode],
        examples: Sequence[dict[str, Any]] = (),
        tree: SoulTreeView | None = None,
    ) -> dict[str, float] | None:
        """Score a bounded shortlist of candidate Soul Tree nodes (System-2 tie-breaker API)."""
        if not self.configured or not candidates:
            return None
        tree = tree or SoulTreeView.load_default()
        payload = {
            "title": str(title),
            "description": str(description or ""),
            "tree_name": tree.name,
            "tree_hash": compute_tree_hash(tree),
            "candidates": [
                {
                    "id": node.id,
                    "name": node.name,
                    "category": node.category,
                    "path": list(node.path),
                    "description": node.description,
                    "outcome": node.outcome,
                    "includes": list(getattr(node, "includes", ()) or ()),
                    "excludes": list(getattr(node, "excludes", ()) or ()),
                    "examples": list(node.examples[:3]),
                }
                for node in candidates
            ],
            "nearest_examples": list(examples),
        }
        url = f"{self.base_url}{self.score_endpoint_path}"
        try:
            response = self._transport(url, payload, self._build_headers(), self.timeout)
        except Exception:
            if not self.fail_open:
                raise
            return None

        raw_scores = response.get("scores")
        if not isinstance(raw_scores, Mapping):
            return None
        allowed = {n.id for n in candidates} | {"abstain"}
        parsed: dict[str, float] = {}
        for k, v in raw_scores.items():
            if k in allowed:
                try:
                    parsed[str(k)] = max(0.0, min(1.0, float(v)))
                except (TypeError, ValueError):
                    continue
        return parsed or None


register_classifier(
    "hosted",
    lambda **kw: HostedClassifierClient(**kw),
    description="HTTP JSON client for a centralized hosted Atma classifier service.",
)

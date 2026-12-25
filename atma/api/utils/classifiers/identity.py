"""Stable identities for the Soul Tree and the classifier artifact behind a route.

Classification snapshots need to answer one question later: "was this decision produced by the
tree and model that are active now?"  The tree structure hash alone is not enough because rubric
edits can change routing without changing the hierarchy, and the model needs its own identity.

Everything here is read-only and bounded.  Model files can be large, so the model hash uses the
portable manifest and file metadata rather than reading every ONNX byte.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .base import SoulTreeView
from .runtime import compute_tree_hash


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def compute_content_hash(tree: SoulTreeView) -> str:
    """Hash the parts of a tree that can change routing without changing its shape."""
    payload = {
        "name": tree.name,
        "version": tree.version,
        "roots": list(tree.roots),
        "nodes": [
            {
                "id": node.id,
                "name": node.name,
                "category": node.category,
                "parent": node.parent,
                "path": list(node.path),
                "description": node.description,
                "outcome": node.outcome,
                "examples": list(node.examples),
                "includes": list(node.includes),
                "excludes": list(node.excludes),
                **({"also_in": list(node.also_in)} if node.also_in else {}),
            }
            for node in sorted(tree.nodes, key=lambda item: item.id)
        ],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _manifest_path(nlp_dir: str | Path | None) -> Path | None:
    if not nlp_dir:
        return None
    path = Path(nlp_dir).expanduser() / "manifest.json"
    return path if path.is_file() else None


def _file_identity(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {"name": path.name, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


# Raise when a routing rule changes the answer for tasks already stored, so the daily pass routes them again.
ROUTING_RULES = 2


def model_identity() -> dict[str, Any]:
    """A stable, non-secret identity for the active local classifier artifact."""
    from utils import router

    backend = router._backend()
    nlp_dir = router.nlp_dir()
    manifest = _manifest_path(nlp_dir)
    model_id = os.environ.get("OMNI_AI_MODEL", "").strip() or backend
    manifest_hash = ""
    manifest_data: dict[str, Any] = {}
    if manifest is not None:
        raw = manifest.read_bytes()
        manifest_hash = hashlib.sha256(raw).hexdigest()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                manifest_data = parsed
                model_id = str(parsed.get("model_id") or model_id)
        except (ValueError, TypeError):
            manifest_data = {}

    files: list[dict[str, Any]] = []
    if nlp_dir:
        for name in ("encoder.onnx", "verifier.onnx", "tokenizer.json", "calibration.json"):
            path = Path(nlp_dir).expanduser() / name
            if path.is_file():
                files.append(_file_identity(path))

    payload = {
        "backend": backend,
        "model_id": model_id,
        "manifest_hash": manifest_hash,
        "manifest_backend": str(manifest_data.get("backend_type") or ""),
        "manifest_tree_hash": str(manifest_data.get("tree_hash") or ""),
        "files": files,
    }
    decider = os.environ.get("ATMA_DECIDER_MODEL", "").strip()
    if backend == router.DEFAULT_BACKEND and decider and os.environ.get("ATMA_DECIDER_URL", "").strip():
        payload["decider"] = decider  # another model settling close calls can route tasks differently
    if backend == router.DEFAULT_BACKEND:
        payload["rules"] = ROUTING_RULES
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "model_id": model_id,
        "model_hash": hashlib.sha256(raw).hexdigest(),
        "backend": backend,
    }


def classification_fingerprint(tree: SoulTreeView | None = None) -> dict[str, Any]:
    """The tree and model identity to record on a classification snapshot."""
    tree = tree or SoulTreeView.load_default()
    return {
        "tree_hash": compute_tree_hash(tree),
        "tree_content_hash": compute_content_hash(tree),
        **model_identity(),
        "classified_at": _now(),
    }

#!/usr/bin/env python3
"""Publish and retrieve trained Odin artifacts.

A snapshot is never marked trained when its artifact exists only on the
originating machine (worktree git dir, gardener-candidates, absolute local
path). After merge, verify the candidate is retrievable from the configured
store by content hash.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any, Mapping
from urllib.parse import urlparse

STORE_ENV = "ATMA_ODIN_ARTIFACT_STORE"
LOCATOR_PREFIX = "odin-artifact:"
LOCAL_MARKERS = ("gardener-candidates", "/.git/", "\\.git\\")


def default_store() -> Path:
    configured = (os.environ.get(STORE_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".cache" / "omni" / "odin-artifacts"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_hashes(directory: Path) -> dict[str, str]:
    hashes = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            hashes[path.relative_to(directory).as_posix()] = _sha256_file(path)
    if not hashes:
        raise ValueError(f"No artifact files in {directory}")
    return hashes


def bundle_hash(hashes: Mapping[str, str]) -> str:
    payload = json.dumps(dict(hashes), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def is_machine_local(locator: str | None) -> bool:
    raw = (locator or "").strip()
    if not raw:
        return True
    if raw.startswith(LOCATOR_PREFIX) and len(raw) > len(LOCATOR_PREFIX):
        return False
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        return False
    if parsed.scheme in {"file", ""}:
        path = parsed.path or raw
        if path.startswith("/") or (len(path) > 1 and path[1] == ":"):
            return True
    lowered = raw.replace("\\", "/").lower()
    return any(marker.replace("\\", "/") in lowered for marker in LOCAL_MARKERS) or raw.startswith(".")


def publish(directory: str | Path, store: str | Path | None = None) -> dict[str, Any]:
    source = Path(directory)
    if not source.is_dir():
        raise FileNotFoundError(f"Candidate artifact directory missing: {source}")
    hashes = file_hashes(source)
    digest = bundle_hash(hashes)
    root = Path(store) if store is not None else default_store()
    dest = root / digest
    dest.mkdir(parents=True, exist_ok=True)
    for rel in hashes:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, target)
    locator = f"{LOCATOR_PREFIX}{digest}"
    receipt = {
        "artifact_locator": locator,
        "artifact_hashes": hashes,
        "bundle_hash": digest,
        "retrievable": True,
    }
    (dest / "RETRIEVAL.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def retrieve(locator: str, store: str | Path | None = None) -> Path:
    if is_machine_local(locator):
        raise ValueError(f"Artifact locator is machine-local and not retrievable: {locator}")
    if not locator.startswith(LOCATOR_PREFIX):
        raise ValueError(f"Unsupported artifact locator: {locator}")
    digest = locator[len(LOCATOR_PREFIX):]
    root = Path(store) if store is not None else default_store()
    dest = root / digest
    if not dest.is_dir():
        raise FileNotFoundError(f"Candidate artifact is not retrievable: {locator}")
    receipt_path = dest / "RETRIEVAL.json"
    expected = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
    hashes = file_hashes(dest)
    hashes.pop("RETRIEVAL.json", None)
    if expected.get("artifact_hashes") and expected["artifact_hashes"] != hashes:
        raise ValueError(f"Retrieved artifact hashes do not match {locator}")
    if bundle_hash(hashes) != digest:
        raise ValueError(f"Retrieved artifact bundle hash mismatch for {locator}")
    return dest


def assert_retrievable(manifest: Mapping[str, Any], store: str | Path | None = None) -> dict[str, Any]:
    extra = manifest.get("extra") if isinstance(manifest.get("extra"), Mapping) else {}
    locator = manifest.get("artifact_locator") or extra.get("artifact_locator")
    if is_machine_local(str(locator) if locator else None):
        raise ValueError("snapshot cannot be marked trained: artifact exists only on the originating machine")
    path = retrieve(str(locator), store=store)
    hashes = manifest.get("artifact_hashes") or extra.get("artifact_hashes") or {}
    if hashes:
        actual = file_hashes(path)
        actual.pop("RETRIEVAL.json", None)
        if dict(hashes) != actual:
            raise ValueError("retrievable artifact hashes do not match the trained manifest")
    return {"locator": locator, "path": str(path), "retrievable": True}


def stamp_manifest(manifest_path: str | Path, receipt: Mapping[str, Any]) -> dict[str, Any]:
    path = Path(manifest_path)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data["artifact_locator"] = receipt["artifact_locator"]
    data["artifact_hashes"] = dict(receipt["artifact_hashes"])
    extra = dict(data.get("extra") or {})
    extra["artifact_locator"] = receipt["artifact_locator"]
    extra["artifact_hashes"] = dict(receipt["artifact_hashes"])
    data["extra"] = extra
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def verify_snapshot(snapshot_path: str | Path, store: str | Path | None = None) -> dict[str, Any]:
    snap = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    manifest = snap.get("trained_manifest") or {}
    if not manifest.get("marked_trained"):
        return {"trained": False, "retrievable": None, "reason": "snapshot is not marked trained"}
    return {"trained": True, **assert_retrievable(manifest, store=store)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("directory")
    pub.add_argument("--store", default=None)
    ver = sub.add_parser("verify")
    ver.add_argument("--snapshot", required=True)
    ver.add_argument("--store", default=None)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "publish":
            print(json.dumps(publish(args.directory, store=args.store), indent=2))
        else:
            print(json.dumps(verify_snapshot(args.snapshot, store=args.store), indent=2))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

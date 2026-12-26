"""Install pinned, checksum-verified local ONNX NLP models. Inference only reads local files."""
import hashlib
import json
import os
import platform
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

ENCODER = "sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
VERIFIER = "cross-encoder/nli-deberta-v3-xsmall/resolve/a150876415327c80daeff35ca6f68f5ed8cf5c24"

# Tokenizers are architecture-independent. Encoder/verifier ONNX builds are architecture-specific:
# Apple silicon and other arm64 hosts use the qint8 arm64 export; Intel Macs, Linux x86_64 and
# Windows x86_64 use the quint8 AVX2 export. Both stay pinned to the same Hugging Face revisions.
TOKENIZER_ASSETS = {
    "tokenizer.json": (ENCODER, "tokenizer.json", "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"),
    "verifier.json": (VERIFIER, "tokenizer.json", "5124ef2ead1a10a717703bc436de7f353da76d6340e4587719b42b1693707964"),
}
ONNX_BUILDS = {
    "arm64": {
        "encoder.onnx": (ENCODER, "onnx/model_qint8_arm64.onnx", "4278337fd0ff3c68bfb6291042cad8ab363e1d9fbc43dcb499fe91c871902474"),
        "verifier.onnx": (VERIFIER, "onnx/model_qint8_arm64.onnx", "ef41fe8474f6070373f97fbe8362461d55108f387723280fcdb64f8015133db2"),
    },
    "x86_64": {
        "encoder.onnx": (ENCODER, "onnx/model_quint8_avx2.onnx", "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21"),
        "verifier.onnx": (VERIFIER, "onnx/model_quint8_avx2.onnx", "21b14751a95520953bfcc607ceeb617de7cbeaeb6d60f4c8966716c743985337"),
    },
}


def onnx_arch(machine=None):
    """Return 'arm64' or 'x86_64' for a CPU machine name, or raise on an unsupported arch."""
    name = (machine if machine is not None else platform.machine()).strip().lower()
    if name in {"arm64", "aarch64"}:
        return "arm64"
    if name in {"x86_64", "amd64", "x64"}:
        return "x86_64"
    raise ValueError(
        f"No pinned ONNX NLP build for architecture {name!r}. "
        "Supported: arm64/aarch64 and x86_64/amd64. Use --static-only on other hosts."
    )


def standard_assets(machine=None):
    """Pinned standard-profile files for this CPU, including architecture-specific ONNX models."""
    assets = dict(TOKENIZER_ASSETS)
    assets.update(ONNX_BUILDS[onnx_arch(machine)])
    return assets


ASSETS = standard_assets()

# Named local ONNX model profiles. Downloads are ALWAYS explicit and SHA-256 checksum-verified.
# 'standard' is the default lightweight (~110MB int8) offline profile.
# 'enhanced' defines opt-in stronger entity/world-knowledge ONNX backbones (e.g. GTE-ModernBERT,
# BGE-M3, Qwen3-Embedding-0.6B + BGE-Reranker-v2-M3); installing an enhanced profile requires an
# explicit pinned checksum manifest so supply-chain verification is never bypassed.
MODEL_PROFILES = {
    "standard": {
        "name": "standard",
        "description": "Default lightweight int8 ONNX profile (~110MB): all-MiniLM-L6-v2 + nli-deberta-v3-xsmall.",
        "encoder_model": "sentence-transformers/all-MiniLM-L6-v2",
        "verifier_model": "cross-encoder/nli-deberta-v3-xsmall",
        "approx_size_mb": 110,
        "assets": ASSETS,
    },
    "enhanced-modernbert": {
        "name": "enhanced-modernbert",
        "description": "Opt-in enhanced local ONNX profile (149M 8K-context encoder + stronger reranker) for richer entity/literary world knowledge.",
        "encoder_model": "Alibaba-NLP/gte-modernbert-base",
        "verifier_model": "BAAI/bge-reranker-v2-m3",
        "approx_size_mb": 650,
        "assets": None,  # Requires explicit pinned SHA-256 manifest at install time
    },
    "enhanced-qwen3": {
        "name": "enhanced-qwen3",
        "description": "Opt-in multilingual high-recall local ONNX profile (Qwen3-Embedding-0.6B + BGE-Reranker-v2-M3).",
        "encoder_model": "onnx-community/Qwen3-Embedding-0.6B-ONNX",
        "verifier_model": "BAAI/bge-reranker-v2-m3",
        "approx_size_mb": 1100,
        "assets": None,  # Requires explicit pinned SHA-256 manifest at install time
    },
}

PROFILE_MARKER = "profile.json"


def list_profiles():
    """Return metadata summaries for all known local ONNX NLP model profiles."""
    return [
        {
            "name": spec["name"],
            "description": spec["description"],
            "encoder_model": spec["encoder_model"],
            "verifier_model": spec["verifier_model"],
            "approx_size_mb": spec["approx_size_mb"],
            "builtin_checksums": spec["assets"] is not None,
        }
        for spec in MODEL_PROFILES.values()
    ]


def active_profile(directory):
    """Identify the installed ONNX model profile in ``directory`` (or None if not installed)."""
    target = Path(directory)
    marker = target / PROFILE_MARKER
    if marker.is_file():
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("name"):
                return str(data["name"])
        except (OSError, ValueError):
            pass
    if all((target / name).is_file() for name in ASSETS):
        return "standard"
    return None


def digest(path):
    with path.open("rb") as stream:
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            checksum.update(block)
        return checksum.hexdigest()


def _resolve_assets(profile, manifest=None, machine=None):
    key = (profile or "standard").strip().lower()
    if key not in MODEL_PROFILES:
        raise ValueError(f"Unknown NLP model profile {profile!r}. Choose from: {sorted(MODEL_PROFILES)}")
    spec = MODEL_PROFILES[key]
    if manifest is not None:
        resolved = {}
        for name in ("encoder.onnx", "tokenizer.json", "verifier.onnx", "verifier.json"):
            if name not in manifest:
                raise ValueError(f"Pinned checksum manifest missing required asset {name!r}.")
            entry = manifest[name]
            if not (isinstance(entry, (list, tuple)) and len(entry) == 3 and all(isinstance(x, str) and x.strip() for x in entry)):
                raise ValueError(f"Invalid manifest entry for {name!r}: expected (repo_rev, remote_path, sha256).")
            resolved[name] = tuple(entry)
        return key, spec, resolved
    if spec["assets"] is None:
        raise ValueError(
            f"Profile {key!r} is opt-in and requires a pinned SHA-256 asset manifest "
            "to guarantee checksum-verified downloads."
        )
    assets = standard_assets(machine) if key == "standard" else spec["assets"]
    return key, spec, assets


def install(directory, *, profile="standard", manifest=None, machine=None):
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    key, spec, asset_map = _resolve_assets(profile, manifest=manifest, machine=machine)
    for name, (repo, remote, expected) in asset_map.items():
        dest = target / name
        if dest.is_file() and digest(dest) == expected:
            continue
        fd, temp = tempfile.mkstemp(dir=target)
        try:
            with os.fdopen(fd, "wb") as out, urlopen(f"https://huggingface.co/{repo}/{remote}", timeout=90) as data:
                shutil.copyfileobj(data, out)
            if digest(Path(temp)) != expected:
                raise ValueError(f"Checksum mismatch for {name}")
            os.replace(temp, dest)
        finally:
            Path(temp).unlink(missing_ok=True)
    marker_payload = {
        "name": key,
        "encoder_model": spec["encoder_model"],
        "verifier_model": spec["verifier_model"],
        "onnx_arch": onnx_arch(machine) if key == "standard" and manifest is None else None,
    }
    fd_m, tmp_m = tempfile.mkstemp(dir=target, suffix=".json")
    try:
        with os.fdopen(fd_m, "w", encoding="utf-8") as fh:
            json.dump(marker_payload, fh, indent=2)
        os.replace(tmp_m, target / PROFILE_MARKER)
    finally:
        Path(tmp_m).unlink(missing_ok=True)

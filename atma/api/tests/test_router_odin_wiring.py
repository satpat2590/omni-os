"""Tests for OMNI-57: live Odin wiring across router, governance, daily, desktop, local, classifier, and nlp_assets."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from utils import daily, governance, router
from utils.classifiers.flat_fusion import FlatFusionClassifier
from utils.classifiers.hierarchical import HierarchicalClassifier
from utils.classifiers.memory import DynamicKNNMemory, HashingTextEncoder
from utils.data import TaskCreate

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"


def _find_local_nlp_dir() -> Path | None:
    for cand in (
        Path(__file__).resolve().parents[3] / ".omni-local" / "nlp",
        Path.home() / "omni-main" / ".omni-local" / "nlp",
    ):
        if (cand / "encoder.onnx").is_file() and (cand / "verifier.onnx").is_file():
            return cand
    return None


@pytest.fixture
def clean_router_env(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "ATMA_CLASSIFIER",
        "ATMA_CLASSIFIER_BACKEND",
        "ATMA_CLASSIFIER_NLP_DIR",
        "ATMA_CLASSIFIER_INDEX_CACHE_DIR",
        "ATMA_CLASSIFIER_CALIBRATION",
        "ATMA_AUTOTAG_MIN_CONFIDENCE",
        "ATMA_SOUL_TREE_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    router.reset()
    yield
    router.reset()


# ---------------------------------------------------------------------------
# 1. Router automatic Odin backend selection, fallback, and explicit overrides
# ---------------------------------------------------------------------------


def test_router_defaults_to_flat_fusion_with_and_without_onnx(
    clean_router_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import utils.classifiers.flat_fusion as flat_mod

    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    plain, _ = router._load()
    assert router._backend() == "flat_fusion" and isinstance(plain, FlatFusionClassifier)
    assert isinstance(plain.encoder, HashingTextEncoder) and plain.policy is flat_mod.HASHING_POLICY
    assert isinstance(plain.memory, DynamicKNNMemory) and plain.decider is None

    fake_nlp = tmp_path / "nlp"
    fake_nlp.mkdir()
    for name in ("encoder.onnx", "tokenizer.json"):
        (fake_nlp / name).write_bytes(b"placeholder")
    loaded = []
    monkeypatch.setattr(flat_mod, "ONNXTextEncoder", lambda path: loaded.append(str(path)) or object())
    monkeypatch.setattr(router, "_load_feedback_memory", lambda encoder, tree: None)
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", str(fake_nlp))
    monkeypatch.setenv("ATMA_CLASSIFIER_INDEX_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("ATMA_DECIDER_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("ATMA_DECIDER_MODEL", "m")
    router.reset()
    neural, _ = router._load()
    assert loaded == [str(fake_nlp)] and neural.policy is flat_mod.DEFAULT_POLICY
    assert neural.cache_dir == str(tmp_path / "cache") and neural.decider.model == "m"

    # A remote decider address is refused and routing carries on without it.
    monkeypatch.setenv("ATMA_DECIDER_URL", "https://example.com/v1")
    router.reset()
    assert router._load()[0].decider is None

    # An explicit backend always wins.
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    monkeypatch.setenv("ATMA_CLASSIFIER_BACKEND", "local")
    router.reset()
    assert isinstance(router._load()[0], HierarchicalClassifier)


@pytest.mark.parametrize("name", ["dual-system", "coarse_to_fine", "Graph-Filter"])
def test_an_install_set_to_a_removed_backend_uses_the_default(clean_router_env, monkeypatch, capsys, name) -> None:
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    monkeypatch.setenv("ATMA_CLASSIFIER_BACKEND", name)
    assert router._backend() == router.DEFAULT_BACKEND
    assert isinstance(router._load()[0], FlatFusionClassifier)
    assert "was removed" in capsys.readouterr().out


def test_route_confident_is_false_for_needs_context_with_borderline_suggestions() -> None:
    r = router.Route(
        classifier="flat_fusion",
        method="needs_context",
        confidence=0.72,
        paths=[{"category": "mental", "path": ["Reading and Research"], "node_id": "mental/reading-and-research", "confidence": 0.72}],
        abstain_reason="low_confidence",
    )
    assert r.confident is False
    snap = r.snapshot()
    assert "suggestion" in snap and "paths" not in snap


# ---------------------------------------------------------------------------
# 2. DynamicKNNMemory wired to Postgres classification_feedback (live + reload)
# ---------------------------------------------------------------------------


def test_dynamic_knn_memory_adapts_immediately_on_owner_correction_and_across_restart(
    clean_db, clean_router_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_dir = tmp_path / "knn_cache"
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    monkeypatch.setenv("ATMA_CLASSIFIER_INDEX_CACHE_DIR", str(cache_dir))
    router.reset()

    # Capture an unusual personal idiom that System-1 alone cannot auto-tag
    idiom = "Run weekly Frobnitz Zorg calibration check"
    initial = governance.preview(idiom)
    assert initial["auto"] is False

    created = governance.create(TaskCreate(title=idiom), 1, 1)
    assert created["classification"]["method"] == "pending"

    # Owner tags it as Mental -> Computer Science -> Systems
    with clean_db.cursor() as cur:
        sys_tag = router.resolve_tree_tag(cur, "mental", ["Computer Science", "Systems"])
    governance.edit(created["id"], {"tag_id": sys_tag}, owner=1)

    # 1. Immediate in-process adaptation via _notify_memory_feedback (ZERO retrain, ZERO restart!)
    adapted = governance.preview(idiom)
    assert adapted["auto"] is True
    assert adapted["suggestions"][0]["label"] == "Mental → Computer Science → Systems"

    # 2. Simulate fresh process startup via router.reset() -> reloads from classification_feedback!
    router.reset()
    reloaded = governance.preview(idiom)
    assert reloaded["auto"] is True
    assert reloaded["suggestions"][0]["label"] == "Mental → Computer Science → Systems"


# ---------------------------------------------------------------------------
# 3. scripts/local.py:runtime_env() exports NLP dir & cache dir cleanly
# ---------------------------------------------------------------------------


def test_local_runtime_env_exports_nlp_and_cache_dirs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    import local as local_mod

    state = tmp_path / ".omni-local"
    monkeypatch.setattr(local_mod, "STATE", state)
    monkeypatch.setattr(local_mod, "SOCKET", state / "socket")

    # Without ONNX assets -> exports cache dir & TOKENIZERS_PARALLELISM, omits NLP dir
    env_no_nlp = local_mod.runtime_env()
    assert env_no_nlp["ATMA_CLASSIFIER_INDEX_CACHE_DIR"] == str(state / "classifier_cache")
    assert env_no_nlp["TOKENIZERS_PARALLELISM"] == "false"
    assert "ATMA_CLASSIFIER_NLP_DIR" not in env_no_nlp

    # With encoder.onnx present -> exports ATMA_CLASSIFIER_NLP_DIR automatically
    nlp = state / "nlp"
    nlp.mkdir(parents=True)
    (nlp / "encoder.onnx").write_bytes(b"stub")
    env_with_nlp = local_mod.runtime_env()
    assert env_with_nlp["ATMA_CLASSIFIER_NLP_DIR"] == str(nlp)


# ---------------------------------------------------------------------------
# 4. scripts/desktop.py warm preview Unix-socket daemon & fail-open
# ---------------------------------------------------------------------------


def test_desktop_warm_preview_daemon_serves_and_shuts_down(
    clean_db, clean_router_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    import desktop as desktop_mod

    # Keep AF_UNIX socket path under macOS's 104-byte limit.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="op_") as short_dir:
        sock_path = Path(short_dir) / "p.sock"
        monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
        monkeypatch.setattr(desktop_mod, "PREVIEW_SOCKET", sock_path)
        monkeypatch.setattr(desktop_mod, "runtime_env", lambda: {})

        # When daemon is not running, _query_preview_daemon returns None and preview fails open cleanly
        assert desktop_mod._query_preview_daemon({"title": "Call mom"}) is None
        direct = desktop_mod.preview({"title": "Call mom", "description": ""})
        assert direct["method"] == "catalog" and direct["auto"] is True

        # Start warm daemon in background thread and query via Unix socket
        t = threading.Thread(
            target=desktop_mod.serve_preview_daemon,
            kwargs={"socket_path": sock_path, "idle_seconds": 10.0},
            daemon=True,
        )
        t.start()
        try:
            # The socket opens once the tree is indexed, which takes several seconds on a busy CI runner.
            deadline = time.time() + 30.0
            while not sock_path.exists() and time.time() < deadline:
                time.sleep(0.02)
            assert sock_path.exists()

            via_daemon = desktop_mod.preview({"title": "Call mom", "description": ""})
            assert via_daemon["method"] == "catalog"
            assert via_daemon["auto"] is True
            assert via_daemon["suggestions"][0]["label"] == "Social → Family"

            desktop_mod._reset_preview_daemon(sock_path)
        finally:
            desktop_mod._stop_preview_daemon(sock_path)
            t.join(timeout=3.0)
        assert not sock_path.exists()


# ---------------------------------------------------------------------------
# 5. Daily unification onto Odin & scripts/classifier.py profile reporting
# ---------------------------------------------------------------------------


def test_daily_pass_uses_the_live_router(
    clean_db, clean_router_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    monkeypatch.setenv("ATMA_CLASSIFIER_INDEX_CACHE_DIR", str(tmp_path / "daily_cache"))
    router.reset()

    # Insert an unclassified task with no snapshot (legacy/pending task)
    row = clean_db.query(
        "INSERT INTO tasks(title, category) VALUES ('Practice Python pytest unit tests', 'unclassified') RETURNING id"
    )[0]
    # Seed owner feedback for a second task so daily pass resolves via DynamicKNNMemory too
    fb_task = governance.create(TaskCreate(title="Weekly Zorg server check"), 1, 1)
    with clean_db.cursor() as cur:
        sys_tag = router.resolve_tree_tag(cur, "mental", ["Computer Science", "Systems"])
    governance.edit(fb_task["id"], {"tag_id": sys_tag}, owner=1)

    pending2 = clean_db.query(
        "INSERT INTO tasks(title, category) VALUES ('Weekly Zorg server check', 'unclassified') RETURNING id"
    )[0]

    stats = daily.run(complete=None, mode="offline")
    assert stats["classified"] >= 1
    cls2 = clean_db.query("SELECT category, classification FROM tasks WHERE id=%s", (pending2["id"],))[0]
    assert cls2["category"] == "mental"
    assert cls2["classification"]["method"] == "flat_fusion:memory"
    assert cls2["classification"]["classifier"] == "flat_fusion"
    assert cls2["classification"]["path"] == ["Computer Science", "Systems"]
    assert row["id"] > 0


# ---------------------------------------------------------------------------
# 6. scripts/nlp_assets.py model profiles & strict checksum enforcement
# ---------------------------------------------------------------------------


def test_nlp_assets_profiles_and_checksum_enforcement(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    import nlp_assets

    profiles = {p["name"]: p for p in nlp_assets.list_profiles()}
    assert "standard" in profiles and profiles["standard"]["builtin_checksums"] is True
    assert "enhanced-modernbert" in profiles and profiles["enhanced-modernbert"]["builtin_checksums"] is False
    assert "enhanced-qwen3" in profiles

    # Empty dir -> active_profile is None
    assert nlp_assets.active_profile(tmp_path) is None

    # Standard assets present without marker -> detected as 'standard'
    for name in nlp_assets.ASSETS:
        (tmp_path / name).write_bytes(b"ok")
    assert nlp_assets.active_profile(tmp_path) == "standard"

    # Marker overrides cleanly
    (tmp_path / nlp_assets.PROFILE_MARKER).write_text(json.dumps({"name": "enhanced-modernbert"}), encoding="utf-8")
    assert nlp_assets.active_profile(tmp_path) == "enhanced-modernbert"

    # Enhanced profile without pinned SHA-256 manifest MUST fail cleanly
    with pytest.raises(ValueError, match="pinned SHA-256"):
        nlp_assets.install(tmp_path / "opt", profile="enhanced-modernbert")
    with pytest.raises(ValueError, match="Unknown NLP model profile"):
        nlp_assets.install(tmp_path / "opt", profile="nonexistent")


# ---------------------------------------------------------------------------
# 7. Real ONNX End-to-End Preview & Latency Check (runs when local assets exist)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(_find_local_nlp_dir() is None, reason="Local ONNX NLP assets not installed")
def test_real_onnx_live_preview_crime_and_punishment_algorithms_and_ood(
    clean_router_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    nlp_dir = _find_local_nlp_dir()
    assert nlp_dir is not None
    cache_dir = tmp_path / "live_cache"

    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", str(nlp_dir))
    monkeypatch.setenv("ATMA_CLASSIFIER_INDEX_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("ATMA_ONNX_PROVIDERS", "CPUExecutionProvider")
    router.reset()

    assert router._backend() == "flat_fusion"

    # First call builds & persists the index
    p_cp = governance.preview(
        "Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky",
        resolve_tags=False,
    )
    assert list(cache_dir.glob("flat-*.npy"))
    # Search alone reads "crime and punishment" as criminology, so it must stay a suggestion,
    # with the novel among the chips. The optional decider settles close calls like this one.
    assert p_cp["auto"] is False
    assert any(s["label"].startswith("Mental → Reading and Research → Literary Fiction") for s in p_cp["suggestions"])
    assert not any("Mathematics" in s["label"] for s in p_cp["suggestions"])

    # Warm preview latency & accuracy on Algorithms reading
    t0 = time.perf_counter()
    p_algo = governance.preview(
        "Read a chapter of Introduction to Algorithms on dynamic programming",
        resolve_tags=False,
    )
    algo_ms = (time.perf_counter() - t0) * 1000.0
    assert p_algo["auto"] is True
    assert p_algo["suggestions"][0]["label"].startswith("Mental → Computer Science → Algorithms")
    assert algo_ms < 200.0

    # OOD household chores stay pending with zero spurious suggestion chips
    for chore in ("Clean the kitchen and do laundry", "Renew passport before international trip"):
        p_ood = governance.preview(chore, resolve_tags=False)
        assert p_ood["auto"] is False
        assert p_ood["suggestions"] == []

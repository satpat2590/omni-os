"""Exercise the installed, pinned models through the daily classifier and a disposable database."""
import json
import os

import pytest

from utils.daily import run
from utils.data import TaskCreate
from utils.governance import create


@pytest.fixture(scope="module")
def local_nlp():
    directory = os.environ.get("ATMA_TEST_NLP_DIR")
    if not directory:
        pytest.skip("Local NLP assets are tested by ./install.sh test")
    from utils.semantic import SemanticClassifier
    return SemanticClassifier(directory)


def test_offline_paraphrases_and_uncertainty(clean_db, local_nlp, monkeypatch):
    # Exercise legacy SemanticClassifier through daily.run without capture-time hierarchical routing.
    monkeypatch.setenv("ATMA_CLASSIFIER", "catalog")
    cases = [
        ("Take a stroll around the block", None, ["Movement", "Walking"]),
        ("Send the landlord this month's payment", None, ["Bills and Obligations"]),
        ("Give my mother a ring", None, ["Family"]),
        ("Going to the gym", "I need to dispute a duplicate charge on my monthly bill.", ["Bills and Obligations"]),
        ("Don't practice Hiragana Alphabet", None, []),
        ("Watch my cousin lift weights", None, []),
        ("Go to the pool", "I promised to take photographs of my nephew's swimming lesson.", []),
        ("Get it over with", None, []),
    ]
    for title, description, _ in cases:
        create(TaskCreate(title=title, description=description), 1, 1)
    report = run(semantic=local_nlp, mode="offline")
    assert report["calls"] == report["errors"] == 0
    decisions = [r["classification"] for r in clean_db.query("SELECT classification FROM tasks ORDER BY id")]
    for decision, (_, _, path) in zip(decisions, cases, strict=True):
        assert decision["path"] == path
        assert decision["method"] == ("nlp" if path else "needs_context")
    assert run(semantic=local_nlp, mode="offline")["classified"] == 0


def test_hybrid_only_pays_for_uncertain_tasks(clean_db, local_nlp, monkeypatch):
    monkeypatch.setenv("ATMA_CLASSIFIER", "catalog")
    for title in ["Take a stroll around the block", "Follow up on yesterday", "Do it later"]:
        create(TaskCreate(title=title), 1, 1)
    profile = {"currentState":"Starting a new job", "idealState":"Reconnect with old friends"}
    def respond(messages):
        assert "growth_context" not in json.loads(messages[-1]["content"])
        return '{"target":null}'
    stats = run(respond, limit=1, semantic=local_nlp, mode="compatible", profile=profile)
    assert stats["calls"] == stats["classified"] == 1
    assert stats["errors"] == 0
    def shared(messages):
        assert json.loads(messages[-1]["content"])["growth_context"] == profile
        return '{"target":null}'
    stats = run(shared, limit=1, mode="api", profile=profile, share_context=True)
    assert stats["calls"] == 1 and stats["errors"] == 0
    assert clean_db.query("select count(*) as n from tasks where classification->>'method'='nlp'")[0]["n"] == 1


def test_goals_cannot_supply_missing_task_evidence(clean_db, local_nlp, monkeypatch):
    monkeypatch.setattr(local_nlp, "context", ["I spend all my time at my desk", "I want to master the piano"])
    create(TaskCreate(title="Do it later"), 1, 1)
    assert run(semantic=local_nlp, mode="offline")["pending"] == 1
    assert not clean_db.query("select tag_id from task_tags")


def test_onnx_provider_cascade_and_env_override(monkeypatch):
    from utils.semantic import resolve_onnx_providers

    monkeypatch.delenv("ATMA_ONNX_PROVIDERS", raising=False)
    assert resolve_onnx_providers(["CPUExecutionProvider", "CUDAExecutionProvider"]) == [
        "CUDAExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert resolve_onnx_providers(["CoreMLExecutionProvider", "CPUExecutionProvider"]) == [
        "CoreMLExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert resolve_onnx_providers(["DmlExecutionProvider", "ROCMExecutionProvider", "CPUExecutionProvider"]) == [
        "ROCMExecutionProvider",
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert resolve_onnx_providers(["CPUExecutionProvider"]) == ["CPUExecutionProvider"]

    # Explicit env override filters to available providers and falls back to CPU if none match.
    monkeypatch.setenv("ATMA_ONNX_PROVIDERS", "CPUExecutionProvider")
    assert resolve_onnx_providers(["CoreMLExecutionProvider", "CPUExecutionProvider"]) == ["CPUExecutionProvider"]

    monkeypatch.setenv("ATMA_ONNX_PROVIDERS", "CUDAExecutionProvider, CoreMLExecutionProvider")
    assert resolve_onnx_providers(["CoreMLExecutionProvider", "CPUExecutionProvider"]) == ["CoreMLExecutionProvider"]

    monkeypatch.setenv("ATMA_ONNX_PROVIDERS", "NonExistentEP")
    assert resolve_onnx_providers(["CoreMLExecutionProvider", "CPUExecutionProvider"]) == ["CPUExecutionProvider"]


def test_network_falls_back_to_cpu_when_accelerator_session_init_fails(tmp_path, monkeypatch):
    import utils.semantic as sem

    class DummyTokenizer:
        def enable_padding(self, **_kw):
            pass

        def enable_truncation(self, **_kw):
            pass

    attempts = []

    def fake_session(model_path, options, providers):
        attempts.append(list(providers))
        if providers != ["CPUExecutionProvider"]:
            raise RuntimeError("CoreML EP compile failure")
        return object()

    monkeypatch.delenv("ATMA_ONNX_PROVIDERS", raising=False)
    monkeypatch.setattr(sem.Tokenizer, "from_file", lambda _p: DummyTokenizer())
    monkeypatch.setattr(sem.ort, "get_available_providers", lambda: ["CoreMLExecutionProvider", "CPUExecutionProvider"])
    monkeypatch.setattr(sem.ort, "InferenceSession", fake_session)

    net = sem.Network(tmp_path, "encoder.onnx", "tokenizer.json")
    assert attempts == [["CoreMLExecutionProvider", "CPUExecutionProvider"], ["CPUExecutionProvider"]]
    assert net.providers == ["CPUExecutionProvider"]


def test_verifier_onnx_is_lazy_loaded_and_not_touched_by_encode_or_local_hybrid_scorer(tmp_path, monkeypatch):
    import numpy as np
    import utils.semantic as sem
    from utils.classifiers.backends import Choice, LocalHybridScorer

    loaded_weights: list[str] = []

    class FakeNetwork:
        def __init__(self, directory, weights, tokenizer, *, providers=None):
            loaded_weights.append(weights)
            self.weights = weights

        def infer(self, texts):
            n = len(texts)
            hidden = np.ones((n, 2, 4), dtype=np.float32)
            mask = np.ones((n, 2), dtype=np.int64)
            return hidden, mask

    monkeypatch.setattr(sem, "Network", FakeNetwork)
    (tmp_path / "encoder.onnx").write_bytes(b"stub")

    # 1. SemanticClassifier init + encode() must NOT load verifier.onnx!
    clf = sem.SemanticClassifier(tmp_path)
    assert loaded_weights == ["encoder.onnx"]
    assert clf._verifier is None
    vecs = clf.encode(["hello world"])
    assert vecs.shape == (1, 4)
    assert loaded_weights == ["encoder.onnx"]

    # 2. LocalHybridScorer using ONNX encode() must NOT load verifier.onnx!
    loaded_weights.clear()
    scorer = LocalHybridScorer(nlp_dir=tmp_path)
    scores = scorer.score_choices(
        "Lift weights",
        [Choice(id="physical", label="physical", description="Exercise")],
    )
    assert "physical" in scores
    assert loaded_weights == ["encoder.onnx"]

    # 3. Accessing .verifier lazily loads verifier.onnx once and caches it.
    v1 = clf.verifier
    v2 = clf.verifier
    assert v1 is v2
    assert loaded_weights == ["encoder.onnx", "verifier.onnx"]

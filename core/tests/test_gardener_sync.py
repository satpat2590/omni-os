"""Exercise publication with local Git, a fake board/gh and synthetic quality results."""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gardener_sync", ROOT / "scripts/gardener_sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


@pytest.mark.parametrize("tier,version", [(0, "1.2.4"), (1, "1.3.0"), (2, "1.3.0")])
def test_pack_version(tier, version):
    assert sync.next_version("1.2.3", tier) == version


def test_only_dev_cal_for_training():
    dev = {"id": "dev", "title": "Study a chord", "split": "dev_cal"}
    hold = {"id": "hold", "title": "Write music", "split": "holdout"}
    assert sync.split_cases([dev, hold]) == ([dev], [hold])
    sync.preserve_cases([dev, hold], [dev, hold, dict(hold, id="new", title="Play bass")])
    for changed in ([dev, dict(hold, title="Changed")], [dict(dev, title="Changed"), hold]):
        with pytest.raises(ValueError, match="Existing cases"):
            sync.preserve_cases([dev, hold], changed)
    for cases in [[dev], [dev, dict(hold, title=" study A   CHORD ")], [dev, dict(hold, id="dev")]]:
        with pytest.raises(ValueError):
            sync.split_cases(cases)


def test_full_holdout_gate():
    report = dict(answered_cases=90, total_cases=100, wrong_answer_rate=.07, exact_path_accuracy=.85)
    assert sync.gate(report, 100)["coverage"] == .9
    for invalid in [dict(answered_cases=89), dict(wrong_answer_rate=.071),
                    dict(wrong_answer_rate=float("nan")), dict(total_cases=99)]:
        with pytest.raises(ValueError):
            sync.gate({**report, **invalid}, 100)


def test_release_rollback_retry_and_scope(tmp_path, monkeypatch):
    base, repo = tmp_path / "base", tmp_path / "repo"
    subprocess.run(["git", "init", "-b", "main", base], check=True)
    monkeypatch.chdir(base)
    git = sync.git
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "core.hooksPath", str(tmp_path / "empty"))
    sync.SNAPS.mkdir(parents=True)
    sync.PACK.write_text('{"version":"1.2.3","schema_version":2}')
    latest = sync.SNAPS / "latest.json"
    latest.write_text("{}")
    git("add", ".")
    git("commit", "-m", "base")
    git("remote", "add", "origin", str(base))
    git("worktree", "add", "-b", "agent/pi/test", repo)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("OMNI_GARDENER_BRANCH", "agent/pi/test")
    calls = []
    original = sync.run

    def run(*args, **kwargs):
        calls.append(args)
        if args[0] == sync.board_path():
            return '{"scope":"base","assignee":"pi","status":"in_progress"}'
        if args[0] == "gh":
            if args[1] == "auth":
                return ""
            if args[2] == "list":
                return "[]"
            if sum(a[:3] == ("gh", "pr", "create") for a in calls) == 1:
                raise RuntimeError("simulated network failure")
            return "https://example.invalid/pr/1"
        if args[1] in ("scripts/hygiene.py", "scripts/check_trailers.py", "-m"):
            return ""
        return original(*args, **kwargs)

    monkeypatch.setattr(sync, "run", run)
    Path("unrelated").write_text("no")
    with pytest.raises(RuntimeError, match="out-of-scope"):
        sync.release("123", sync.fingerprint())
    Path("unrelated").unlink()
    source = Path("atma/api/utils/classifiers/example.py")
    source.parent.mkdir(parents=True)
    before = sync.fingerprint()
    source.write_text("example = 1")
    with pytest.raises(ValueError, match="changed inputs"):
        sync.release("123", before)

    with pytest.raises(RuntimeError, match="out-of-scope"):
        sync.release("123", sync.fingerprint())
    source.unlink()
    shard = Path("atma/soul_tree/tree/mental/languages.yaml")
    shard.parent.mkdir(parents=True)
    shard.write_text("nodes: []")
    monkeypatch.setattr(sync, "trained_baseline", lambda: "baseline")
    fail = True

    def tree(cmd, *args):
        if cmd == "audit":
            return {"strict_passed": True, "diagnostics": {"semantic_audit": {
                "enabled": True, "available": True, "nodes_embedded": 1}}}
        if cmd == "validate":
            return {"node_count": 1}
        if cmd == "snapshot":
            assert "--mark-trained" in args
            latest.write_text("changed")
            (sync.SNAPS / "pack-1.3.0.json").write_text("{}")
            if fail:
                raise RuntimeError("snapshot interrupted")
        return {"tier": 2, "action": "full_retrain", "reasons": [], "passed": True}

    monkeypatch.setattr(sync, "tree", tree)
    trained = []

    def candidate(*args):
        trained.append(True)
        return dict(answered=95, cases=100, wrong_answer_rate=.05, exact_path_accuracy=.90,
                    trained_coverage=.94, trained_wrong=.03)

    monkeypatch.setattr(sync, "candidate", candidate)
    monkeypatch.setattr(sync, "release_gates", lambda *args, **kwargs: {
        "triage": {"outcome": "review_required"},
        "cohort": {"cases": 0, "regressions": 0, "passed": True},
        "artifact": None,
    })
    monkeypatch.setattr(sync, "verify_trained_snapshot", lambda *args, **kwargs: {"retrievable": True})
    reviewed = sync.fingerprint()
    with pytest.raises(RuntimeError, match="snapshot interrupted"):
        sync.release("123", reviewed)
    assert sync.fingerprint() == reviewed and latest.read_text() == "{}"
    assert not git("diff", "--cached", "--name-only")
    fail = False
    with pytest.raises(RuntimeError, match="simulated network"):
        sync.release("123", reviewed)
    assert json.loads(sync.PACK.read_text()) == {"version": "1.3.0", "schema_version": 2}
    committed = git("rev-parse", "HEAD")
    sync.release("123", sync.fingerprint())
    assert len(trained) == 2 and git("rev-parse", "HEAD") == committed
    assert git("rev-parse", "origin/agent/pi/omni-123-gardener") == committed
    assert any(a[1:4] == ("move", "123", "review") for a in calls)
    assert not any("merge" in args for args in calls)


PROBE_REPORT = {
    "primary_backend": "instant",
    "backends": {
        "instant": {
            "category": "physical",
            "path": ["Culinary Arts", "Baking and Pastry"],
            "node_id": "physical/culinary-arts/baking-and-pastry",
            "confidence": 0.91,
        },
        "flat_fusion": {
            "category": "mental",
            "path": ["Music"],
            "node_id": "mental/music",
        },
    },
}


def test_parse_probe_prediction_reads_primary_backend():
    parsed = sync.parse_probe_prediction(PROBE_REPORT)
    assert parsed["category"] == "physical"
    assert parsed["path"] == ["Culinary Arts", "Baking and Pastry"]
    assert parsed["node_id"] == "physical/culinary-arts/baking-and-pastry"
    assert sync.parse_probe_prediction({"paths": [{"category": "mental"}]}) == {}


def test_predict_with_candidate_uses_directory_and_probe_backends(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    directory = tmp_path / "candidate"
    directory.mkdir()
    (directory / "manifest.json").write_text('{"backend_type":"prototype_head"}', encoding="utf-8")
    calls = []

    def fake_tree(*args):
        calls.append(args)
        return PROBE_REPORT

    monkeypatch.setattr(sync, "_load_candidate_model", lambda _directory: None)
    monkeypatch.setattr(sync, "tree", fake_tree)
    predicted = sync._predict_with_candidate(directory)({
        "title": "Bake sourdough",
        "description": "Saturday loaf",
    })
    assert predicted["path"] == ["Culinary Arts", "Baking and Pastry"]
    assert calls, "probe must run when the candidate model is not loaded in-process"
    args = calls[0]
    assert args[0] == "probe"
    assert "--nlp-dir" in args and str(directory) in args
    assert "--file" in args
    assert "--backends" in args and "prototype_head" in args


def test_predict_with_candidate_classifies_loaded_candidate(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    directory = tmp_path / "candidate"
    directory.mkdir()
    seen = {}

    class FakeModel:
        def classify(self, title, description, tree):
            seen["title"] = title
            seen["tree"] = tree
            return type("R", (), {
                "category": "physical",
                "path": ["Culinary Arts", "Baking and Pastry"],
                "node_id": "physical/culinary-arts/baking-and-pastry",
                "confidence": 0.88,
            })()

    monkeypatch.setattr(sync, "_load_candidate_model", lambda path: FakeModel() if Path(path) == directory else None)
    monkeypatch.setattr(sync, "SoulTreeView", None, raising=False)
    import sys
    sys.path[:0] = [str(ROOT / "atma" / "api"), str(ROOT)]
    predicted = sync._predict_with_candidate(directory)({"title": "Bake sourdough"})
    assert seen["title"] == "Bake sourdough"
    assert predicted["category"] == "physical"
    assert predicted["path"][-1] == "Baking and Pastry"


def test_release_gates_runs_real_cohort_parser(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    directory = tmp_path / "candidate"
    directory.mkdir()
    (directory / "manifest.json").write_text('{"backend_type":"reembed_only"}', encoding="utf-8")
    cohort = tmp_path / "cohort.json"
    cohort.write_text(json.dumps({"cases": [{
        "id": "feedback-1",
        "title": "Bake sourdough",
        "expected_category": "physical",
        "expected_path": ["Culinary Arts", "Baking and Pastry"],
    }]}), encoding="utf-8")
    store = tmp_path / "store"
    monkeypatch.setenv("OMNI_DHARMA_COHORT", str(cohort))
    monkeypatch.setenv("ATMA_ODIN_ARTIFACT_STORE", str(store))
    monkeypatch.setattr(sync, "_load_candidate_model", lambda _directory: None)
    monkeypatch.setattr(sync, "tree", lambda *args: PROBE_REPORT)
    (directory / "model.onnx").write_bytes(b"candidate")
    gates = sync.release_gates(1, directory, ["docs/GARDENER.md"])
    assert gates["cohort"]["passed"] is True
    assert gates["cohort"]["cases"] == 1
    assert gates["cohort"]["regressions"] == 0
    assert gates["triage"]["outcome"] == "no_review_needed"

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
    sync.preserve_holdout([dev, hold], [dev, hold, dict(hold, id="new", title="Play bass")])
    with pytest.raises(ValueError, match="Holdout cases"):
        sync.preserve_holdout([dev, hold], [dev, dict(hold, title="Changed")])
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

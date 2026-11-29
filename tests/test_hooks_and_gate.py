"""Tests for repo-managed git hooks, scripts/install_hooks.py, and scripts/review_gate.py."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import install_hooks  # noqa: E402
import review_gate  # noqa: E402

VALID_TRAILERS = "\n\nCard: OMNI-26\nAgent: antigravity"


def _git(repo: Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    full_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test Agent",
        "GIT_AUTHOR_EMAIL": "agent@example.com",
        "GIT_COMMITTER_NAME": "Test Agent",
        "GIT_COMMITTER_EMAIL": "agent@example.com",
        "OMNI_PYTHON": sys.executable,
    }
    if env:
        full_env.update(env)
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
        env=full_env,
    )


def _setup_hooked_repo(tmp_path: Path, *, with_remote: bool = False) -> tuple[Path, Path | None]:
    """Create a throwaway git repo with scripts/hygiene.py, check_trailers.py, and hooks installed."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")

    # Copy the repo's real scripts and hooks into the throwaway repo.
    scripts_dst = repo / "scripts"
    hooks_dst = scripts_dst / "hooks"
    hooks_dst.mkdir(parents=True)
    for name in ("hygiene.py", "check_trailers.py", "install_hooks.py", "review_gate.py"):
        shutil.copy2(ROOT / "scripts" / name, scripts_dst / name)
    for hook in ("pre-commit", "commit-msg", "pre-push"):
        shutil.copy2(ROOT / "scripts" / "hooks" / hook, hooks_dst / hook)

    (repo / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial commit")

    remote: Path | None = None
    if with_remote:
        remote = tmp_path / "origin.git"
        _git(tmp_path, "init", "-q", "--bare", str(remote))
        _git(repo, "remote", "add", "origin", str(remote))
        _git(repo, "push", "-q", "-u", "origin", "main")

    assert install_hooks.install(repo) == 0
    return repo, remote


# ---------------------------------------------------------------------------
# install_hooks.py
# ---------------------------------------------------------------------------


def test_install_hooks_install_check_uninstall(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path)

    # Installed & executable -> check passes.
    assert install_hooks.check(repo) == 0
    hooks_path = _git(repo, "config", "--get", "core.hooksPath").stdout.strip()
    assert hooks_path == "scripts/hooks"

    # Non-executable hook causes --check to fail.
    pre_commit = repo / "scripts" / "hooks" / "pre-commit"
    pre_commit.chmod(pre_commit.stat().st_mode & ~(stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
    assert install_hooks.check(repo) == 1

    # Re-installing restores executable bits.
    assert install_hooks.install(repo) == 0
    assert install_hooks.check(repo) == 0

    # Uninstall clears core.hooksPath and makes --check fail.
    assert install_hooks.uninstall(repo) == 0
    assert install_hooks.check(repo) == 1
    # Uninstall is idempotent when already unset.
    assert install_hooks.uninstall(repo) == 0

    # CLI subprocess invocation works under both sys.executable and system python3.
    pythons = [sys.executable]
    sys_py3 = shutil.which("python3")
    if sys_py3 and Path(sys_py3).resolve() != Path(sys.executable).resolve():
        pythons.append(sys_py3)
    for py in pythons:
        res_help = subprocess.run(
            [py, str(ROOT / "scripts" / "install_hooks.py"), "--help"],
            capture_output=True,
            text=True,
        )
        assert res_help.returncode == 0, f"{py}: {res_help.stderr}"
        res_inst = subprocess.run(
            [py, str(ROOT / "scripts" / "install_hooks.py"), "--repo", str(repo)],
            capture_output=True,
            text=True,
        )
        assert res_inst.returncode == 0, f"{py}: {res_inst.stderr}"
        res_chk = subprocess.run(
            [py, str(ROOT / "scripts" / "install_hooks.py"), "--check", "--repo", str(repo)],
            capture_output=True,
            text=True,
        )
        assert res_chk.returncode == 0, f"{py}: {res_chk.stderr}"


# ---------------------------------------------------------------------------
# pre-commit hook
# ---------------------------------------------------------------------------


def test_pre_commit_blocks_direct_commits_on_main_and_instance(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path)

    # Direct commit on main is blocked.
    (repo / "note.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "note.txt")
    res = _git(repo, "commit", "-m", "direct on main" + VALID_TRAILERS, check=False)
    assert res.returncode != 0
    assert "direct commits on 'main' are not allowed" in res.stderr

    # Escape hatch OMNI_ALLOW_DIRECT_COMMIT=1 allows operator commit on main.
    res_ok = _git(
        repo,
        "commit",
        "-m",
        "operator release commit" + VALID_TRAILERS,
        check=False,
        env={"OMNI_ALLOW_DIRECT_COMMIT": "1"},
    )
    assert res_ok.returncode == 0, res_ok.stderr

    # Direct commit on instance/* is also blocked.
    _git(repo, "checkout", "-q", "-b", "instance/demo")
    (repo / "instance_note.txt").write_text("demo\n", encoding="utf-8")
    _git(repo, "add", "instance_note.txt")
    res_inst = _git(repo, "commit", "-m", "direct on instance" + VALID_TRAILERS, check=False)
    assert res_inst.returncode != 0
    assert "direct commits on 'instance/demo' are not allowed" in res_inst.stderr


def test_pre_commit_blocks_hygiene_leaks_and_respects_extra_and_skip(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-26-test")

    # Dynamically build synthetic leak strings so this test file itself stays hygiene-clean.
    fake_home = "/" + "Users" + "/alice/omni"
    fake_token = "sk-" + "ant-" + ("a" * 24)

    # 1. Home path leak is blocked.
    (repo / "leak.txt").write_text(f"path = {fake_home}\n", encoding="utf-8")
    _git(repo, "add", "leak.txt")
    res = _git(repo, "commit", "-m", "leak home path" + VALID_TRAILERS, check=False)
    assert res.returncode != 0
    assert "home path" in (res.stdout + res.stderr)

    # 2. API token leak is blocked.
    (repo / "leak.txt").write_text(f"token = {fake_token}\n", encoding="utf-8")
    _git(repo, "add", "leak.txt")
    res_tok = _git(repo, "commit", "-m", "leak token" + VALID_TRAILERS, check=False)
    assert res_tok.returncode != 0
    assert "API token" in (res_tok.stdout + res_tok.stderr)

    # 3. Clean file succeeds.
    (repo / "leak.txt").write_text("clean content\n", encoding="utf-8")
    _git(repo, "add", "leak.txt")
    res_clean = _git(repo, "commit", "-m", "clean change" + VALID_TRAILERS, check=False)
    assert res_clean.returncode == 0, res_clean.stderr

    # 4. OMNI_HYGIENE_EXTRA is respected.
    extra = tmp_path / "extra_patterns.txt"
    extra.write_text(r"\bSecretCodename\b" + "\n", encoding="utf-8")
    (repo / "extra.txt").write_text("mentions SecretCodename here\n", encoding="utf-8")
    _git(repo, "add", "extra.txt")
    res_extra = _git(
        repo,
        "commit",
        "-m",
        "extra pattern hit" + VALID_TRAILERS,
        check=False,
        env={"OMNI_HYGIENE_EXTRA": str(extra)},
    )
    assert res_extra.returncode != 0
    assert "machine pattern 1" in (res_extra.stdout + res_extra.stderr)

    # 5. Instance hygiene skip when core/registry.yaml exists and OMNI_HOOK_SKIP_INSTANCE_HYGIENE=1.
    (repo / "core").mkdir(exist_ok=True)
    (repo / "core" / "registry.yaml").write_text("jobs: []\n", encoding="utf-8")
    res_skip = _git(
        repo,
        "commit",
        "-m",
        "instance skip" + VALID_TRAILERS,
        check=False,
        env={"OMNI_HYGIENE_EXTRA": str(extra), "OMNI_HOOK_SKIP_INSTANCE_HYGIENE": "1"},
    )
    assert res_skip.returncode == 0, res_skip.stderr


# ---------------------------------------------------------------------------
# commit-msg hook
# ---------------------------------------------------------------------------


def test_commit_msg_enforces_trailers_and_allows_merges(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-26-msg")

    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "a.txt")

    # Missing both trailers.
    r1 = _git(repo, "commit", "-m", "no trailers", check=False)
    assert r1.returncode != 0
    assert "Card" in r1.stderr and "Agent" in r1.stderr

    # Missing Agent trailer.
    r2 = _git(repo, "commit", "-m", "only card\n\nCard: OMNI-26", check=False)
    assert r2.returncode != 0
    assert "Agent" in r2.stderr

    # Missing Card trailer.
    r3 = _git(repo, "commit", "-m", "only agent\n\nAgent: antigravity", check=False)
    assert r3.returncode != 0
    assert "Card" in r3.stderr

    # Invalid Card format.
    r4 = _git(repo, "commit", "-m", "bad card\n\nCard: 26\nAgent: antigravity", check=False)
    assert r4.returncode != 0
    assert "Card" in r4.stderr

    # Valid trailers with git comment lines ignored.
    r5 = _git(
        repo,
        "commit",
        "-m",
        "valid change\n\n# comment line\nCard: OMNI-26\nAgent: antigravity\nCo-Authored-By: Bot <bot@example.com>",
        check=False,
    )
    assert r5.returncode == 0, r5.stderr

    # Merge commit onto main is allowed by both pre-commit (MERGE_HEAD) and commit-msg.
    _git(repo, "checkout", "-q", "main")
    r_merge = _git(
        repo,
        "merge",
        "--no-ff",
        "-m",
        "Merge branch 'agent/antigravity/omni-26-msg'",
        "agent/antigravity/omni-26-msg",
        check=False,
    )
    assert r_merge.returncode == 0, r_merge.stderr


# ---------------------------------------------------------------------------
# pre-push hook
# ---------------------------------------------------------------------------


def test_pre_push_enforces_trailers_hygiene_and_handles_missing_origin_main(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path, with_remote=True)
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-26-push")

    # Clean commit with valid trailers pushes cleanly.
    (repo / "feature.txt").write_text("good feature\n", encoding="utf-8")
    _git(repo, "add", "feature.txt")
    _git(repo, "commit", "-q", "-m", "add feature" + VALID_TRAILERS)
    r_ok = _git(repo, "push", "-u", "origin", "agent/antigravity/omni-26-push", check=False)
    assert r_ok.returncode == 0, r_ok.stderr

    # Commit bypassing commit-msg (--no-verify) is caught by pre-push.
    (repo / "feature2.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "feature2.txt")
    _git(repo, "commit", "-q", "--no-verify", "-m", "forgot trailers")
    r_bad_trailer = _git(repo, "push", "origin", "agent/antigravity/omni-26-push", check=False)
    assert r_bad_trailer.returncode != 0
    assert "forgot trailers" in r_bad_trailer.stdout or "lack trailers" in r_bad_trailer.stderr

    # Reset back to valid commit, then test hygiene leak caught by pre-push.
    _git(repo, "reset", "--hard", "HEAD~1")
    fake_email = "someone@" + "gmail.com"
    (repo / "leak_push.txt").write_text(f"contact {fake_email}\n", encoding="utf-8")
    _git(repo, "add", "leak_push.txt")
    _git(repo, "commit", "-q", "--no-verify", "-m", "sneaky leak" + VALID_TRAILERS)
    r_bad_hygiene = _git(repo, "push", "origin", "agent/antigravity/omni-26-push", check=False)
    assert r_bad_hygiene.returncode != 0
    assert "personal email" in (r_bad_hygiene.stdout + r_bad_hygiene.stderr)

    # Graceful fallback when origin/main is absent (fresh empty bare remote).
    no_main_repo, _ = _setup_hooked_repo(tmp_path / "nomain", with_remote=False)
    empty_remote = tmp_path / "empty_origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(empty_remote))
    _git(no_main_repo, "remote", "add", "origin", str(empty_remote))
    _git(no_main_repo, "branch", "-m", "main", "work")
    (no_main_repo / "w.txt").write_text("ok\n", encoding="utf-8")
    _git(no_main_repo, "add", "w.txt")
    _git(no_main_repo, "commit", "-q", "-m", "work commit" + VALID_TRAILERS)
    r_fallback = _git(no_main_repo, "push", "-u", "origin", "work", check=False)
    assert r_fallback.returncode == 0, r_fallback.stderr


# ---------------------------------------------------------------------------
# scripts/review_gate.py unit tests
# ---------------------------------------------------------------------------


def test_review_gate_auto_for_small_localized_change():
    verdict = review_gate.classify_diff(["docs/notes.md", "tests/test_sample.py"], lines_changed=42)
    assert verdict["tier"] == "auto"
    assert verdict["reasons"] == []
    assert verdict["auto_merge_eligible"] is True
    assert verdict["changed_files"] == ["docs/notes.md", "tests/test_sample.py"]
    assert verdict["lines_changed"] == 42


@pytest.mark.parametrize(
    "path, expected_category",
    [
        ("core/omni_core/runner.py", "core control plane & secrets"),
        ("core/omni_core/registry.py", "core control plane & secrets"),
        ("core/omni_core/ledger.py", "core control plane & secrets"),
        ("core/omni_core/launchd.py", "core control plane & secrets"),
        ("core/bin/omni-svc", "core control plane & secrets"),
        ("core/board/001_init.sql", "core control plane & secrets"),
        ("atma/api/migrations/004_index.sql", "schema & auth/security"),
        ("atma/api/utils/auth.py", "schema & auth/security"),
        ("atma/api/utils/connections.py", "schema & auth/security"),
        ("atma/mcp/local_server.py", "schema & auth/security"),
        (".github/workflows/ci.yml", "governance & CI/supply chain"),
        ("AGENTS.md", "governance & CI/supply chain"),
        ("scripts/hygiene.py", "governance & CI/supply chain"),
        ("scripts/check_trailers.py", "governance & CI/supply chain"),
        ("scripts/hooks/pre-commit", "governance & CI/supply chain"),
        ("scripts/review_gate.py", "governance & CI/supply chain"),
        ("install.sh", "governance & CI/supply chain"),
    ],
)
def test_review_gate_high_risk_paths_trigger_human(path: str, expected_category: str):
    verdict = review_gate.classify_diff([path], lines_changed=5)
    assert verdict["tier"] == "human"
    assert verdict["auto_merge_eligible"] is False
    assert any(path in r and expected_category in r for r in verdict["reasons"])


def test_review_gate_thresholds_and_card_tier_override():
    # Exact boundaries stay auto.
    boundary = review_gate.classify_diff([f"f{i}.py" for i in range(10)], lines_changed=400)
    assert boundary["tier"] == "auto"
    assert boundary["auto_merge_eligible"] is True

    # >10 files triggers human.
    too_many_files = review_gate.classify_diff([f"f{i}.py" for i in range(11)], lines_changed=11)
    assert too_many_files["tier"] == "human"
    assert any("11 changed files exceeds threshold of 10" in r for r in too_many_files["reasons"])

    # >400 lines triggers human.
    too_many_lines = review_gate.classify_diff(["module.py"], lines_changed=401)
    assert too_many_lines["tier"] == "human"
    assert any("401 lines changed exceeds threshold of 400" in r for r in too_many_lines["reasons"])

    # Custom thresholds respected.
    custom = review_gate.classify_diff(["a.py", "b.py", "c.py"], lines_changed=50, max_files=2, max_lines=40)
    assert custom["tier"] == "human"
    assert len(custom["reasons"]) == 2

    # Explicit --card-tier human always yields human.
    override = review_gate.classify_diff(["docs/tiny.md"], lines_changed=1, card_tier="human")
    assert override["tier"] == "human"
    assert override["auto_merge_eligible"] is False
    assert "card tier override: human" in override["reasons"]


# ---------------------------------------------------------------------------
# scripts/review_gate.py & omni-sdlc/bin/omni-review-gate integration tests
# ---------------------------------------------------------------------------


def _init_gate_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "gate_repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("# Gate Repo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "base commit")
    return repo


def test_review_gate_cli_and_wrapper_integration(tmp_path: Path):
    repo = _init_gate_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-26-small")
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("line 1\nline 2\n", encoding="utf-8")
    _git(repo, "add", "docs/guide.md")
    _git(repo, "commit", "-q", "-m", "add small guide" + VALID_TRAILERS)

    # 1. --check --json on clean small branch -> exit 0, auto_merge_eligible True.
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "review_gate.py"), "main...HEAD", "--check", "--json", "--repo", str(repo)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    verdict = json.loads(res.stdout)
    assert verdict["tier"] == "auto"
    assert verdict["reasons"] == []
    assert verdict["changed_files"] == ["docs/guide.md"]
    assert verdict["lines_changed"] == 2
    assert verdict["hygiene_ok"] is True
    assert verdict["trailers_ok"] is True
    assert verdict["auto_merge_eligible"] is True

    # 2. Wrapper omni-sdlc/bin/omni-review-gate works identically.
    wrapper = ROOT / "omni-sdlc" / "bin" / "omni-review-gate"
    assert os.access(wrapper, os.X_OK)
    res_wrap = subprocess.run(
        [str(wrapper), "main...HEAD", "--json", "--repo", str(repo)],
        capture_output=True,
        text=True,
        env={**os.environ, "OMNI_PYTHON": sys.executable},
    )
    assert res_wrap.returncode == 0, res_wrap.stderr
    wrap_verdict = json.loads(res_wrap.stdout)
    assert wrap_verdict["tier"] == "auto"
    assert wrap_verdict["auto_merge_eligible"] is True

    # 3. Touching core/omni_core/runner.py -> human with exact reason.
    (repo / "core" / "omni_core").mkdir(parents=True)
    (repo / "core" / "omni_core" / "runner.py").write_text("# runner change\n", encoding="utf-8")
    _git(repo, "add", "core/omni_core/runner.py")
    _git(repo, "commit", "-q", "-m", "update runner" + VALID_TRAILERS)

    res_hr = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "review_gate.py"), "main...HEAD", "--check", "--json", "--repo", str(repo)],
        capture_output=True,
        text=True,
    )
    assert res_hr.returncode == 0, res_hr.stderr
    hr_verdict = json.loads(res_hr.stdout)
    assert hr_verdict["tier"] == "human"
    assert hr_verdict["hygiene_ok"] is True
    assert hr_verdict["trailers_ok"] is True
    assert hr_verdict["auto_merge_eligible"] is False
    assert any("core/omni_core/runner.py" in r for r in hr_verdict["reasons"])

    # 4. Missing trailer fails --check (exit 1) and sets trailers_ok=False.
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-26-notrailer")
    (repo / "small.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "small.txt")
    _git(repo, "commit", "-q", "-m", "missing trailers")

    res_nt = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "review_gate.py"), "main...HEAD", "--check", "--json", "--repo", str(repo)],
        capture_output=True,
        text=True,
    )
    assert res_nt.returncode == 1
    nt_verdict = json.loads(res_nt.stdout)
    assert nt_verdict["tier"] == "auto"
    assert nt_verdict["hygiene_ok"] is True
    assert nt_verdict["trailers_ok"] is False
    assert nt_verdict["auto_merge_eligible"] is False

    # 5. Oversized diff (>400 lines) triggers human in a real git repo.
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-26-big")
    (repo / "big.txt").write_text("\n".join(f"line {i}" for i in range(420)) + "\n", encoding="utf-8")
    _git(repo, "add", "big.txt")
    _git(repo, "commit", "-q", "-m", "large change" + VALID_TRAILERS)

    res_big = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "review_gate.py"), "main...HEAD", "--json", "--repo", str(repo)],
        capture_output=True,
        text=True,
    )
    assert res_big.returncode == 0
    big_verdict = json.loads(res_big.stdout)
    assert big_verdict["tier"] == "human"
    assert big_verdict["lines_changed"] == 420
    assert any("lines changed exceeds threshold" in r for r in big_verdict["reasons"])


def test_ci_workflow_has_review_tier_job_and_preserves_existing_jobs(tmp_path: Path):
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    jobs = ci["jobs"]
    for required in ("tests", "hygiene", "traceability", "review-tier"):
        assert required in jobs
    review_tier = jobs["review-tier"]
    assert "pull_request" in review_tier["if"]
    step_runs = "\n".join(step.get("run", "") for step in review_tier["steps"])
    assert "scripts/review_gate.py" in step_runs
    assert "GITHUB_STEP_SUMMARY" in step_runs

    # Execute the summary formatting python3 snippet under system python3 (and sys.executable)
    # to ensure compatibility with Python 3.9+ (e.g., no backslashes inside f-string expressions).
    snippet = step_runs.split("python3 -c '", 1)[1].rsplit("' \"$verdict\"", 1)[0]
    sample = json.dumps(
        {
            "tier": "human",
            "reasons": ["high-risk path (governance & CI/supply chain): .github/workflows/ci.yml"],
            "changed_files": [".github/workflows/ci.yml"],
            "lines_changed": 25,
            "hygiene_ok": None,
            "trailers_ok": None,
            "auto_merge_eligible": False,
        }
    )
    summary_file = tmp_path / "summary.md"
    py = shutil.which("python3") or sys.executable
    res = subprocess.run(
        [py, "-c", snippet, sample],
        capture_output=True,
        text=True,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary_file)},
    )
    assert res.returncode == 0, res.stderr
    written = summary_file.read_text(encoding="utf-8")
    assert "Review Tier: `human`" in written
    assert ".github/workflows/ci.yml" in written

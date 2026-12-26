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
import domain_ops  # noqa: E402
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
    for name in ("hygiene.py", "check_trailers.py", "install_hooks.py", "review_gate.py", "domain_ops.py"):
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


# ---------------------------------------------------------------------------
# scripts/domain_ops.py
# ---------------------------------------------------------------------------


def test_domain_ops_resolver_manifest_and_fence(tmp_path: Path):
    # Real repo resolution reads .agents/agents/soul-tree/manifest.yaml.
    scope = domain_ops.get_domain_scope("soul-tree", repo_root=ROOT)
    assert scope["manifest_path"] is not None
    assert "atma/soul_tree/**" in scope["allowed_globs"]
    assert "atma/api/utils/classifiers/benchmark*.json" in scope["allowed_globs"]

    # Built-in + manifest domain classification (benchmark*.json stays pure soul-tree).
    assert domain_ops.resolve_path_domain("atma/soul_tree/omni_soul_tree.yaml", repo_root=ROOT) == "soul-tree"
    assert domain_ops.resolve_path_domain("atma/api/utils/classifiers/benchmark_real.json", repo_root=ROOT) == "soul-tree"
    assert domain_ops.resolve_path_domain("atma/api/tests/test_soul_tree_cli.py", repo_root=ROOT) == "soul-tree"
    assert domain_ops.resolve_path_domain("atma/api/utils/classifiers/flat_fusion.py", repo_root=ROOT) == "odin"
    assert domain_ops.resolve_path_domain("atma/api/main.py", repo_root=ROOT) == "atma"
    assert domain_ops.resolve_path_domain("core/omni_core/board.py", repo_root=ROOT) == "platform"
    assert domain_ops.resolve_path_domain("scripts/review_gate.py", repo_root=ROOT) == "platform"

    # Alias `omni` resolves to `platform` manifest.
    omni_scope = domain_ops.get_domain_scope("omni", repo_root=ROOT)
    plat_scope = domain_ops.get_domain_scope("platform", repo_root=ROOT)
    assert omni_scope["domain"] == "platform"
    assert omni_scope["allowed_globs"] == plat_scope["allowed_globs"]
    assert omni_scope["denied_globs"] == plat_scope["denied_globs"]

    # Mutual deny_only fencing for soul-tree <-> odin; platform/omni and atma are unfenced (fence_mode: none).
    assert domain_ops.get_domain_scope("soul-tree", repo_root=ROOT)["fence_mode"] == "deny_only"
    assert domain_ops.get_domain_scope("odin", repo_root=ROOT)["fence_mode"] == "deny_only"
    assert domain_ops.get_domain_scope("platform", repo_root=ROOT)["fence_mode"] == "none"
    assert domain_ops.get_domain_scope("atma", repo_root=ROOT)["fence_mode"] == "none"

    assert domain_ops.check_scope_fence(["core/omni_core/dispatch.py"], domain="omni", repo_root=ROOT)["allowed"] is True
    assert domain_ops.check_scope_fence(["atma/soul_tree/omni_soul_tree.yaml"], domain="platform", repo_root=ROOT)["allowed"] is True
    assert domain_ops.check_scope_fence(["atma/api/main.py", "core/omni_core/board.py"], domain="atma", repo_root=ROOT)["allowed"] is True

    # soul-tree denies Odin classifier files and governance/secrets, but allows non-Odin tooling (e.g. atma/cli.py).
    assert domain_ops.check_scope_fence(["atma/soul_tree/omni_soul_tree.yaml", "atma/cli.py"], domain="soul-tree", repo_root=ROOT)["allowed"] is True
    assert domain_ops.check_scope_fence(
        ["atma/api/utils/classifiers/flat_fusion.py", "atma/soul_tree/AGENTS.md", "scripts/atma-train"],
        domain="soul-tree",
        repo_root=ROOT,
    )["violations"] == [
        "atma/api/utils/classifiers/flat_fusion.py",
        "atma/soul_tree/AGENTS.md",
        "scripts/atma-train",
    ]

    # odin denies Soul Tree paths and governance/secrets, but allows classifiers and helpers.
    assert domain_ops.check_scope_fence(["atma/api/utils/classifiers/flat_fusion.py", "scripts/atma-train"], domain="odin", repo_root=ROOT)["allowed"] is True
    assert domain_ops.check_scope_fence(
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/api/tests/test_soul_tree_cli.py", "AGENTS.md"],
        domain="odin",
        repo_root=ROOT,
    )["violations"] == [
        "AGENTS.md",
        "atma/api/tests/test_soul_tree_cli.py",
        "atma/soul_tree/omni_soul_tree.yaml",
    ]

    # Stdlib manifest parser matches PyYAML output on all repo manifests.
    for dom in ("soul-tree", "platform", "atma", "odin"):
        dom_scope = domain_ops.get_domain_scope(dom, repo_root=ROOT)
        manifest_text = (ROOT / ".agents" / "agents" / dom / "manifest.yaml").read_text(encoding="utf-8")
        parsed_stdlib = domain_ops._parse_manifest_stdlib(manifest_text)
        assert parsed_stdlib["allowed_globs"] == dom_scope["allowed_globs"], dom
        assert parsed_stdlib["denied_globs"] == dom_scope["denied_globs"], dom

    # Custom manifest domain discovery in an isolated repo.
    custom_manifest = tmp_path / ".agents" / "agents" / "payments" / "manifest.yaml"
    custom_manifest.parent.mkdir(parents=True)
    custom_manifest.write_text(
        "version: 1\nname: payments\nscope: payments\nallowed_globs:\n  - \"billing/**\"\ndenied_globs:\n  - \"billing/secrets.env\"\n",
        encoding="utf-8",
    )
    assert domain_ops.resolve_path_domain("billing/invoice.py", repo_root=tmp_path) == "payments"
    fence_ok = domain_ops.check_scope_fence(["billing/invoice.py"], domain="payments", repo_root=tmp_path)
    assert fence_ok["allowed"] is True
    fence_bad = domain_ops.check_scope_fence(["billing/secrets.env", "core/x.py"], domain="payments", repo_root=tmp_path)
    assert fence_bad["allowed"] is False
    assert fence_bad["violations"] == ["billing/secrets.env", "core/x.py"]

    # CLI works under both sys.executable and system python3 (no PyYAML required).
    py = shutil.which("python3") or sys.executable
    r_ok = subprocess.run(
        [py, str(ROOT / "scripts" / "domain_ops.py"), "fence", "--domain", "soul-tree", "--repo", str(ROOT),
         "atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/benchmark_real.json"],
        capture_output=True,
        text=True,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    r_bad = subprocess.run(
        [py, str(ROOT / "scripts" / "domain_ops.py"), "fence", "--domain", "soul-tree", "--repo", str(ROOT),
         "atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/flat_fusion.py"],
        capture_output=True,
        text=True,
    )
    assert r_bad.returncode == 1
    assert "flat_fusion.py" in r_bad.stderr


# ---------------------------------------------------------------------------
# Domain-aware scripts/review_gate.py (Soul Tree Tier 0/1/2 + governance)
# ---------------------------------------------------------------------------


def test_review_gate_soul_tree_tier01_expansion_vs_tier2_and_governance():
    # Pure soul-tree Tier 0/1 YAML + benchmark expansion gets max_lines = 1200 -> auto.
    v_t0 = review_gate.classify_diff(
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/benchmark_real.json"],
        lines_changed=950,
        soul_tree_drift_tier=0,
        repo_root=ROOT,
    )
    assert v_t0["tier"] == "auto"
    assert v_t0["auto_merge_eligible"] is True
    assert v_t0["domains"] == ["soul-tree"]
    assert v_t0["soul_tree_drift_tier"] == 0

    # A package release (manifest version bump plus its changelog) keeps the expansion allowance.
    v_pack = review_gate.classify_diff(
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/soul_tree/soul-tree-pack.json",
         "atma/soul_tree/PACKAGES.md", "atma/api/utils/classifiers/benchmark_real.json"],
        lines_changed=950,
        soul_tree_drift_tier=0,
        repo_root=ROOT,
    )
    assert v_pack["tier"] == "auto"
    assert v_pack["auto_merge_eligible"] is True
    assert v_pack["domains"] == ["soul-tree"]

    v_t1 = review_gate.classify_diff(
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/benchmark_real.json"],
        lines_changed=1200,
        soul_tree_drift_tier=1,
        repo_root=ROOT,
    )
    assert v_t1["tier"] == "auto"
    assert v_t1["auto_merge_eligible"] is True
    assert v_t1["soul_tree_drift_tier"] == 1

    # Exceeding 1200 lines still escalates to human.
    v_t1_big = review_gate.classify_diff(
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/benchmark_real.json"],
        lines_changed=1201,
        soul_tree_drift_tier=1,
        repo_root=ROOT,
    )
    assert v_t1_big["tier"] == "human"
    assert any("exceeds threshold of 1200" in r for r in v_t1_big["reasons"])

    # Non-expansion Soul Tree Python edits stay at default max_lines = 400.
    v_py = review_gate.classify_diff(["atma/soul_tree/schema.py"], lines_changed=500, repo_root=ROOT)
    assert v_py["tier"] == "human"
    assert any("exceeds threshold of 400" in r for r in v_py["reasons"])

    # Mixed domain diff stays at default max_lines = 400.
    v_mix = review_gate.classify_diff(
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/flat_fusion.py"],
        lines_changed=500,
        soul_tree_drift_tier=0,
        repo_root=ROOT,
    )
    assert v_mix["domains"] == ["odin", "soul-tree"]
    assert v_mix["tier"] == "human"
    assert any("exceeds threshold of 400" in r for r in v_mix["reasons"])

    # Drift Tier 2 escalates even a tiny 5-line diff to human.
    v_t2 = review_gate.classify_diff(
        ["atma/soul_tree/omni_soul_tree.yaml"],
        lines_changed=5,
        soul_tree_drift_tier=2,
        soul_tree_drift_reasons=["1 node(s) removed (threshold >= 1)"],
        repo_root=ROOT,
    )
    assert v_t2["tier"] == "human"
    assert v_t2["auto_merge_eligible"] is False
    assert v_t2["soul_tree_drift_tier"] == 2
    assert any("Tier 2" in r and "removed" in r for r in v_t2["reasons"])


@pytest.mark.parametrize(
    "path",
    [
        "atma/soul_tree/AGENTS.md",
        "atma/soul_tree/drift_policy.yaml",
        ".agents/agents/soul-tree/manifest.yaml",
        ".agents/plugins/omni-soul-tree/hooks/guard_scope.py",
    ],
)
def test_review_gate_soul_tree_governance_paths_escalate_to_human(path: str):
    verdict = review_gate.classify_diff([path], lines_changed=3, repo_root=ROOT)
    assert verdict["tier"] == "human"
    assert verdict["auto_merge_eligible"] is False
    assert any(path in r and "soul-tree governance" in r for r in verdict["reasons"])


def _sample_soul_tree_yaml(*, extra_nodes: list[dict] | None = None, drop_ids: set[str] | None = None, edit_desc: bool = False) -> str:
    nodes = []
    # Build 24 base nodes so editing 1 rubric is 4.17% (< 5% Tier 1 threshold -> Tier 0)
    # and adding 1 leaf is 4.17% (< 10% Tier 2 threshold -> Tier 1).
    for idx in range(1, 9):
        nodes.append(
            {
                "id": f"mental/group-{idx}",
                "name": f"Group {idx}",
                "category": "mental",
                "parent": None,
                "description": f"Top-level mental group {idx}" + (" refined" if (edit_desc and idx == 1) else ""),
                "outcome": f"Outcome for group {idx}",
                "includes": [f"Topic {idx}A"],
                "excludes": [f"Other {idx}"],
                "examples": [f"Task {idx}-{k}" for k in range(1, 6)],
                "governance": None,
            }
        )
        for sub in ("alpha", "beta"):
            nodes.append(
                {
                    "id": f"mental/group-{idx}/{sub}",
                    "name": f"Group {idx} {sub.title()}",
                    "category": "mental",
                    "parent": f"mental/group-{idx}",
                    "description": f"Subtopic {sub} under group {idx}",
                    "outcome": f"Outcome for {idx} {sub}",
                    "includes": [f"Subtopic {idx} {sub}"],
                    "excludes": [f"Not {idx} {sub}"],
                    "examples": [f"Subtask {idx}-{sub}-{k}" for k in range(1, 6)],
                    "governance": None,
                }
            )
    if drop_ids:
        nodes = [n for n in nodes if n["id"] not in drop_ids]
    if extra_nodes:
        nodes.extend(extra_nodes)

    tree = {
        "version": 2,
        "name": "omni-soul-tree",
        "roots": ["physical", "mental", "financial", "social"],
        "root_descriptions": {
            "physical": {"description": "Physical", "outcome": "Physical"},
            "mental": {"description": "Mental", "outcome": "Mental"},
            "financial": {"description": "Financial", "outcome": "Financial"},
            "social": {"description": "Social", "outcome": "Social"},
        },
        "nodes": nodes,
    }
    return yaml.safe_dump(tree, sort_keys=False)


def test_review_gate_git_integration_soul_tree_drift_tiers(tmp_path: Path):
    repo = _init_gate_repo(tmp_path)
    st_dir = repo / "atma" / "soul_tree"
    st_dir.mkdir(parents=True)
    base_yaml = _sample_soul_tree_yaml()
    (st_dir / "omni_soul_tree.yaml").write_text(base_yaml, encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml")
    _git(repo, "commit", "-q", "-m", "add base soul tree")

    # 1. Tier 0: 1 rubric refinement -> auto.
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-soul-tree-t0")
    (st_dir / "omni_soul_tree.yaml").write_text(_sample_soul_tree_yaml(edit_desc=True), encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml")
    _git(repo, "commit", "-q", "-m", "refine rubric" + VALID_TRAILERS)
    v0, _ = review_gate.evaluate(repo, "main...HEAD")
    assert v0["domains"] == ["soul-tree"]
    assert v0["soul_tree_drift_tier"] == 0
    assert v0["tier"] == "auto"

    # 2. Tier 1: add 1 leaf + large benchmark expansion (>400 lines, <=1200) -> auto!
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-soul-tree-t1")
    new_leaf = {
        "id": "mental/group-1/gamma",
        "name": "Group 1 Gamma",
        "category": "mental",
        "parent": "mental/group-1",
        "description": "Subtopic gamma under group 1",
        "outcome": "Outcome for 1 gamma",
        "includes": ["Subtopic 1 gamma"],
        "excludes": ["Not 1 gamma"],
        "examples": [f"Subtask 1-gamma-{k}" for k in range(1, 6)],
        "governance": None,
    }
    (st_dir / "omni_soul_tree.yaml").write_text(_sample_soul_tree_yaml(extra_nodes=[new_leaf]), encoding="utf-8")
    bench_dir = repo / "atma" / "api" / "utils" / "classifiers"
    bench_dir.mkdir(parents=True)
    # ~500 lines of benchmark JSON so total diff is between 401 and 1200 lines.
    bench_cases = [{"id": f"c-{i}", "title": f"Task {i}", "split": "dev_cal"} for i in range(100)]
    (bench_dir / "benchmark_real.json").write_text(json.dumps({"cases": bench_cases}, indent=2) + "\n", encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml", "atma/api/utils/classifiers/benchmark_real.json")
    _git(repo, "commit", "-q", "-m", "add leaf and benchmark cases" + VALID_TRAILERS)
    v1, _ = review_gate.evaluate(repo, "main...HEAD")
    assert v1["domains"] == ["soul-tree"]
    assert v1["soul_tree_drift_tier"] == 1
    assert 400 < v1["lines_changed"] <= 1200
    assert v1["tier"] == "auto"
    assert v1["auto_merge_eligible"] is True

    # 3. Tier 2: removing 1 node (small diff) -> human!
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-soul-tree-t2-remove")
    (st_dir / "omni_soul_tree.yaml").write_text(_sample_soul_tree_yaml(drop_ids={"mental/group-4/beta"}), encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml")
    _git(repo, "commit", "-q", "-m", "remove leaf node" + VALID_TRAILERS)
    v2_rem, _ = review_gate.evaluate(repo, "main...HEAD")
    assert v2_rem["domains"] == ["soul-tree"]
    assert v2_rem["soul_tree_drift_tier"] == 2
    assert v2_rem["tier"] == "human"
    assert v2_rem["auto_merge_eligible"] is False

    # 4. Tier 2: adding a new L1 subtree -> human! Also test stdlib fallback directly.
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-soul-tree-t2-l1")
    new_l1 = {
        "id": "mental/brand-new-l1",
        "name": "Brand New L1",
        "category": "mental",
        "parent": None,
        "description": "Brand new L1 domain",
        "outcome": "Brand new L1 outcome",
        "includes": ["Brand new"],
        "excludes": ["Old"],
        "examples": [f"New L1 task {k}" for k in range(1, 6)],
        "governance": None,
    }
    l1_yaml = _sample_soul_tree_yaml(extra_nodes=[new_l1])
    (st_dir / "omni_soul_tree.yaml").write_text(l1_yaml, encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml")
    _git(repo, "commit", "-q", "-m", "add new L1 subtree" + VALID_TRAILERS)
    v2_l1, _ = review_gate.evaluate(repo, "main...HEAD")
    assert v2_l1["soul_tree_drift_tier"] == 2
    assert v2_l1["tier"] == "human"

    # Stdlib fallback parity checks.
    assert review_gate._evaluate_soul_tree_drift_stdlib(base_yaml, _sample_soul_tree_yaml(edit_desc=True))[0] == 0
    assert review_gate._evaluate_soul_tree_drift_stdlib(base_yaml, _sample_soul_tree_yaml(extra_nodes=[new_leaf]))[0] == 1
    assert review_gate._evaluate_soul_tree_drift_stdlib(base_yaml, _sample_soul_tree_yaml(drop_ids={"mental/group-4/beta"}))[0] == 2
    assert review_gate._evaluate_soul_tree_drift_stdlib(base_yaml, l1_yaml)[0] == 2


# ---------------------------------------------------------------------------
# Domain-scoped pre-commit & pre-push hooks
# ---------------------------------------------------------------------------


def _install_mock_atma(repo: Path, log_file: Path, *, fail_cmd: str = "") -> Path:
    atma_bin = repo / "atma" / "bin" / "atma"
    atma_bin.parent.mkdir(parents=True, exist_ok=True)
    # The mock is committed and scanned by hygiene; keep host paths out of its source.
    log_path = os.path.relpath(log_file, atma_bin.parent)
    atma_bin.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "$(dirname "$0")/{log_path}"
if [ -n "{fail_cmd}" ] && [[ "$*" == *"{fail_cmd}"* ]]; then
  echo "mock atma failure: $*" >&2
  exit 1
fi
exit 0
""",
        encoding="utf-8",
    )
    atma_bin.chmod(0o755)
    return atma_bin


def test_pre_commit_validates_soul_tree_yaml_on_any_branch_and_fences_scoped_branch(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path)
    # Copy real soul-tree manifest so domain_ops reads it.
    manifest_dst = repo / ".agents" / "agents" / "soul-tree" / "manifest.yaml"
    manifest_dst.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".agents" / "agents" / "soul-tree" / "manifest.yaml", manifest_dst)
    (repo / "atma" / "soul_tree").mkdir(parents=True)
    (repo / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n", encoding="utf-8")
    _git(repo, "add", ".agents", "atma")
    _git(repo, "commit", "-q", "-m", "seed manifest and tree" + VALID_TRAILERS, env={"OMNI_ALLOW_DIRECT_COMMIT": "1"})

    log_file = tmp_path / "atma_calls.log"
    _install_mock_atma(repo, log_file, fail_cmd="audit --strict")

    # 1. On a NON-soul-tree branch, staging atma/soul_tree/*.yaml STILL runs validate + audit --strict,
    #    while allowing out-of-scope files alongside it (no scope fence).
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-general-work")
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "note.md").write_text("ok\n", encoding="utf-8")
    (repo / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n# edit\n", encoding="utf-8")
    _git(repo, "add", "docs/note.md", "atma/soul_tree/omni_soul_tree.yaml")
    res_fail = _git(repo, "commit", "-m", "edit tree on general branch" + VALID_TRAILERS, check=False)
    assert res_fail.returncode != 0
    assert "mock atma failure: soul-tree audit --strict" in res_fail.stderr
    calls = log_file.read_text(encoding="utf-8").splitlines()
    assert "soul-tree validate" in calls
    assert "soul-tree audit --strict" in calls

    # When validate + audit pass, the general branch commit succeeds even with docs/note.md staged.
    log_file.write_text("", encoding="utf-8")
    _install_mock_atma(repo, log_file, fail_cmd="")
    res_ok = _git(repo, "commit", "-m", "edit tree on general branch" + VALID_TRAILERS, check=False)
    assert res_ok.returncode == 0, res_ok.stderr

    # 2. On a soul-tree branch, an Odin classifier file is rejected by the mutual deny_only fence.
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-soul-tree-curate")
    (repo / "atma" / "api" / "utils" / "classifiers").mkdir(parents=True, exist_ok=True)
    (repo / "atma" / "api" / "utils" / "classifiers" / "flat_fusion.py").write_text("# odin\n", encoding="utf-8")
    _git(repo, "add", "atma/api/utils/classifiers/flat_fusion.py")
    res_fence = _git(repo, "commit", "-m", "odin edit on soul-tree branch" + VALID_TRAILERS, check=False)
    assert res_fence.returncode != 0
    assert "flat_fusion.py" in res_fence.stderr


def test_pre_commit_mutual_fence_and_fail_closed_unknown_scope(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path)
    for dom in ("soul-tree", "odin"):
        dst = repo / ".agents" / "agents" / dom / "manifest.yaml"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / ".agents" / "agents" / dom / "manifest.yaml", dst)
    _git(repo, "add", ".agents")
    _git(repo, "commit", "-q", "-m", "seed manifests" + VALID_TRAILERS, env={"OMNI_ALLOW_DIRECT_COMMIT": "1"})

    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-196-scoped")

    # Unknown or non-fenced OMNI_SCOPE fails closed with clear remediation message.
    (repo / "note.txt").write_text("ok\n", encoding="utf-8")
    _git(repo, "add", "note.txt")
    for bad_scope in ("atma", "platform", "stale-scope"):
        r_bad = _git(repo, "commit", "-m", "bad scope" + VALID_TRAILERS, check=False, env={"OMNI_SCOPE": bad_scope})
        assert r_bad.returncode != 0
        assert f"OMNI_SCOPE='{bad_scope}'" in r_bad.stderr
        assert "soul-tree, odin" in r_bad.stderr
        assert "unset OMNI_SCOPE" in r_bad.stderr

    # OMNI_SCOPE=odin allows classifier .py but blocks atma/soul_tree/**.
    (repo / "atma" / "api" / "utils" / "classifiers").mkdir(parents=True)
    (repo / "atma" / "api" / "utils" / "classifiers" / "router.py").write_text("# ok\n", encoding="utf-8")
    _git(repo, "add", "atma/api/utils/classifiers/router.py")
    r_odin_ok = _git(repo, "commit", "-m", "odin allowed" + VALID_TRAILERS, check=False, env={"OMNI_SCOPE": "odin"})
    assert r_odin_ok.returncode == 0, r_odin_ok.stderr

    (repo / "atma" / "soul_tree").mkdir(parents=True, exist_ok=True)
    (repo / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n", encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml")
    r_odin_bad = _git(repo, "commit", "-m", "odin blocked" + VALID_TRAILERS, check=False, env={"OMNI_SCOPE": "odin"})
    assert r_odin_bad.returncode != 0
    assert "omni_soul_tree.yaml" in r_odin_bad.stderr

    # OMNI_ALLOW_OUT_OF_SCOPE=1 overrides fence for cross-cutting base work.
    r_override = _git(
        repo,
        "commit",
        "-m",
        "override" + VALID_TRAILERS,
        check=False,
        env={"OMNI_SCOPE": "odin", "OMNI_ALLOW_OUT_OF_SCOPE": "1"},
    )
    assert r_override.returncode == 0, r_override.stderr

    # OMNI_SCOPE=soul-tree blocks Odin scripts/atma-* files.
    (repo / "scripts" / "atma-train").write_text("# odin\n", encoding="utf-8")
    _git(repo, "add", "scripts/atma-train")
    r_st_bad = _git(repo, "commit", "-m", "soul-tree blocked" + VALID_TRAILERS, check=False, env={"OMNI_SCOPE": "soul-tree"})
    assert r_st_bad.returncode != 0
    assert "scripts/atma-train" in r_st_bad.stderr


def test_atma_role_docs_state_unfenced_domain_and_not_omni_scope():
    assert domain_ops.get_domain_scope("atma", repo_root=ROOT)["fence_mode"] == "none"
    text = (ROOT / "atma" / "AGENTS.md").read_text(encoding="utf-8")
    assert "domain=atma" in text
    assert "OMNI_SCOPE=atma" not in text
    assert "leave `OMNI_SCOPE` unset" in text


def test_pre_push_runs_soul_tree_expand_check_and_supports_opt_out(tmp_path: Path):
    repo, _ = _setup_hooked_repo(tmp_path, with_remote=True)
    (repo / "atma" / "soul_tree").mkdir(parents=True)
    (repo / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n", encoding="utf-8")
    (repo / "atma" / "api" / "utils" / "classifiers").mkdir(parents=True)
    (repo / "atma" / "api" / "utils" / "classifiers" / "benchmark_real.json").write_text('{"cases": []}\n', encoding="utf-8")
    log_file = tmp_path / "prepush_atma.log"
    _install_mock_atma(repo, log_file, fail_cmd="expand-check")
    _git(repo, "add", "atma")
    _git(repo, "commit", "-q", "-m", "seed soul tree and benchmark" + VALID_TRAILERS, env={"OMNI_ALLOW_DIRECT_COMMIT": "1"})
    _git(repo, "push", "-q", "origin", "main")
    # Seeding must still exercise the real pre-commit validation and strict audit.
    assert log_file.read_text(encoding="utf-8").splitlines() == [
        "soul-tree validate", "soul-tree audit --strict",
    ]

    # 1. Branch touching unrelated file does NOT run expand-check.
    log_file.write_text("", encoding="utf-8")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-unrelated")
    (repo / "unrelated.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "unrelated.txt")
    _git(repo, "commit", "-q", "-m", "unrelated" + VALID_TRAILERS)
    r_unrel = _git(repo, "push", "-u", "origin", "agent/antigravity/omni-54-unrelated", check=False)
    assert r_unrel.returncode == 0, r_unrel.stderr
    assert log_file.read_text(encoding="utf-8").strip() == ""

    # 2. Branch touching benchmark_real.json triggers expand-check and blocks push on failure.
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "agent/antigravity/omni-54-bench")
    (repo / "atma" / "api" / "utils" / "classifiers" / "benchmark_real.json").write_text('{"cases": [{"id": "c1"}]}\n', encoding="utf-8")
    _git(repo, "add", "atma/api/utils/classifiers/benchmark_real.json")
    _git(repo, "commit", "-q", "-m", "update benchmark" + VALID_TRAILERS)
    r_fail = _git(repo, "push", "-u", "origin", "agent/antigravity/omni-54-bench", check=False)
    assert r_fail.returncode != 0
    assert "soul-tree expand-check --against latest" in log_file.read_text(encoding="utf-8")

    # 3. OMNI_SKIP_DOMAIN_PREPUSH=1 opts out cleanly.
    r_skip = _git(
        repo,
        "push",
        "-u",
        "origin",
        "agent/antigravity/omni-54-bench",
        check=False,
        env={"OMNI_SKIP_DOMAIN_PREPUSH": "1"},
    )
    assert r_skip.returncode == 0, r_skip.stderr

    # 4. When expand-check passes, push succeeds without opt-out.
    _install_mock_atma(repo, log_file, fail_cmd="")
    log_file.write_text("", encoding="utf-8")
    (repo / "atma" / "soul_tree" / "omni_soul_tree.yaml").write_text("version: 2\nnodes: []\n# ok\n", encoding="utf-8")
    _git(repo, "add", "atma/soul_tree/omni_soul_tree.yaml")
    _git(repo, "commit", "-q", "-m", "update tree" + VALID_TRAILERS)
    r_pass = _git(repo, "push", "origin", "agent/antigravity/omni-54-bench", check=False)
    assert r_pass.returncode == 0, r_pass.stderr
    assert "soul-tree expand-check --against latest" in log_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# .github/workflows/soul-tree-ci.yml & omni-sdlc/repos.example.yaml
# ---------------------------------------------------------------------------


def test_soul_tree_ci_workflow_and_repos_example(tmp_path: Path):
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "soul-tree-ci.yml").read_text(encoding="utf-8"))
    # PyYAML 1.1 loads top-level `on:` as boolean True.
    triggers = wf.get("on") or wf.get(True)
    assert "pull_request" in triggers
    assert "push" in triggers
    # Every pull request and every push to main, not only Soul Tree paths.
    pull_request = triggers["pull_request"]
    assert pull_request in (None, {}) or "paths" not in pull_request
    assert triggers["push"]["branches"] == ["main"]
    assert "paths" not in triggers["push"]

    job = wf["jobs"]["soul-tree-gate"]
    assert "services" not in job  # Postgres-free fast CI
    step_runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert "soul-tree validate --json" in step_runs
    assert "soul-tree audit --strict --json" in step_runs
    assert "soul-tree drift --against latest --json" in step_runs
    assert "soul-tree expand-check --against latest --json" in step_runs
    assert "scripts/domain_ops.py fence --domain soul-tree" in step_runs
    assert "test_soul_tree_cli.py" in step_runs
    assert "test_soul_tree_agent_and_drift.py" in step_runs
    assert "test_soul_tree_probe.py" in step_runs
    assert "GITHUB_STEP_SUMMARY" in step_runs

    # Verify the drift summary Python snippet runs cleanly under system python3 (3.9+).
    snippet = step_runs.split("python3 -c '", 1)[1].rsplit("' \"$drift_json\"", 1)[0]
    sample_drift = json.dumps(
        {
            "tier": 1,
            "tier_label": "Tier 1: Fast Prototype & Platt Calibration Refresh",
            "action": "prototype_refresh",
            "reasons": ["2 node(s) added (threshold >= 1)"],
            "diff": {
                "baseline_tag": "wave1-stem",
                "current_tag": "working-tree",
                "baseline_node_count": 137,
                "current_node_count": 139,
                "added": ["a", "b"],
                "removed": [],
                "moved_or_renamed": [],
                "rubric_edited": [],
                "new_l1_subtrees": [],
                "structural_churn_pct": 1.46,
                "structural_churn_count": 2,
                "content_churn_pct": 1.46,
                "content_churn_count": 2,
            },
        }
    )
    summary_file = tmp_path / "drift_summary.md"
    py = shutil.which("python3") or sys.executable
    res = subprocess.run(
        [py, "-c", snippet, sample_drift],
        capture_output=True,
        text=True,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary_file)},
    )
    assert res.returncode == 0, res.stderr
    written = summary_file.read_text(encoding="utf-8")
    assert "Soul Tree Drift: Tier `1`" in written
    assert "prototype_refresh" in written

    # Verify repos.example.yaml parses cleanly and declares domain_gates.
    repos_cfg = yaml.safe_load((ROOT / "omni-sdlc" / "repos.example.yaml").read_text(encoding="utf-8"))
    omni_gates = repos_cfg["repos"]["omni"].get("domain_gates")
    assert isinstance(omni_gates, dict)
    assert "atma/soul_tree/**" in omni_gates
    assert "soul-tree expand-check" in omni_gates["atma/soul_tree/**"]


def test_review_gate_treats_single_to_sharded_conversion_as_tier_0(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    st_dir = repo / "atma" / "soul_tree"
    st_dir.mkdir(parents=True)
    node_yaml = (
        "version: 2\n"
        "name: test-tree\n"
        "roots:\n"
        "  - mental\n"
        "nodes:\n"
        "  - id: mental/alpha\n"
        "    name: Alpha\n"
        "    category: mental\n"
        "    parent: null\n"
        "    description: Alpha node.\n"
        "    outcome: Learn alpha.\n"
        "    includes:\n"
        "      - alpha\n"
        "    excludes:\n"
        "      - beta\n"
        "    examples:\n"
        "      - one\n"
        "    governance: null\n"
    )
    (st_dir / "omni_soul_tree.yaml").write_text(node_yaml, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base single file")

    (st_dir / "tree" / "mental").mkdir(parents=True)
    (st_dir / "tree" / "mental" / "alpha.yaml").write_text(
        "nodes:\n"
        "  - id: mental/alpha\n"
        "    name: Alpha\n"
        "    category: mental\n"
        "    parent: null\n"
        "    description: Alpha node.\n"
        "    outcome: Learn alpha.\n"
        "    includes:\n"
        "      - alpha\n"
        "    excludes:\n"
        "      - beta\n"
        "    examples:\n"
        "      - one\n"
        "    governance: null\n",
        encoding="utf-8",
    )
    (st_dir / "omni_soul_tree.yaml").write_text(
        "version: 2\n"
        "name: test-tree\n"
        "roots:\n"
        "  - mental\n"
        "shards:\n"
        "  - tree/mental/alpha.yaml\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "shard tree")

    tier, reasons = review_gate.compute_soul_tree_drift(
        repo,
        "HEAD~1..HEAD",
        ["atma/soul_tree/omni_soul_tree.yaml", "atma/soul_tree/tree/mental/alpha.yaml"],
    )
    assert tier == 0, f"Expected Tier 0 for lossless sharding, got tier={tier}, reasons={reasons}"

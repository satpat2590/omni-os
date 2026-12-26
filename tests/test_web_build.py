"""Update and deploy rebuild web/dist when web sources or the lockfile changed."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import local  # noqa: E402
import web_build  # noqa: E402

FIXED = {
    "GIT_AUTHOR_DATE": "2026-12-01T12:00:00Z",
    "GIT_COMMITTER_DATE": "2026-12-01T12:00:00Z",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.test",
}
SHA = "0123456789abcdef0123" * 2


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env={**os.environ, **FIXED})


def head(root):
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def make_repo(tmp_path):
    root = tmp_path / "repo"
    web = root / "web"
    web.mkdir(parents=True)
    (web / "package.json").write_text("{}\n")
    (web / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
    (web / "index.html").write_text("<!doctype html><head></head><body></body>\n")
    (root / "VERSION").write_text("1.2.3\n")
    (root / "README").write_text("readme\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def npm_that_writes(log, *, code=0):
    def runner(argv, *, cwd, env):
        log.append((argv[1:], env.get("OMNI_WEB_BUILD")))
        if code != 0:
            return subprocess.CompletedProcess(argv, code)
        if argv[1] == "run":
            out = Path(argv[argv.index("--outDir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / "index.html").write_text("<!doctype html><head></head><body>built</body>\n")
            (out / "assets").mkdir()
            (out / "assets" / "app.js").write_text("ok\n")
        return subprocess.CompletedProcess(argv, 0)

    return runner


def test_stamp_round_trip_and_replace():
    html = "<!doctype html><head><title>Atma</title></head><body></body>\n"
    stamped = web_build.stamp_index(html, SHA)
    assert f'<meta name="omni-build" content="{SHA}" />' in stamped
    assert web_build.read_build_id(_dir_with(stamped)) == SHA
    again = web_build.stamp_index(stamped, "a" * 40)
    assert again.count("omni-build") == 1
    assert web_build.read_build_id(_dir_with(again)) == "a" * 40
    bare = web_build.stamp_index("{}\n", SHA)
    assert web_build.read_build_id(_dir_with(bare)) == SHA


def _dir_with(html):
    import tempfile
    path = Path(tempfile.mkdtemp())
    (path / "index.html").write_text(html)
    return path


def test_rebuilds_when_web_changes_and_skips_when_it_does_not(tmp_path):
    root = make_repo(tmp_path)
    log = []
    summary = web_build.update_web(root, npm="npm", runner=npm_that_writes(log))
    sha = head(root)
    assert summary == f"rebuilt web/dist at {sha}"
    assert [step for step, _ in log] == [["ci", "--no-audit", "--no-fund"], ["run", "build", "--", "--outDir", str(root / "web" / ".dist-staging"), "--emptyOutDir"]]
    assert all(env == sha for _, env in log)
    index = (root / "web" / "dist" / "index.html").read_text()
    assert f'content="{sha}"' in index and "built" in index
    assert json.loads((root / "web" / "dist" / "build.json").read_text()) == {
        "commit": sha,
        "release": "1.2.3",
    }
    assert (root / "web" / "dist" / "assets" / "app.js").read_text() == "ok\n"
    assert not (root / "web" / ".dist-staging").exists()
    status = web_build.bundle_status(root, root / "web" / "dist")
    assert status.web_stale is False and status.web_build == sha and status.commit == sha

    skipped = web_build.update_web(root, npm="npm", runner=npm_that_writes(log))
    assert skipped.startswith("web/dist is current") and len(log) == 2

    (root / "README").write_text("only the readme\n")
    git(root, "add", "README")
    git(root, "commit", "-q", "-m", "readme")
    skipped = web_build.update_web(root, npm="npm", runner=npm_that_writes(log))
    assert "unchanged" in skipped and len(log) == 2
    assert web_build.bundle_status(root, root / "web" / "dist").web_stale is False

    (root / "web" / "package-lock.json").write_text('{"lockfileVersion": 3, "name": "next"}\n')
    git(root, "add", "web/package-lock.json")
    git(root, "commit", "-q", "-m", "lock")
    summary = web_build.update_web(root, npm="npm", runner=npm_that_writes(log))
    new = head(root)
    assert summary == f"rebuilt web/dist at {new}" and new != sha
    assert web_build.read_build_id(root / "web" / "dist") == new

    (root / "web" / "src").mkdir()
    (root / "web" / "src" / "app.ts").write_text("export {}\n")
    before = len(log)
    web_build.update_web(root, npm="npm", runner=npm_that_writes(log))
    assert len(log) == before + 2


def test_a_failed_build_leaves_the_previous_bundle(tmp_path):
    root = make_repo(tmp_path)
    log = []
    web_build.update_web(root, npm="npm", runner=npm_that_writes(log))
    previous = (root / "web" / "dist" / "index.html").read_text()
    with pytest.raises(web_build.WebBuildFailed, match="left in place"):
        web_build.update_web(root, npm="npm", runner=npm_that_writes([], code=1), force=True)
    assert (root / "web" / "dist" / "index.html").read_text() == previous
    assert not (root / "web" / ".dist-staging").exists()
    assert web_build.stale_warning(web_build.bundle_status(root, root / "web" / "dist")) is None


def test_force_rebuilds_a_current_bundle(tmp_path):
    root = make_repo(tmp_path)
    log = []
    runner = npm_that_writes(log)
    web_build.update_web(root, npm="npm", runner=runner)
    web_build.update_web(root, npm="npm", runner=runner, force=True)
    assert len(log) == 4


def test_missing_npm_or_git_refuses_to_publish(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    monkeypatch.setattr(web_build.shutil, "which", lambda name: None)
    with pytest.raises(web_build.WebBuildFailed, match="Node 22"):
        web_build.update_web(root)
    bare = tmp_path / "not-a-repo"
    (bare / "web").mkdir(parents=True)
    (bare / "web" / "package.json").write_text("{}\n")
    (bare / "web" / "package-lock.json").write_text("{}\n")
    with pytest.raises(web_build.WebBuildFailed, match="no git HEAD"):
        web_build.update_web(bare, npm="npm", runner=npm_that_writes([]))


def test_unstamped_bundle_is_stale_and_an_absent_one_is_not(tmp_path):
    root = make_repo(tmp_path)
    assert web_build.bundle_status(root, None).web_stale is False
    dist = root / "web" / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>old</title>\n")
    status = web_build.bundle_status(root, dist)
    assert status.web_build is None and status.web_stale is True
    assert "no build id" in web_build.stale_warning(status)


def test_install_update_does_not_run_the_installer(monkeypatch):
    monkeypatch.setattr(local, "preflight", lambda: (_ for _ in ()).throw(AssertionError("preflight")))
    seen = {}

    def fake_main(argv=None):
        seen["argv"] = list(argv or [])

    monkeypatch.setattr(web_build, "main", fake_main)
    assert local.main(["update", "--force"]) is None
    assert seen["argv"] == ["--force"]


def test_first_install_does_not_build_the_web_app(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    root.mkdir()
    steps = local.plan_install(
        "omni",
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=local.runtime_env(state),
        platform_name="linux",
        runner=lambda *args, **kwargs: None,
        status_runner=lambda *args, **kwargs: None,
    )
    assert all("web" not in step.name for step in steps)

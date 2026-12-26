"""./install.sh build: release bundles from the committed tree (scripts/release.py)."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release  # noqa: E402

FIXED = {"GIT_AUTHOR_DATE": "2026-12-01T12:00:00Z", "GIT_COMMITTER_DATE": "2026-12-01T12:00:00Z",
         "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}


def sh(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, env={**os.environ, **FIXED})


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "core/pyproject.toml").write_text('[project]\nname = "omni-core"\nversion = "1.2.3"\n')
    (root / "install.sh").write_text("#!/bin/sh\necho hi\n")
    (root / "install.sh").chmod(0o755)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text("on: push\n")
    (root / "web").mkdir()
    (root / "web/package.json").write_text("{}\n")
    (root / ".gitignore").write_text(".omni-local/\n")
    (root / ".omni-local").mkdir()
    (root / ".omni-local/secret.env").write_text("KEY=never-ship\n")
    sh("git", "init", "-q", "-b", "main", cwd=root)
    sh("git", "add", "-A", cwd=root)
    sh("git", "commit", "-q", "-m", "init", cwd=root)
    return root


def members(bundle):
    with tarfile.open(bundle) as tar:
        return {m.name: m for m in tar.getmembers()}, {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def test_a_bundle_is_the_commit_plus_a_manifest(repo, tmp_path):
    (tarball, zipped), sums = release.build(tmp_path / "out", root=repo, skip_web=True)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    prefix = f"omni-os-1.2.3+{commit[:7]}"
    assert tarball.name == prefix + ".tar.gz" and zipped.name == prefix + ".zip"
    info, data = members(tarball)
    assert set(data) == {f"{prefix}/{p}" for p in ("core/pyproject.toml", "install.sh", "web/package.json",
                                                   ".gitignore", "MANIFEST.json")}
    assert not any(".github" in name or ".omni-local" in name for name in data)
    assert info[f"{prefix}/install.sh"].mode == 0o755 and info[f"{prefix}/.gitignore"].mode == 0o644
    assert {m.uid for m in info.values()} == {0} and {m.mtime for m in info.values()} == {1796126400}
    manifest = json.loads(data[f"{prefix}/MANIFEST.json"])
    assert manifest["version"] == "1.2.3+" + commit[:7] and manifest["commit"] == commit
    assert manifest["committed_at"] == "2026-12-01T12:00:00Z" and manifest["web"] is False
    assert manifest["files"]["install.sh"] == hashlib.sha256(b"#!/bin/sh\necho hi\n").hexdigest()
    assert "postgresql" in manifest["requirements"]
    with zipfile.ZipFile(zipped) as archive:
        assert sorted(archive.namelist()) == sorted(data)
        assert (archive.getinfo(f"{prefix}/install.sh").external_attr >> 16) & 0o777 == 0o755
        assert archive.read(f"{prefix}/MANIFEST.json") == data[f"{prefix}/MANIFEST.json"]
    lines = sums.read_text().splitlines()
    assert lines == [f"{hashlib.sha256(b.read_bytes()).hexdigest()}  {b.name}" for b in (tarball, zipped)]


def test_two_builds_of_one_commit_are_identical(repo, tmp_path):
    first, _ = release.build(tmp_path / "a", root=repo, skip_web=True)
    second, _ = release.build(tmp_path / "b", root=repo, skip_web=True)
    assert [p.read_bytes() for p in first] == [p.read_bytes() for p in second]


def test_uncommitted_edits_are_refused_or_left_out(repo, tmp_path):
    (repo / "install.sh").write_text("#!/bin/sh\necho edited\n")
    with pytest.raises(SystemExit, match="Commit or stash"):
        release.build(tmp_path / "out", root=repo, skip_web=True)
    (tarball, _), _ = release.build(tmp_path / "out", root=repo, skip_web=True, allow_dirty=True)
    _, data = members(tarball)
    assert b"edited" not in next(v for k, v in data.items() if k.endswith("/install.sh"))
    (repo / "notes.txt").write_text("untracked files never count")
    sh("git", "checkout", "--", "install.sh", cwd=repo)
    release.build(tmp_path / "out", root=repo, skip_web=True)


def test_symlinks_are_refused(repo, tmp_path):
    (repo / "link").symlink_to("install.sh")
    sh("git", "add", "link", cwd=repo)
    sh("git", "commit", "-q", "-m", "link", cwd=repo)
    with pytest.raises(SystemExit, match="symlink"):
        release.build(tmp_path / "out", root=repo, skip_web=True)


@pytest.mark.skipif(os.name == "nt", reason="the fake npm is a shell script")
def test_the_app_is_built_from_the_committed_sources(repo, tmp_path):
    (repo / "VERSION").write_text("9.9.9\n")
    sh("git", "add", "VERSION", cwd=repo)
    sh("git", "commit", "-q", "-m", "version", cwd=repo)
    npm = tmp_path / "npm"
    npm.write_text('#!/bin/sh\necho "$@" >> "$NPM_LOG"\n'
                   'if [ "$1" = run ]; then mkdir -p dist/assets && cat package.json > dist/index.html '
                   '&& echo js > dist/assets/app.js; fi\n')
    npm.chmod(0o755)
    (repo / "web/package.json").write_text('{"edited": true}\n')   # uncommitted: must not reach the build
    os.environ["NPM_LOG"] = str(tmp_path / "npm.log")
    try:
        (tarball, _), _ = release.build(tmp_path / "out", root=repo, allow_dirty=True, npm=str(npm))
        first_log = (tmp_path / "npm.log").read_text().splitlines()
        again, _ = release.build(tmp_path / "out2", root=repo, allow_dirty=True, npm=str(npm))
    finally:
        del os.environ["NPM_LOG"]
    assert first_log == ["ci --no-audit --no-fund", "run build"]
    _, data = members(tarball)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    index = next(v for k, v in data.items() if k.endswith("/web/dist/index.html"))
    assert b'"edited"' not in index and index.startswith(b"{}\n")
    assert f'name="omni-build" content="{commit}"'.encode() in index
    build_meta = json.loads(next(v for k, v in data.items() if k.endswith("/web/dist/build.json")))
    assert build_meta == {"commit": commit, "release": "9.9.9"}
    manifest = json.loads(next(v for k, v in data.items() if k.endswith("/MANIFEST.json")))
    assert manifest["version"] == f"9.9.9+{commit[:7]}"
    assert manifest["web"] is True and "web/dist/assets/app.js" in manifest["files"]
    assert manifest["files"]["web/dist/build.json"]
    assert again[0].read_bytes() == tarball.read_bytes()


def test_a_failed_web_build_writes_no_bundle(repo, tmp_path):
    npm = tmp_path / "npm"
    npm.write_text("#!/bin/sh\nexit 1\n")
    npm.chmod(0o755)
    with pytest.raises(SystemExit, match="web build failed"):
        release.build(tmp_path / "out", root=repo, npm=str(npm))
    assert not (tmp_path / "out").exists()


def test_no_npm_says_what_to_do(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="--skip-web"):
        release.build(tmp_path / "out", root=repo)

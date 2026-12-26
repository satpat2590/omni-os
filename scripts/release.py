"""Build a versioned, checksummed Omni OS release bundle from the committed tree.

    ./install.sh build [--out DIR] [--skip-web] [--allow-dirty]

The bundle is `git archive HEAD`, so ignored state, local installs and secrets can never ship,
plus web/dist built from that same commit. It is byte-reproducible: two builds of one commit
hash the same. Unpack it anywhere and run ./install.sh inside it.

Runs on the system python3 (3.9+), with no third-party packages.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

from install_profile import PROFILES
from web_build import WebBuildFailed, stamp_dist

ROOT = Path(__file__).resolve().parents[1]
NAME = "omni-os"
# Agent and CI tooling: useful in a development checkout, not in an installation.
EXCLUDE = (".github/", ".claude/", ".agents/")
REQUIREMENTS = {
    "python": "3.12, installed by uv",
    "uv": "any recent release",
    "postgresql": "16 or later, with server tools (initdb, pg_ctl)",
    "node": "only to build web/ from source; the bundle ships it built",
}


def git(*args, root=ROOT, text=True):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=text).stdout


def version(root=ROOT):
    """The release number: VERSION at the repo root (bumped on every UAT rebuild), else core's."""
    pinned = root / "VERSION"
    if pinned.is_file() and pinned.read_text().strip():
        return pinned.read_text().strip()
    match = re.search(r'^version\s*=\s*"([^"]+)"', (root / "core/pyproject.toml").read_text(), re.M)
    if not match:
        raise SystemExit("core/pyproject.toml has no version")
    return match.group(1)


def dirty(root=ROOT):
    """Tracked files changed since HEAD. Untracked files are never bundled, so they don't count."""
    return git("status", "--porcelain", "--untracked-files=no", root=root).strip()


def committed(root=ROOT):
    """The committed tree as {path: (mode, bytes)}, minus EXCLUDE."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", "HEAD", root=root, text=False))) as tar:
        for member in tar.getmembers():
            if member.isdir() or member.name == "pax_global_header" or member.name.startswith(EXCLUDE):
                continue
            if not member.isfile():
                raise SystemExit(f"{member.name}: only regular files can be bundled (a symlink won't unzip on Windows)")
            files[member.name] = (0o755 if member.mode & 0o111 else 0o644, tar.extractfile(member).read())
    return files


def build_web(files, npm, commit, release=None):
    """Build web/ from the committed sources, so the bundle's app matches its commit.

    The built app is stamped with ``commit`` and ``release``. A failed npm exits before any
    bundle is written, so a release cannot ship a missing or unstamped app.
    """
    release = release or version()
    env = {**os.environ, "OMNI_WEB_BUILD": commit, "OMNI_VERSION": release}
    with tempfile.TemporaryDirectory(prefix="omni-web-") as tmp:
        for path, (mode, data) in files.items():
            if path.startswith("web/"):
                target = Path(tmp, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        web = Path(tmp, "web")
        for args in (["ci", "--no-audit", "--no-fund"], ["run", "build"]):
            result = subprocess.run([npm, *args], cwd=web, env=env)
            if result.returncode != 0:
                raise WebBuildFailed(
                    "web build failed. Refusing to publish a release bundle without an app "
                    "stamped for this commit."
                )
        dist = web / "dist"
        stamp_dist(dist, commit, release)
        return {"web/dist/" + p.relative_to(dist).as_posix(): (0o644, p.read_bytes())
                for p in sorted(dist.rglob("*")) if p.is_file()}


def manifest(files, *, release, commit, committed_at, web):
    return {
        "name": NAME,
        "version": release,
        "commit": commit,
        "committed_at": committed_at,
        "web": web,
        "profiles": list(PROFILES),
        "requirements": REQUIREMENTS,
        "files": {path: hashlib.sha256(data).hexdigest() for path, (_, data) in sorted(files.items())},
    }


def write_tar(path, prefix, files, mtime):
    raw = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tar:
            for name, (mode, data) in sorted(files.items()):
                info = tarfile.TarInfo(f"{prefix}/{name}")
                info.size, info.mode, info.mtime = len(data), mode, mtime
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tar.addfile(info, io.BytesIO(data))
    path.write_bytes(raw.getvalue())


def write_zip(path, prefix, files, mtime):
    stamp = time.gmtime(max(mtime, 315532800))[:6]   # zip dates start in 1980
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, (mode, data) in sorted(files.items()):
            info = zipfile.ZipInfo(f"{prefix}/{name}", date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100000 | mode) << 16
            info.create_system = 3   # unix, so the mode bits are honoured where they mean something
            archive.writestr(info, data)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(out, *, root=ROOT, skip_web=False, allow_dirty=False, npm=None):
    changed = dirty(root)
    if changed and not allow_dirty:
        raise SystemExit("Commit or stash your changes first: the bundle is built from HEAD, so uncommitted "
                         "edits would not be in it. --allow-dirty builds HEAD anyway.\n" + changed)
    commit = git("rev-parse", "HEAD", root=root).strip()
    mtime = int(git("log", "-1", "--format=%ct", "HEAD", root=root).strip())
    bundled_release = version(root)
    release = f"{bundled_release}+{commit[:7]}"
    files = committed(root)
    web = not skip_web
    if web:
        npm = npm or shutil.which("npm")
        if not npm:
            raise SystemExit("Building the app needs Node 22+ and npm. Install them, or pass --skip-web to "
                             "bundle without the app.")
        try:
            files.update(build_web(files, npm, commit, release=bundled_release))
        except WebBuildFailed as exc:
            raise SystemExit(str(exc)) from exc
    committed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))
    files["MANIFEST.json"] = (0o644, (json.dumps(manifest(files, release=release, commit=commit,
                                                          committed_at=committed_at, web=web),
                                                 indent=2, sort_keys=True) + "\n").encode())
    out.mkdir(parents=True, exist_ok=True)
    prefix = f"{NAME}-{release}"
    bundles = [out / f"{prefix}.tar.gz", out / f"{prefix}.zip"]
    write_tar(bundles[0], prefix, files, mtime)
    write_zip(bundles[1], prefix, files, mtime)
    sums = out / f"{prefix}.SHA256SUMS"
    sums.write_text("".join(f"{sha256(b)}  {b.name}\n" for b in bundles))
    return bundles, sums


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="where to write the bundles (default dist/)")
    parser.add_argument("--skip-web", action="store_true", help="bundle without building the app in web/")
    parser.add_argument("--allow-dirty", action="store_true", help="build HEAD even with uncommitted changes")
    args = parser.parse_args(argv)
    bundles, sums = build(args.out, skip_web=args.skip_web, allow_dirty=args.allow_dirty)
    for path in (*bundles, sums):
        print(path)


if __name__ == "__main__":
    main()

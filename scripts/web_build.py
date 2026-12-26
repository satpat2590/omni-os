"""Rebuild the Atma app in ``web/dist`` for an update or a deploy.

    ./install.sh update [--force]
    omni deploy [--force]

The bridge serves ``web/dist`` straight from disk. A ``git pull`` does not refresh it, because
the build is gitignored. This rebuilds it when anything under ``web/`` changed since the build
that is stamped into ``web/dist/index.html`` — sources or ``web/package-lock.json`` — including
uncommitted edits. ``--force`` rebuilds anyway.

A failed ``npm ci`` or web build exits non-zero and leaves the previous ``web/dist`` in place.
Do not restart the bridge after that: it would keep serving the old bundle.

The stamp is the git SHA and release the bundle was built from (``<meta name="omni-build">``,
and the ``commit`` and ``release`` fields in ``web/dist/build.json``). ``GET /.well-known/atma``
reports that SHA as ``web_build`` and the checkout HEAD as ``commit``. ``web_stale`` is true
when this checkout's ``web/`` no longer matches the stamp.

Runs on the system python3, with no third-party packages.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SHA = re.compile(r"[0-9a-f]{40}")
_META = re.compile(
    r'<meta\s+name="omni-build"\s+content="([0-9a-fA-F]{40})"',
    re.IGNORECASE,
)
_META_TAG = re.compile(
    r'<meta\s+name="omni-build"\s+content="[0-9a-fA-F]{40}"\s*/?>',
    re.IGNORECASE,
)
# Untracked paths that are build output, not sources. A lockfile is not in this list.
_UNTRACKED_SKIP = ("web/dist/", "web/node_modules/", "web/.dist-")


class WebBuildFailed(Exception):
    """The app was not rebuilt. The previous ``web/dist``, if any, is still in place."""


@dataclass(frozen=True)
class BundleStatus:
    """What a served bundle claims, and whether ``web/`` has moved on from that claim."""

    commit: str | None
    web_build: str | None
    web_stale: bool | None


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def head_commit(root: Path) -> str | None:
    """Full git SHA of ``HEAD``, or None when this checkout is not a git worktree."""
    proc = _git(root, "rev-parse", "HEAD")
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip().lower()
    return sha if _SHA.fullmatch(sha) else None


def read_build_id(dist: Path | None) -> str | None:
    """The SHA stamped into ``dist/index.html``, or None when the bundle has no stamp."""
    if dist is None:
        return None
    index = dist / "index.html"
    if not index.is_file():
        return None
    try:
        text = index.read_text(encoding="utf-8")
    except OSError:
        return None
    match = _META.search(text)
    return match.group(1).lower() if match else None


def stamp_index(html: str, commit: str) -> str:
    """Put ``commit`` in ``html`` as ``<meta name="omni-build">``. ``commit`` is a full SHA."""
    if not _SHA.fullmatch(commit):
        raise WebBuildFailed(f"refusing to stamp web/dist with a build id that is not a git SHA: {commit!r}")
    meta = f'<meta name="omni-build" content="{commit}" />'
    if _META_TAG.search(html):
        return _META_TAG.sub(meta, html, count=1)
    if "</head>" in html:
        return re.sub(r"[ \t]*</head>", f"    {meta}\n  </head>", html, count=1)
    suffix = "" if html.endswith("\n") else "\n"
    return f"{html}{suffix}{meta}\n"


def stamp_dist(dist: Path, commit: str, release: str | None = None) -> None:
    """Write the build id and release into ``dist/index.html`` and ``dist/build.json``."""
    index = dist / "index.html"
    if not index.is_file():
        raise WebBuildFailed(
            "web build failed: it produced no index.html. Refusing to publish a bundle."
        )
    index.write_text(stamp_index(index.read_text(encoding="utf-8"), commit), encoding="utf-8")
    (dist / "build.json").write_text(
        json.dumps({"commit": commit, "release": release}) + "\n", encoding="utf-8"
    )


def _release(root: Path) -> str | None:
    """The release this checkout's ``VERSION`` names, or None when it has no release file."""
    try:
        value = (root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def _same_web_tree(root: Path, *revs: str) -> bool | None:
    """True when ``web/`` matches across ``revs``, False when it does not, None when git cannot say."""
    proc = _git(root, "diff", "--quiet", *revs, "--", "web")
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def _untracked_web_sources(root: Path) -> bool:
    proc = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", "web")
    if proc.returncode != 0:
        return True
    for path in proc.stdout.split("\0"):
        if path and not path.startswith(_UNTRACKED_SKIP):
            return True
    return False


def sources_changed(root: Path, built: str, head: str) -> bool:
    """True when ``web/`` (sources or the lockfile) differs from the tree ``built`` was made from.

    A difference between ``built`` and ``head`` counts, and so does anything in the worktree
    that is not committed yet. Unknown git state counts as changed, so the build runs.
    """
    if built != head and _same_web_tree(root, built, head) is not True:
        return True
    if _same_web_tree(root, "HEAD") is not True:
        return True
    return _untracked_web_sources(root)


def bundle_status(root: Path, dist: Path | None) -> BundleStatus:
    """``web_stale`` is False when nothing is served or the served bundle matches ``web/``.

    It is True when a bundle is served that was not built from this checkout's ``web/`` tree.
    It is None when a bundle is served and this checkout has no git HEAD to compare.
    """
    commit = head_commit(root)
    built = read_build_id(dist)
    if dist is None:
        stale = False
    elif commit is None:
        stale = None
    elif built is None:
        stale = True
    else:
        stale = sources_changed(root, built, commit)
    return BundleStatus(commit, built, stale)


def stale_warning(status: BundleStatus) -> str | None:
    """A one-line warning when the served bundle does not match ``web/``, else None."""
    if status.web_stale is not True:
        return None
    if status.web_build:
        return (
            f"web/dist is stale (built at {status.web_build}). "
            "Run ./install.sh update. A failed build leaves this bundle in place."
        )
    return "web/dist has no build id. Run ./install.sh update so a stale bundle cannot hide."


def _run(argv: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, env=env, check=False)


def _npm(web: Path, npm: str, out_dir: Path, commit: str, runner) -> None:
    env = os.environ.copy()
    env["OMNI_WEB_BUILD"] = commit
    steps = (
        ([npm, "ci", "--no-audit", "--no-fund"], "npm ci"),
        ([npm, "run", "build", "--", "--outDir", str(out_dir), "--emptyOutDir"], "web build"),
    )
    for argv, name in steps:
        result = runner(argv, cwd=web, env=env)
        if result.returncode != 0:
            raise WebBuildFailed(
                f"{name} failed in web/. Refusing to publish a bundle. "
                "The previous web/dist was left in place, so restarting the bridge would "
                "keep serving the old one. Deploy is not done."
            )


def _publish(web: Path, staging: Path) -> None:
    dest = web / "dist"
    backup = web / ".dist-previous"
    if backup.exists():
        shutil.rmtree(backup)
    if dest.exists():
        dest.rename(backup)
    try:
        staging.rename(dest)
    except OSError:
        if backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def update_web(root: Path, *, force: bool = False, npm: str | None = None, runner=None) -> str:
    """Rebuild ``web/dist`` when ``web/`` changed. Return a one-line summary.

    Raises ``WebBuildFailed`` without replacing an existing ``web/dist`` when the build fails
    or the checkout cannot be stamped.
    """
    root = Path(root)
    web = root / "web"
    if not (web / "package.json").is_file():
        raise WebBuildFailed(f"No web app at {web}.")
    if not (web / "package-lock.json").is_file():
        raise WebBuildFailed(
            "web/package-lock.json is missing, so the app cannot be rebuilt. "
            "Refusing to update web/dist."
        )
    head = head_commit(root)
    if head is None:
        raise WebBuildFailed(
            "This checkout has no git HEAD, so the app cannot be stamped with a build id. "
            "Refusing to update web/dist."
        )
    dist = web / "dist"
    served = dist if (dist / "index.html").is_file() else None
    status = bundle_status(root, served)
    if not force and status.web_build and status.web_stale is False:
        return (
            f"web/dist is current at {status.web_build}; "
            "web sources and the lockfile are unchanged"
        )
    npm = npm or shutil.which("npm")
    if not npm:
        raise WebBuildFailed(
            "Building the app needs Node 22+ and npm. The previous web/dist was left in place."
        )
    runner = runner or _run
    staging = web / ".dist-staging"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        _npm(web, npm, staging, head, runner)
        stamp_dist(staging, head, _release(root))
        _publish(web, staging)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return f"rebuilt web/dist at {head}"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout to rebuild (default: this repository)")
    parser.add_argument("--force", action="store_true", help="rebuild even when web sources and the lockfile are unchanged")
    args = parser.parse_args(argv)
    try:
        print(update_web(args.root, force=args.force))
    except WebBuildFailed as exc:
        print(f"omni: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()

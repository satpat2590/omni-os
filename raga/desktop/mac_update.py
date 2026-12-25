"""Publish a verified local Tauri build without replacing the installed app directory."""

import ctypes
import fcntl
import json
import os
import re
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

NAME = "Raga.app"
IDENTIFIER = "org.omnios.raga"
RENAME_SWAP = 2
RENAME_EXCL = 4


def destination():
    override = os.environ.get("RAGA_APPLICATIONS_DIR")
    if override:
        return Path(override).expanduser().resolve() / NAME
    shared = Path("/Applications") / NAME
    local = Path.home() / "Applications" / NAME
    if os.path.lexists(shared) and os.path.lexists(local):
        raise ValueError("Two Raga installations found. Keep just one before updating.")
    return local if os.path.lexists(local) else shared


def verify(app):
    if app.is_symlink() or (app / "Contents").is_symlink():
        raise ValueError(f"Refusing a linked app or Contents directory at {app}")
    with (app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info.get("CFBundleIdentifier") != IDENTIFIER or info.get("CFBundleExecutable") != "raga":
        raise ValueError(f"Unexpected application at {app}")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)


def rename(source, target, flags):
    # Darwin atomically exchanges non-empty directories on the same filesystem.
    fn = ctypes.CDLL(None, use_errno=True).renamex_np
    if fn(os.fsencode(source), os.fsencode(target), flags):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(target))


MARKER = "org.omnios.raga.build"


def provenance():
    # Archive builds can carry the full feature set before their PRs reach main.
    root = Path(__file__).resolve().parent
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=root,
                          text=True, capture_output=True)
    return {"revision": head.stdout.strip() if head.returncode == 0 else "",
            "modules": [m for m in ("Studio", "Perform", "Remote")
                        if (root / "src" / (m + ".tsx")).is_file()]}


def guard(old, new):
    if os.environ.get("RAGA_ALLOW_DOWNGRADE") == "1":
        return
    if set(old["modules"]) - set(new["modules"]):
        raise ValueError("This checkout lacks installed Raga features. Use the complete source.")
    revision = old["revision"]
    if revision and (not re.fullmatch(r"[0-9a-f]{40,64}", revision)
                     or not new["revision"] or subprocess.run(
                         ["git", "merge-base", "--is-ancestor", revision, new["revision"]]
                     ).returncode):
        raise ValueError("This build does not descend from the installed revision.")


def check_installed(app, metadata):
    verify(app)
    contents = app / "Contents"
    if MARKER in subprocess.check_output(["/usr/bin/xattr", contents], text=True).splitlines():
        guard(json.loads(subprocess.check_output(["/usr/bin/xattr", "-p", MARKER, contents])), metadata)


def publish(build, app):
    verify(build)
    metadata = provenance()
    app.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent, prefix=".raga-update-") as tmp:
        candidate = Path(tmp) / NAME
        subprocess.run(["/usr/bin/ditto", build, candidate], check=True)
        subprocess.run(["/usr/bin/xattr", "-w", MARKER, json.dumps(metadata), candidate / "Contents"], check=True)
        verify(candidate)
        if os.path.lexists(app):
            check_installed(app, metadata)
            before, after = candidate / "Contents", app / "Contents"
            rename(before, after, RENAME_SWAP)
            try:
                verify(app)
            except Exception:
                rename(before, after, RENAME_SWAP)
                raise
        else:
            rename(candidate, app, RENAME_EXCL)
    print(f"Raga is ready at {app}. Reopen it to use the update.")


def main(node, cli, *options):
    if options not in ((), ("--bundles", "app"), ("--bundles=app",), ("-b", "app")):
        raise ValueError("Use npm run update:mac for installation or --no-bundle for compilation.")
    if os.environ.get("CARGO_BUILD_TARGET"):
        raise ValueError("Unset CARGO_BUILD_TARGET for a native Mac update.")
    app = destination()
    target = Path(os.environ.get("CARGO_TARGET_DIR", "src-tauri/target")).resolve()
    target.mkdir(parents=True, exist_ok=True)
    build = target / "release/bundle/macos" / NAME
    if app.resolve() == build.resolve() or build.resolve() in app.resolve().parents:
        raise ValueError("Install Raga outside the temporary bundle directory.")
    # Serialize builds sharing a Cargo cache. Never consume an unrelated bundle.
    with (target / ".raga-update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.lexists(app):
            check_installed(app, provenance())
        if os.path.lexists(build):
            verify(build)
            shutil.rmtree(build)
        try:
            subprocess.run([node, cli, "build", "--bundles", "app"], check=True,
                           env={**os.environ, "CARGO_TARGET_DIR": str(target)})
            publish(build, app)
        finally:
            if build.is_dir() and not build.is_symlink():
                shutil.rmtree(build)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Raga update failed. {error}")

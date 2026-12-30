"""Keep the web app, Bhasa and desktop shell package versions equal to VERSION, the release number.

    python3 scripts/version_sync.py --check   # CI: fail if any package disagrees with VERSION
    python3 scripts/version_sync.py --write   # release step: stamp VERSION into every package

The web app, the desktop shell and its installers take their version from these files: npm from
web/package.json (and its lockfile), Tauri's bundles and installer names from tauri.conf.json, and
the shell's user agent from Cargo.toml (and its lockfile). Bhasa's app and shell in bhasa/app follow the
same number. Edits are textual, so each file keeps
its own formatting and line endings. Raga's desktop app and engine version themselves. Runs on
the system python3 (3.9), like the other release scripts.
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")

# (path, pattern): group 1 is the text before the version, group 2 the version itself.
TARGETS = [
    ("web/package.json", r'(\A\{\s*\n(?:  [^\n]*\n)*?  "version":\s*")([^"]*)'),
    ("web/package-lock.json", r'(\A\{\s*\n(?:  [^\n]*\n)*?  "version":\s*")([^"]*)'),
    ("web/package-lock.json", r'(\n    "":\s*\{[^{}]*?"version":\s*")([^"]*)'),
    ("web/src-tauri/tauri.conf.json", r'(\A\{\s*\n(?:  [^\n]*\n)*?  "version":\s*")([^"]*)'),
    ("web/src-tauri/Cargo.toml", r'(\[package\][^\[]*?\nversion\s*=\s*")([^"]*)'),
    ("web/src-tauri/Cargo.lock", r'(\nname = "omni-desktop"\r?\nversion = ")([^"]*)'),
    ("bhasa/app/package.json", r'(\A\{\s*\n(?:  [^\n]*\n)*?  "version":\s*")([^"]*)'),
    ("bhasa/app/package-lock.json", r'(\A\{\s*\n(?:  [^\n]*\n)*?  "version":\s*")([^"]*)'),
    ("bhasa/app/package-lock.json", r'(\n    "":\s*\{[^{}]*?"version":\s*")([^"]*)'),
    ("bhasa/app/src-tauri/tauri.conf.json", r'(\A\{\s*\n(?:  [^\n]*\n)*?  "version":\s*")([^"]*)'),
    ("bhasa/app/src-tauri/Cargo.toml", r'(\[package\][^\[]*?\nversion\s*=\s*")([^"]*)'),
    ("bhasa/app/src-tauri/Cargo.lock", r'(\nname = "bhasa-desktop"\r?\nversion = ")([^"]*)'),
]


def _read(path):
    """The file as it is on disk: no newline translation, so CRLF files stay CRLF."""
    with open(path, newline="") as handle:
        return handle.read()


def release(root=ROOT):
    """The release number in VERSION; refuses anything but MAJOR.MINOR.PATCH."""
    value = (root / "VERSION").read_text().strip()
    if not SEMVER.match(value):
        raise SystemExit(f"VERSION must be MAJOR.MINOR.PATCH, not {value!r}")
    return value


def found(root=ROOT):
    """Each target's (path, version found), in TARGETS order. A target that can't be found fails."""
    out = []
    for rel, pattern in TARGETS:
        match = re.search(pattern, _read(root / rel))
        if not match:
            raise SystemExit(f"{rel}: could not find its version field")
        out.append((rel, match.group(2)))
    return out


def check(root=ROOT):
    """The targets whose version is not VERSION, as (path, version found)."""
    want = release(root)
    return [(rel, have) for rel, have in found(root) if have != want]


def write(root=ROOT):
    """Stamp VERSION into every target. Returns the paths it changed."""
    want = release(root)
    changed = []
    for rel, pattern in TARGETS:
        path = root / rel
        text = _read(path)
        new, count = re.subn(pattern, lambda m: m.group(1) + want, text, count=1)
        if count != 1:
            raise SystemExit(f"{rel}: could not find its version field")
        if new != text:
            with open(path, "w", newline="") as handle:
                handle.write(new)
            if rel not in changed:
                changed.append(rel)
    return changed


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if any package disagrees with VERSION")
    mode.add_argument("--write", action="store_true", help="stamp VERSION into every package")
    args = parser.parse_args(argv)
    want = release(root)
    if args.write:
        changed = write(root)
        print(f"version_sync: {want} written to {', '.join(changed)}" if changed
              else f"version_sync: every package already at {want}")
        return 0
    wrong = check(root)
    if wrong:
        for rel, have in wrong:
            print(f"version_sync: {rel} has {have}, VERSION has {want}", file=sys.stderr)
        print("version_sync: run python3 scripts/version_sync.py --write", file=sys.stderr)
        return 1
    print(f"version_sync: every package at {want}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

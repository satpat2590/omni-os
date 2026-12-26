"""Write latest.json, the manifest the desktop app's updater reads from the latest GitHub release.

    python3 scripts/updater_manifest.py --tag v0.0.13 --repo OWNER/NAME --dir release-artifacts \\
        --out latest.json

It finds each platform's signed update bundle under --dir (what `tauri build` writes when
createUpdaterArtifacts is on), reads the signature beside it, and points the download at the
asset of the same name on the release. The updater checks the signature against the public key
built into the app, and that the signed version matches the manifest's. Runs on python3 3.9.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Updater target -> how to recognize its bundle among the release assets.
PLATFORMS = {
    "darwin-aarch64": re.compile(r"\.app\.tar\.gz$"),
    "windows-x86_64": re.compile(r"_x64-setup\.exe$"),
    "linux-x86_64": re.compile(r"\.AppImage(?:\.tar\.gz)?$"),
}
TAG = re.compile(r"^v(\d+\.\d+\.\d+)$")


def bundles(directory):
    """{target: bundle path} for each platform found under directory, each with its .sig."""
    found = {}
    for path in sorted(Path(directory).rglob("*")):
        if not path.is_file() or path.suffix == ".sig":
            continue
        for target, pattern in PLATFORMS.items():
            if pattern.search(path.name):
                if target in found:
                    raise SystemExit(f"two {target} bundles: {found[target].name} and {path.name}")
                if not path.with_name(path.name + ".sig").is_file():
                    raise SystemExit(f"{path.name} has no .sig beside it: was the build signed?")
                found[target] = path
    return found


def manifest(tag, repo, directory, notes=None, now=None):
    match = TAG.match(tag)
    if not match:
        raise SystemExit(f"tag must look like v1.2.3, not {tag!r}")
    if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
        raise SystemExit(f"repo must be OWNER/NAME, not {repo!r}")
    found = bundles(directory)
    if not found:
        raise SystemExit(f"no signed update bundles under {directory}")
    platforms = {}
    for target, path in sorted(found.items()):
        signature = path.with_name(path.name + ".sig").read_text().strip()
        # GitHub names an uploaded asset after the file, with spaces turned into dots.
        asset = path.name.replace(" ", ".")
        platforms[target] = {
            "signature": signature,
            "url": f"https://github.com/{repo}/releases/download/{tag}/{asset}",
        }
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    return {
        "version": match.group(1),
        "notes": notes or f"Omni {tag}",
        "pub_date": stamp.isoformat().replace("+00:00", "Z"),
        "platforms": platforms,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--dir", required=True, help="where the build artifacts were downloaded")
    parser.add_argument("--notes")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    data = manifest(args.tag, args.repo, args.dir, args.notes)
    Path(args.out).write_text(json.dumps(data, indent=2) + "\n")
    print(f"updater_manifest: {args.out} for {data['version']}: {', '.join(data['platforms'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

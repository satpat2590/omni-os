"""scripts/updater_manifest.py: latest.json for the desktop app's updater."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import updater_manifest  # noqa: E402

NOW = datetime(2026, 12, 19, 12, 0, 0, 123, tzinfo=timezone.utc)


def artifact(root, rel, sig="c2lnbmF0dXJl"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"bundle")
    if sig is not None:
        Path(str(path) + ".sig").write_text(sig + "\n")
    return path


def test_points_each_platform_at_its_release_asset_with_its_signature(tmp_path):
    artifact(tmp_path, "Omni-macos-latest-ARM64/Omni.app.tar.gz", "bWFj")
    artifact(tmp_path, "Omni-windows-latest-X64/Omni_0.0.13_x64-setup.exe", "d2lu")
    (tmp_path / "Omni-macos-latest-ARM64/Omni-mac.zip").write_bytes(b"zip")

    data = updater_manifest.manifest("v0.0.13", "owner/repo", tmp_path, now=NOW)

    assert data == {
        "version": "0.0.13",
        "notes": "Omni v0.0.13",
        "pub_date": "2026-12-19T12:00:00Z",
        "platforms": {
            "darwin-aarch64": {
                "signature": "bWFj",
                "url": "https://github.com/owner/repo/releases/download/v0.0.13/Omni.app.tar.gz",
            },
            "windows-x86_64": {
                "signature": "d2lu",
                "url": "https://github.com/owner/repo/releases/download/v0.0.13/Omni_0.0.13_x64-setup.exe",
            },
        },
    }


def test_refuses_an_unsigned_bundle(tmp_path):
    artifact(tmp_path, "mac/Omni.app.tar.gz", sig=None)
    with pytest.raises(SystemExit, match="no .sig"):
        updater_manifest.manifest("v0.0.13", "owner/repo", tmp_path, now=NOW)


def test_refuses_no_bundles_two_bundles_a_bad_tag_or_a_bad_repo(tmp_path):
    with pytest.raises(SystemExit, match="no signed update bundles"):
        updater_manifest.manifest("v0.0.13", "owner/repo", tmp_path, now=NOW)
    artifact(tmp_path, "a/Omni.app.tar.gz")
    artifact(tmp_path, "b/Omni.app.tar.gz")
    with pytest.raises(SystemExit, match="two darwin-aarch64 bundles"):
        updater_manifest.manifest("v0.0.13", "owner/repo", tmp_path, now=NOW)
    with pytest.raises(SystemExit, match="tag must look like"):
        updater_manifest.manifest("0.0.13", "owner/repo", tmp_path, now=NOW)
    with pytest.raises(SystemExit, match="OWNER/NAME"):
        updater_manifest.manifest("v0.0.13", "https://example.test/x", tmp_path, now=NOW)


def test_cli_writes_the_manifest(tmp_path):
    artifact(tmp_path, "in/Omni.app.tar.gz")
    out = tmp_path / "latest.json"
    code = updater_manifest.main(
        ["--tag", "v1.2.3", "--repo", "o/r", "--dir", str(tmp_path / "in"), "--out", str(out)]
    )
    assert code == 0
    assert json.loads(out.read_text())["platforms"]["darwin-aarch64"]["url"].endswith("/v1.2.3/Omni.app.tar.gz")

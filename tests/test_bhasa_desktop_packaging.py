"""Bhasa's desktop installers ride on Omni's release without disturbing its updater."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import updater_manifest  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"


def test_executable_is_the_name_omni_launcher_looks_for():
    conf = json.loads((ROOT / "bhasa/app/src-tauri/tauri.conf.json").read_text())
    assert conf["mainBinaryName"] == conf["productName"] == "Bhasa"


def test_bhasa_installer_name_would_collide_with_omni_updater():
    assert updater_manifest.PLATFORMS["windows-x86_64"].search("Bhasa_1.0.0_x64-setup.exe")


def test_release_keeps_bhasa_artifacts_out_of_the_updater_manifest():
    release = (WORKFLOWS / "omni-desktop.yml").read_text().split("\n  release:\n")[1]
    assert "--dir release-artifacts --pattern 'Omni-*'" in release
    assert "--dir bhasa-artifacts --pattern 'Bhasa-*'" in release
    assert "--dir release-artifacts --out" in release
    assert "name: Bhasa-" in (WORKFLOWS / "bhasa-desktop.yml").read_text()

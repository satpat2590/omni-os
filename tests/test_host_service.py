"""Per-user Atma bridge and classifier services on macOS, Linux and Windows."""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import host_service  # noqa: E402
import local  # noqa: E402


class Recording:
    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append([str(a) for a in args])
        return type("R", (), {"returncode": 1})()


def test_linux_writes_systemd_user_units(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    runner = Recording()
    monkeypatch.setattr(local, "python", lambda component, state=None: Path("/venv/bin/python"))
    host_service.install_bridge(home=home, platform_name="linux", runner=runner)
    host_service.install_classifier(home=home, platform_name="linux", runner=runner)
    bridge = home / ".config/systemd/user/omni-atma-bridge.service"
    timer = home / ".config/systemd/user/omni-atma-classifier.timer"
    assert "run_bridge.py" in bridge.read_text()
    assert "OnCalendar=*-*-* 03:00:00" in timer.read_text()
    host_service.uninstall_services(home=home, platform_name="linux", runner=runner, state=local.STATE)
    assert not bridge.exists()
    assert not timer.exists()


def test_windows_registers_task_scheduler_jobs(tmp_path, monkeypatch):
    runner = Recording()
    monkeypatch.setattr(local, "python", lambda component, state=None: Path("C:/venv/Scripts/python.exe"))
    host_service.install_bridge(home=tmp_path, platform_name="win32", runner=runner)
    host_service.install_classifier(home=tmp_path, platform_name="win32", runner=runner)
    created = [call for call in runner.calls if call[:2] == ["schtasks", "/Create"]]
    names = {call[call.index("/TN") + 1] for call in created}
    assert names == {host_service.BRIDGE_TASK, host_service.CLASSIFIER_TASK}


def test_macos_writes_launch_agents(tmp_path, monkeypatch):
    home = tmp_path / "home"
    runner = Recording()
    monkeypatch.setattr(local, "python", lambda component, state=None: Path("/venv/bin/python"))
    host_service.install_bridge(home=home, platform_name="darwin", runner=runner)
    plist = home / "Library/LaunchAgents" / f"{host_service.BRIDGE_LABEL}.plist"
    assert plist.is_file()
    assert b"run_bridge.py" in plist.read_bytes()

"""Install and remove per-user services for the Atma bridge and the daily classifier.

macOS uses LaunchAgents, Linux uses systemd user units, and Windows uses Task Scheduler
jobs that run at logon. Missing service managers are reported and skipped so a container
or a machine without systemd can still finish the rest of the install.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from local import ROOT, STATE, python, runtime_env

BRIDGE_LABEL = "dev.omni.atma-bridge"
CLASSIFIER_LABEL = "dev.omni.atma-classifier"
BRIDGE_TASK = "Omni Atma Bridge"
CLASSIFIER_TASK = "Omni Atma Classifier"


def _run(args, check=False, **kwargs):
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    return subprocess.run(list(map(str, args)), check=check, **kwargs)


def _python():
    return str(python("api"))


def _bridge_argv():
    return [_python(), str(ROOT / "scripts" / "run_bridge.py")]


def _classifier_argv():
    return [_python(), str(ROOT / "scripts" / "classifier.py"), "scheduled"]


def _launchd_plist(label, argv, *, keepalive=False, calendar=None):
    import plistlib

    spec = {
        "Label": label,
        "ProgramArguments": argv,
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "EnvironmentVariables": {k: v for k, v in runtime_env().items() if k in {
            "PGHOST", "PGPORT", "ATMA_DATABASE_URL", "ATMA_GOVERNANCE", "PYTHON_DOTENV_DISABLED",
            "ATMA_CLASSIFIER_NLP_DIR", "ATMA_CLASSIFIER_INDEX_CACHE_DIR", "LC_ALL",
        }},
    }
    if keepalive:
        spec["KeepAlive"] = True
    if calendar:
        spec["StartCalendarInterval"] = calendar
    return plistlib.dumps(spec)


def _write_launch_agent(home, label, payload, runner):
    path = Path(home) / "Library/LaunchAgents" / f"{label}.plist"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    uid = os.getuid() if hasattr(os, "getuid") else 0
    domain = f"gui/{uid}"
    if runner(["launchctl", "print", domain]).returncode == 0:
        if runner(["launchctl", "print", f"{domain}/{label}"]).returncode == 0:
            runner(["launchctl", "bootout", f"{domain}/{label}"], check=False)
        runner(["launchctl", "bootstrap", domain, str(path)], check=False)
    return path


def _systemd_dir(home):
    return Path(home) / ".config/systemd/user"


def _write_systemd_unit(home, name, body):
    directory = _systemd_dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


def _enable_systemd(runner, *units):
    if runner(["systemctl", "--user", "daemon-reload"]).returncode != 0:
        print("systemd user session is unavailable; wrote unit files only.", file=sys.stderr)
        return
    for unit in units:
        runner(["systemctl", "--user", "enable", "--now", unit], check=False)


def _windows_task(runner, name, argv):
    command = " ".join(f'"{part}"' if " " in part else part for part in argv)
    runner(
        ["schtasks", "/Create", "/TN", name, "/SC", "ONLOGON", "/TR", command, "/F"],
        check=False,
    )
    runner(["schtasks", "/Run", "/TN", name], check=False)


def install_bridge(*, home=None, platform_name=None, runner=None):
    home = Path.home() if home is None else Path(home)
    platform_name = sys.platform if platform_name is None else platform_name
    runner = _run if runner is None else runner
    argv = _bridge_argv()
    if platform_name == "darwin":
        _write_launch_agent(home, BRIDGE_LABEL, _launchd_plist(BRIDGE_LABEL, argv, keepalive=True), runner)
        return
    if platform_name.startswith("linux"):
        unit = (
            "[Unit]\nDescription=Omni Atma bridge\nAfter=default.target\n\n"
            "[Service]\nType=simple\nWorkingDirectory={root}\nExecStart={exec_start}\n"
            "Restart=on-failure\nRestartSec=3\n\n"
            "[Install]\nWantedBy=default.target\n"
        ).format(root=ROOT, exec_start=" ".join(argv))
        _write_systemd_unit(home, "omni-atma-bridge.service", unit)
        _enable_systemd(runner, "omni-atma-bridge.service")
        return
    if platform_name in {"win32", "cygwin"}:
        _windows_task(runner, BRIDGE_TASK, argv)
        return
    print(f"No bridge service installer for {platform_name}; start scripts/run_bridge.py yourself.")


def install_classifier(*, home=None, platform_name=None, runner=None):
    home = Path.home() if home is None else Path(home)
    platform_name = sys.platform if platform_name is None else platform_name
    runner = _run if runner is None else runner
    argv = _classifier_argv()
    if platform_name == "darwin":
        _write_launch_agent(
            home,
            CLASSIFIER_LABEL,
            _launchd_plist(CLASSIFIER_LABEL, argv, calendar={"Hour": 3, "Minute": 0}),
            runner,
        )
        return
    if platform_name.startswith("linux"):
        service = (
            "[Unit]\nDescription=Omni Atma daily classifier\n\n"
            "[Service]\nType=oneshot\nWorkingDirectory={root}\nExecStart={exec_start}\n"
        ).format(root=ROOT, exec_start=" ".join(argv))
        timer = (
            "[Unit]\nDescription=Run the Omni Atma classifier at 03:00\n"
            f"# checkout {ROOT}\n\n"
            "[Timer]\nOnCalendar=*-*-* 03:00:00\nPersistent=true\n\n"
            "[Install]\nWantedBy=timers.target\n"
        )
        _write_systemd_unit(home, "omni-atma-classifier.service", service)
        _write_systemd_unit(home, "omni-atma-classifier.timer", timer)
        _enable_systemd(runner, "omni-atma-classifier.timer")
        return
    if platform_name in {"win32", "cygwin"}:
        command = " ".join(f'"{part}"' if " " in part else part for part in argv)
        runner(
            ["schtasks", "/Create", "/TN", CLASSIFIER_TASK, "/SC", "DAILY", "/ST", "03:00", "/TR", command, "/F"],
            check=False,
        )
        return
    print(f"No classifier schedule installer for {platform_name}.")


def uninstall_services(*, home=None, platform_name=None, runner=None, state=None):
    """Remove this checkout's bridge service and classifier schedule when they belong here."""
    home = Path.home() if home is None else Path(home)
    platform_name = sys.platform if platform_name is None else platform_name
    runner = _run if runner is None else runner
    state = STATE if state is None else Path(state)
    removed = []

    def ours(text):
        return str(state) in text or str(ROOT) in text

    if platform_name == "darwin":
        uid = os.getuid() if hasattr(os, "getuid") else 0
        for label in (BRIDGE_LABEL, CLASSIFIER_LABEL):
            path = home / "Library/LaunchAgents" / f"{label}.plist"
            if path.is_file() and ours(path.read_text(encoding="utf-8", errors="replace")):
                runner(["launchctl", "bootout", f"gui/{uid}/{label}"], check=False)
                path.unlink()
                removed.append(str(path))
        return removed
    if platform_name.startswith("linux"):
        units = (
            "omni-atma-bridge.service",
            "omni-atma-classifier.timer",
            "omni-atma-classifier.service",
        )
        for name in units:
            path = _systemd_dir(home) / name
            if path.is_file() and ours(path.read_text(encoding="utf-8", errors="replace")):
                runner(["systemctl", "--user", "disable", "--now", name], check=False)
                path.unlink()
                removed.append(str(path))
        if removed:
            runner(["systemctl", "--user", "daemon-reload"], check=False)
        return removed
    if platform_name in {"win32", "cygwin"}:
        for name in (BRIDGE_TASK, CLASSIFIER_TASK):
            runner(["schtasks", "/Delete", "/TN", name, "/F"], check=False)
            removed.append(name)
        return removed
    return removed

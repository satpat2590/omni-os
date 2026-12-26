"""Start Atma when the Mac boots, without anyone logging in (macOS).

    ./install.sh autostart on|off|status

On (the default): the database, the bridge and the daily classifier are boot-time LaunchDaemons
in /Library/LaunchDaemons that run as the installing account. Off: nothing is installed there,
and you start Atma by hand. Writing those files needs root, so this module
runs sudo for those steps only; the installer itself never runs as root.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from install_profile import (
    InstallState,
    detect_install_profile,
    read_install_state,
    write_install_state,
)
from local import PG, ROOT, STATE, find_postgres, runtime_env

DAEMON_DIR = Path("/Library/LaunchDaemons")
POSTGRES = "dev.omni.atma-postgres"
BRIDGE = "dev.omni.atma-bridge"
CLASSIFIER = "dev.omni.atma-classifier"
# Start order. They are unloaded in reverse.
LABELS = (POSTGRES, BRIDGE, CLASSIFIER)
# The bridge's own settings. launchd starts it with a bare environment, so these are saved from the
# shell that turns autostart on. They are addresses and file paths; credentials never belong here.
BRIDGE_SETTINGS = ("ATMA_BIND_HOST", "ATMA_PORT", "ATMA_TLS_CERT", "ATMA_TLS_KEY", "ATMA_TLS_CA",
                   "ATMA_PUBLIC_URL", "ATMA_CORS_ORIGINS", "ATMA_APP_DIR", "ATMA_OWNER_ID")
PATH_SETTINGS = ("ATMA_TLS_CERT", "ATMA_TLS_KEY", "ATMA_TLS_CA", "ATMA_APP_DIR")
BRIDGE_FILE = "bridge.json"


def _account():
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name


@dataclass
class Host:
    """The install being managed. Tests point these at a temporary tree."""
    root: Path = ROOT
    state: Path = STATE
    home: Path = field(default_factory=Path.home)
    bindir: Optional[Path] = None
    daemon_dir: Path = DAEMON_DIR
    run: Callable = subprocess.run
    uid: int = field(default_factory=lambda: os.getuid() if hasattr(os, "getuid") else 0)
    user: Optional[str] = None
    sleep: Callable = time.sleep

    def plist(self, label):
        return self.daemon_dir / f"{label}.plist"


def _succeeded(result):
    return getattr(result, "returncode", 1) == 0


def is_ours(host, path):
    """Whether a daemon plist was written for this checkout. Labels are shared by the whole Mac."""
    try:
        directory = plistlib.loads(path.read_bytes())["WorkingDirectory"]
    except Exception:
        return False
    return os.path.realpath(directory) == os.path.realpath(host.root)


def installed(host):
    return [label for label in LABELS if host.plist(label).exists() and is_ours(host, host.plist(label))]


def foreign(host):
    return [host.plist(label) for label in LABELS
            if host.plist(label).exists() and not is_ours(host, host.plist(label))]


def loaded(host, label):
    return _succeeded(host.run(["launchctl", "print", f"system/{label}"], capture_output=True))


def other_supervisors(host):
    """Services under other names that already run this install's database."""
    data = str(host.state / PG.name)
    found = []
    for directory in (host.daemon_dir, host.home / "Library/LaunchAgents"):
        for path in sorted(directory.glob("*.plist")):
            if path.stem in LABELS:
                continue
            try:
                arguments = plistlib.loads(path.read_bytes()).get("ProgramArguments", [])
            except Exception:
                continue
            if data in arguments:
                found.append(path)
    return found


def database_running(host):
    if host.bindir is None:
        return (host.state / PG.name / "postmaster.pid").exists()
    return _succeeded(host.run([str(host.bindir / "pg_ctl"), "-D", str(host.state / PG.name), "status"],
                               capture_output=True))


def bridge_settings(host, environ=None):
    """The saved bridge settings, replaced by the shell's when it sets any of them."""
    environ = os.environ if environ is None else environ
    given = {key: environ[key] for key in BRIDGE_SETTINGS if environ.get(key)}
    saved = host.state / BRIDGE_FILE
    if not given:
        return json.loads(saved.read_text()) if saved.is_file() else {}
    for key in PATH_SETTINGS:
        if key in given:
            given[key] = os.path.abspath(given[key])
    return given


def daemon_specs(host, settings):
    """The plist for each service, keyed by label."""
    user = host.user or _account()
    account = {"HOME": str(host.home), "LOGNAME": user, "USER": user}
    python = str(host.state / "api/bin/python")

    def spec(label, arguments, log, environment=None, **keys):
        return dict(Label=label, UserName=user, ProgramArguments=arguments,
                    WorkingDirectory=str(host.root), EnvironmentVariables={**account, **(environment or {})},
                    RunAtLoad=True, StandardOutPath=str(host.state / log),
                    StandardErrorPath=str(host.state / log), **keys)

    # Restart after a crash, but leave a service you stopped on purpose (exit 0) until the next boot.
    keep = dict(KeepAlive={"SuccessfulExit": False}, ThrottleInterval=10)
    return {
        POSTGRES: spec(POSTGRES, [str(host.bindir / "postgres"), "-D", str(host.state / PG.name)],
                       "postgres.log", {"LANG": "C", "LC_ALL": "C"}, ExitTimeOut=30, **keep),
        BRIDGE: spec(BRIDGE, [python, str(host.root / "scripts/atma_agent.py"), "serve",
                              "--transport", "streamable-http"], "bridge.log", settings, **keep),
        CLASSIFIER: spec(CLASSIFIER, [python, str(host.root / "scripts/classifier.py"), "scheduled"],
                         "classifier.log", StartCalendarInterval={"Hour": 3, "Minute": 0}),
    }


def _sudo(host, *args, check=True):
    return host.run(["sudo", *map(str, args)], check=check)


def _require_sudo(host):
    """Fail before anything has changed when this account can't write boot services."""
    print("Changing boot services in /Library/LaunchDaemons needs sudo; you may be asked for your password.",
          flush=True)
    try:
        allowed = _succeeded(host.run(["sudo", "-v"]))
    except OSError:
        allowed = False
    if not allowed:
        raise SystemExit("sudo was refused or is not available. It needs a terminal and an administrator "
                         "account. No boot service was changed.")


def _wait(host, done, problem, seconds=60):
    for _ in range(seconds * 2):
        if done():
            return
        host.sleep(0.5)
    raise SystemExit(problem)


def _unload(host, label):
    _sudo(host, "launchctl", "bootout", f"system/{label}", check=False)
    _wait(host, lambda: not loaded(host, label), f"{label} did not stop. Check it with launchctl and rerun.")


def _stop_database(host):
    """Stop a hand-started database so launchd can own it, unless a job is using it."""
    import fcntl
    with (host.state / "jobs.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("An automation is running. Turn autostart on after it finishes.")
        host.run([str(host.bindir / "pg_ctl"), "-D", str(host.state / PG.name), "-m", "fast", "-w", "stop"],
                 check=True)


def _start_database(host, check=True):
    """Start the database by hand, outside launchd."""
    host.run([str(host.bindir / "pg_ctl"), "-D", str(host.state / PG.name),
              "-l", str(host.state / "postgres.log"), "-w", "start"], check=check, env=runtime_env(host.state))


def _login_schedule(host):
    """This install's per-user classifier timer, which the classifier daemon replaces."""
    path = host.home / "Library/LaunchAgents" / f"{CLASSIFIER}.plist"
    try:
        program = plistlib.loads(path.read_bytes())["ProgramArguments"][0]
    except Exception:
        return None
    # Compare the path as written: the venv's python is a link to an interpreter elsewhere.
    return path if program == str(host.state / "api/bin/python") else None


def _install(host, specs, settings, agent):
    """Move this install's services under launchd, writing the plists as root."""
    saved = host.state / BRIDGE_FILE
    saved.write_text(json.dumps(settings, indent=2) + "\n")
    saved.chmod(0o600)
    for label in reversed(installed(host)):
        _unload(host, label)
    if database_running(host):
        _stop_database(host)
    if agent:
        host.run(["launchctl", "bootout", f"gui/{host.uid}/{CLASSIFIER}"], capture_output=True)
        agent.unlink()

    with tempfile.TemporaryDirectory(dir=host.state) as staging:
        for label, spec in specs.items():
            staged = Path(staging) / f"{label}.plist"
            staged.write_bytes(plistlib.dumps(spec))
            _sudo(host, "install", "-o", "root", "-g", "wheel", "-m", "644", staged, host.plist(label))
            _sudo(host, "launchctl", "enable", f"system/{label}")
            _sudo(host, "launchctl", "bootstrap", "system", host.plist(label))
            if label == POSTGRES:
                _wait(host, lambda: database_running(host),
                      f"The database did not start. See {host.state / 'postgres.log'}.")


def enable(host, environ=None):
    """Install and load the boot services. Running it again changes nothing that is already right."""
    taken = foreign(host)
    if taken:
        raise SystemExit(f"{', '.join(map(str, taken))} belongs to another installation on this Mac. "
                         "Only one installation can start at boot: turn it off there first.")
    others = other_supervisors(host)
    if others:
        raise SystemExit(f"{', '.join(map(str, others))} already runs this database. Remove that service "
                         "first, or keep it and turn this setting off: ./install.sh autostart off")
    if host.bindir is None:
        raise SystemExit("Can't find PostgreSQL's server tools. Put pg_config on PATH, then rerun.")
    if not (host.state / "api/bin/python").exists():
        raise SystemExit("No installation found in .omni-local. Run ./install.sh first.")
    settings = bridge_settings(host, environ)
    specs = daemon_specs(host, settings)
    current = all(
        host.plist(label).exists() and plistlib.loads(host.plist(label).read_bytes()) == spec
        and loaded(host, label) for label, spec in specs.items())
    if current and database_running(host):
        print("Autostart is already on.")
        return
    _require_sudo(host)

    was_running = database_running(host)
    agent = _login_schedule(host)
    agent_plist = agent.read_bytes() if agent else None
    try:
        _install(host, specs, settings, agent)
    except BaseException:
        # Leave things as usable as they were: the database up and a classifier timer in place.
        if was_running and not database_running(host):
            _start_database(host, check=False)
        if agent and not agent.exists() and CLASSIFIER not in installed(host):
            agent.write_bytes(agent_plist)
            host.run(["launchctl", "bootstrap", f"gui/{host.uid}", str(agent)], capture_output=True)
        raise
    print(f"Autostart is on: Atma starts when this Mac boots. Logs are in {host.state}. If you started "
          "a bridge by hand, stop it so the boot service can take its port.")


def disable(host, *, restart=False):
    """Unload and delete this install's boot services. Needs no sudo when there are none.

    With restart, a database that was running is started again by hand, so only the next boot
    behaves differently for it.
    """
    labels = installed(host)
    if not labels:
        return
    _require_sudo(host)
    was_running = restart and database_running(host)
    for label in reversed(labels):
        _unload(host, label)
        _sudo(host, "rm", "-f", host.plist(label))
    if was_running and not database_running(host):
        if host.bindir is None:
            print("The database is stopped. Start it from the Omni app.")
        else:
            _start_database(host)
    print("Autostart is off: nothing of Atma starts at the next boot. The bridge is stopped; "
          "start it by hand when you want it.")


def recorded(root, state):
    try:
        existing = read_install_state(root, state=state)
    except ValueError:
        return False
    return existing is not None and existing.autostart


def record(root, state, enabled):
    try:
        existing = read_install_state(root, state=state)
    except ValueError:
        existing = None
    if existing is None:
        existing = InstallState.for_profile(detect_install_profile(root, state=state))
    write_install_state(root, dataclasses.replace(existing, autostart=enabled), state=state)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("value", choices=("on", "off", "status"))
    value = parser.parse_args(argv).value
    if sys.platform != "darwin":
        raise SystemExit("Autostart is only supported on macOS.")
    if os.getuid() == 0:
        raise SystemExit("Run as the local user who owns the install. sudo is asked for when needed.")
    host = Host(bindir=find_postgres())
    if value == "status":
        print(f"Autostart: {'on' if recorded(host.root, host.state) else 'off'}")
        if recorded(host.root, host.state) and not installed(host):
            print("  No boot services are installed yet: run ./install.sh autostart on")
        for label in installed(host):
            print(f"  {label}: {'loaded' if loaded(host, label) else 'installed, not loaded'}")
        return
    if not (host.state / PG.name / "PG_VERSION").is_file():
        raise SystemExit("No installation found in .omni-local. Run ./install.sh first.")
    os.umask(0o077)
    if value == "on":
        enable(host)
        record(host.root, host.state, True)
        return
    disable(host, restart=True)
    record(host.root, host.state, False)
    from classifier import install_schedule
    install_schedule()

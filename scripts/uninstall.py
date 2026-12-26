"""Remove this checkout's Omni OS installation. Your data stays unless you pass --purge.

    ./install.sh uninstall [--dry-run]
    ./install.sh uninstall --purge [--backup-dir DIR] [--yes]

Removes only what this checkout installed: the boot services (autostart), the daily classifier
schedule, the Omni and Atma apps
built from this checkout, the `atma` command when it points here, and the runtimes, caches and
NLP models in .omni-local. It stops the private PostgreSQL cluster but keeps it and your settings,
so running ./install.sh again brings everything back. --purge also deletes them, after writing a
backup (pg_dump of each database plus the settings files) outside the checkout. The checkout
itself is never deleted.
"""
import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import autostart
from install_profile import INSTALL_STATE_FILENAME, detect_install_profile, profile_databases
from local import PG, ROOT, STATE, find_postgres, runtime_env

SCHEDULE_LABEL = "dev.omni.atma-classifier"
APPS = (("Omni", "dev.omni.platform"), ("Atma", "dev.omni.atma"))
DATABASES = ("atma", "omni")
# What install creates in .omni-local, split by whether it is yours to keep.
PROGRAMS = ("api", "base", "nlp", "classifier_cache", "OmniDesktop", "preview.sock",
            "classifier.lock", "desktop.lock", "jobs.lock",
            "bridge.log", "classifier.log")
SETTINGS = ("classifier.json", "desktop-settings.json", "registry.json", "classification-report.json",
            INSTALL_STATE_FILENAME, autostart.BRIDGE_FILE)


@dataclass
class Step:
    say: str
    do: Optional[Callable[[], None]] = None   # None: report only (something kept or skipped)


@dataclass
class Install:
    """Where an installation lives. Tests point these at a temporary tree."""
    root: Path = ROOT
    state: Path = STATE
    home: Path = field(default_factory=Path.home)
    bindir: Optional[Path] = None
    run: Callable = subprocess.run
    uid: int = field(default_factory=lambda: os.getuid() if hasattr(os, "getuid") else 0)
    daemon_dir: Path = autostart.DAEMON_DIR

    @property
    def cluster(self):
        return self.state / PG.name

    def running(self):
        return (self.cluster / "postmaster.pid").exists()


def _ours(path, root):
    try:
        return Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(root)))
    except AttributeError:   # Python < 3.9 has no is_relative_to
        return str(Path(os.path.realpath(path))).startswith(str(Path(os.path.realpath(root))) + os.sep)


def _remove(path):
    def do():
        if path.is_symlink() or path.is_file() or path.is_socket():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    return do


def schedule_steps(inst):
    from host_service import uninstall_services

    steps = []
    plist = inst.home / "Library/LaunchAgents" / f"{SCHEDULE_LABEL}.plist"
    if plist.exists():
        try:
            program = plistlib.loads(plist.read_bytes()).get("ProgramArguments", [""])[0]
        except Exception:
            program = ""
        if not _ours(program, inst.state):
            steps.append(Step(f"Keep {plist}: it runs another installation ({program or 'unreadable'})"))
        else:
            def do_plist():
                inst.run(["launchctl", "bootout", f"gui/{inst.uid}/{SCHEDULE_LABEL}"], capture_output=True)
                plist.unlink()
            steps.append(Step(f"Unload and delete the daily classifier schedule {plist}", do_plist))

    def do_services():
        uninstall_services(home=inst.home, runner=inst.run, state=inst.state)

    # Only record a step when a service file for this checkout is actually present.
    markers = [
        inst.home / "Library/LaunchAgents" / "dev.omni.atma-bridge.plist",
        inst.home / ".config/systemd/user/omni-atma-bridge.service",
        inst.home / ".config/systemd/user/omni-atma-classifier.timer",
        inst.home / ".config/systemd/user/omni-atma-classifier.service",
    ]
    if any(path.is_file() for path in markers) or sys.platform in {"win32", "cygwin"}:
        steps.append(Step("Remove this checkout's Atma bridge service and remaining classifier timers", do_services))
    return steps


def autostart_steps(inst):
    host = autostart.Host(root=inst.root, state=inst.state, home=inst.home, daemon_dir=inst.daemon_dir,
                          run=inst.run, uid=inst.uid)
    steps = [Step(f"Keep {path}: it belongs to another installation") for path in autostart.foreign(host)]
    labels = autostart.installed(host)
    if labels:
        steps.append(Step(f"Unload and delete the boot services {', '.join(labels)} (needs sudo)",
                          lambda: autostart.disable(host)))
    return steps


def app_steps(inst):
    steps = []
    for name, identifier in APPS:
        bundle = inst.home / "Applications" / f"{name}.app"
        if not bundle.exists():
            continue
        try:
            info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
        except Exception:
            info = {}
        if info.get("CFBundleIdentifier") != identifier:
            steps.append(Step(f"Keep {bundle}: it is not an Omni OS app"))
        elif os.path.realpath(info.get("OmniCheckout", "")) != os.path.realpath(inst.root):
            steps.append(Step(f"Keep {bundle}: it belongs to the checkout at {info.get('OmniCheckout')}"))
        else:
            steps.append(Step(f"Delete {bundle}", _remove(bundle)))
    return steps


def cli_steps(inst):
    link = inst.home / ".local/bin/atma"
    if link.is_symlink() and _ours(link, inst.root):
        return [Step(f"Delete the atma command {link}", _remove(link))]
    return []


def backup_steps(inst, backup):
    """Dump each database for this install profile and copy settings into a new private folder."""
    if inst.bindir is None:
        raise SystemExit("--purge backs up your databases first, which needs PostgreSQL's pg_dump. Install "
                         "PostgreSQL 16+ or put pg_config on PATH, then rerun.")
    env = runtime_env(inst.state)
    started = not inst.running()
    databases = profile_databases(detect_install_profile(inst.root, state=inst.state))

    def do():
        backup.mkdir(parents=True, mode=0o700)
        if started:
            inst.run([str(inst.bindir / "pg_ctl"), "-D", str(inst.cluster), "-l", str(inst.state / "postgres.log"),
                      "-w", "start"], check=True, env=env)
        try:
            for db in databases:
                target = backup / f"{db}.dump"
                inst.run([str(inst.bindir / "pg_dump"), "-Fc", "-d", db, "-f", str(target)], check=True, env=env)
                os.chmod(target, 0o600)
        finally:
            if started:
                inst.run([str(inst.bindir / "pg_ctl"), "-D", str(inst.cluster), "-m", "fast", "stop"], env=env)
        for name in SETTINGS:
            if (inst.state / name).is_file():
                shutil.copy2(inst.state / name, backup / name)
                os.chmod(backup / name, 0o600)
    return [Step(f"Back up databases {', '.join(databases)} and settings to {backup}", do)]


def stop_steps(inst):
    if not inst.running():
        return []
    if inst.bindir is None:
        raise SystemExit("The private PostgreSQL cluster is running and pg_ctl can't be found to stop it. "
                         "Put pg_config on PATH, then rerun.")

    def do():
        if not inst.running():   # a boot service's database stopped when it was unloaded
            return
        inst.run([str(inst.bindir / "pg_ctl"), "-D", str(inst.cluster), "-m", "fast", "stop"], check=True,
                 env=runtime_env(inst.state))
    return [Step(f"Stop the private PostgreSQL cluster in {inst.cluster}", do)]


def state_steps(inst, purge):
    if not inst.state.is_dir():
        return []
    if purge:
        return [Step(f"Delete {inst.state}, including your databases and settings", _remove(inst.state))]
    steps = [Step(f"Delete {inst.state / name}", _remove(inst.state / name))
             for name in PROGRAMS if (inst.state / name).exists() or (inst.state / name).is_symlink()]
    kept = [name for name in (PG.name, *SETTINGS) if (inst.state / name).exists()]
    if kept:
        steps.append(Step(f"Keep your data in {inst.state}: {', '.join(kept)} (--purge deletes it)"))
    return steps


def plan(inst, *, purge=False, backup=None):
    if inst.state != inst.root / ".omni-local":
        raise SystemExit(f"Refusing: {inst.state} is not this checkout's .omni-local")
    steps = schedule_steps(inst) + app_steps(inst) + cli_steps(inst)
    if purge and (inst.cluster / "PG_VERSION").exists():
        steps += backup_steps(inst, backup)
    # After the backup, which needs the database a boot service may be running.
    steps += autostart_steps(inst) + stop_steps(inst) + state_steps(inst, purge)
    steps.append(Step(f"Keep the code in {inst.root}: delete that folder yourself if you no longer want it"))
    return steps


def confirmed(purge, yes, stream=sys.stdin):
    if not purge or yes:
        return True
    if not stream.isatty():
        raise SystemExit("--purge deletes your data. Pass --yes to confirm when not running interactively.")
    return input("This deletes your Omni OS data after backing it up. Type purge to continue: ").strip() == "purge"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--purge", action="store_true", help="also delete your databases and settings, after a backup")
    parser.add_argument("--backup-dir", type=Path, default=Path.home(),
                        help="where --purge writes its backup folder (default: your home folder)")
    parser.add_argument("--yes", action="store_true", help="don't ask before --purge")
    parser.add_argument("--dry-run", action="store_true", help="list the steps without doing them")
    args = parser.parse_args(argv)
    backup = args.backup_dir.expanduser().resolve() / time.strftime("omni-os-backup-%Y%m%d-%H%M%S")
    if args.purge and _ours(backup, ROOT):
        raise SystemExit("Put the backup outside the checkout: --purge may be followed by deleting it.")
    inst = Install(bindir=find_postgres())
    steps = plan(inst, purge=args.purge, backup=backup)
    for step in steps:
        print(("  " if step.do else "  - ") + step.say)
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return
    if not confirmed(args.purge, args.yes):
        raise SystemExit("Nothing was changed.")
    for step in steps:
        if step.do:
            step.do()
    print("Uninstalled." + (f" Backup: {backup}" if args.purge and any("Back up" in s.say for s in steps) else ""))


if __name__ == "__main__":
    main()

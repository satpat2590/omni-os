"""The autostart install setting: boot services when on, none when off (OMNI-359).

launchctl, sudo and pg_ctl are faked; nothing here touches the machine.
"""
import os
import plistlib
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import autostart  # noqa: E402
import install_profile  # noqa: E402
import local  # noqa: E402
import uninstall  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the macOS installation layout")


class Mac:
    """Fake launchd, sudo and pg_ctl; records every command."""

    def __init__(self, state, *, sudo=True):
        self.state, self.sudo, self.calls, self.loaded = state, sudo, [], set()
        self.pid = state / "postgres/postmaster.pid"

    def __call__(self, args, **kwargs):
        args = [str(a) for a in args]
        self.calls.append(args)
        code = 0
        if args[0] == "sudo":
            if not self.sudo:
                return SimpleNamespace(returncode=1)
            args = args[1:]
        tool = Path(args[0]).name
        if tool == "install":
            shutil.copy(args[-2], args[-1])
        elif tool == "rm":
            Path(args[-1]).unlink()
        elif tool == "launchctl":
            verb, target = args[1], args[-1]
            if verb == "print":
                code = 0 if target.split("/")[-1] in self.loaded else 1
            elif verb == "bootstrap":
                self.loaded.add(Path(target).stem)
                if Path(target).stem == autostart.POSTGRES:
                    self.pid.write_text("1")
            elif verb == "bootout":
                self.loaded.discard(target.split("/")[-1])
                if target.endswith(autostart.POSTGRES):
                    self.pid.unlink(missing_ok=True)
        elif tool == "pg_ctl":
            if "status" in args:
                code = 0 if self.pid.exists() else 3
            elif "stop" in args:
                self.pid.unlink()
            elif "start" in args:
                self.pid.write_text("1")
        return SimpleNamespace(returncode=code)

    def privileged(self):
        return [c for c in self.calls if c[0] == "sudo"]


def make_host(tmp_path, name="omni", **mac):
    root, home = tmp_path / name, tmp_path / "home"
    state = root / ".omni-local"
    for directory in (state / "api/bin", state / "postgres", home / "Library/LaunchAgents",
                      tmp_path / "LaunchDaemons"):
        directory.mkdir(parents=True, exist_ok=True)
    (state / "api/bin/python").write_text("")
    (state / "postgres/PG_VERSION").write_text("17")
    fake = Mac(state, **mac)
    return autostart.Host(root=root, state=state, home=home, bindir=Path("/pg/bin"),
                          daemon_dir=tmp_path / "LaunchDaemons", run=fake, uid=501, user="someone",
                          sleep=lambda _: None), fake


def read(host, label):
    return plistlib.loads(host.plist(label).read_bytes())


def login_schedule(host):
    path = host.home / "Library/LaunchAgents" / f"{autostart.CLASSIFIER}.plist"
    path.write_bytes(plistlib.dumps({"ProgramArguments": [str(host.state / "api/bin/python")]}))
    return path


def test_on_installs_boot_services_that_run_as_the_account(tmp_path):
    host, mac = make_host(tmp_path)
    mac.pid.write_text("1")                      # started by hand during the install
    agent = login_schedule(host)
    autostart.enable(host, environ={"ATMA_PORT": "9000", "ATMA_TLS_CERT": "/tls/server.pem",
                                    "ATMA_TOKEN": "secret", "ATMA_DATABASE_URL": "postgresql://u:p@h/d"})

    assert autostart.installed(host) == list(autostart.LABELS)
    for label in autostart.LABELS:
        spec = read(host, label)
        assert spec["UserName"] == "someone" and spec["RunAtLoad"] is True
        assert spec["WorkingDirectory"] == str(host.root)
    assert read(host, autostart.POSTGRES)["ProgramArguments"][0] == "/pg/bin/postgres"
    bridge = read(host, autostart.BRIDGE)
    assert bridge["ProgramArguments"][-3:] == ["serve", "--transport", "streamable-http"]
    assert bridge["EnvironmentVariables"]["ATMA_PORT"] == "9000"
    assert not {"ATMA_TOKEN", "ATMA_DATABASE_URL"} & set(bridge["EnvironmentVariables"])
    assert read(host, autostart.CLASSIFIER)["StartCalendarInterval"] == {"Hour": 3, "Minute": 0}
    assert not agent.exists()                    # replaced by the daemon
    # The hand-started database is stopped before launchd takes it over.
    flat = [" ".join(c) for c in mac.calls]
    stopped = next(i for i, c in enumerate(flat) if c.startswith("/pg/bin/pg_ctl") and " stop" in c)
    booted = next(i for i, c in enumerate(flat) if "bootstrap" in c)
    assert stopped < booted and mac.loaded == set(autostart.LABELS)


def test_on_twice_changes_nothing_and_keeps_bridge_settings(tmp_path):
    host, mac = make_host(tmp_path)
    autostart.enable(host, environ={"ATMA_PORT": "9000"})
    mac.calls.clear()
    autostart.enable(host, environ={})
    assert not mac.privileged()
    assert read(host, autostart.BRIDGE)["EnvironmentVariables"]["ATMA_PORT"] == "9000"


def test_off_removes_the_services_and_leaves_the_database_running_by_hand(tmp_path):
    host, mac = make_host(tmp_path)
    autostart.enable(host, environ={})
    autostart.disable(host, restart=True)
    assert not list(host.daemon_dir.iterdir()) and not mac.loaded
    assert mac.pid.exists() and "start" in mac.calls[-1]


def test_off_without_boot_services_never_asks_for_sudo(tmp_path):
    host, mac = make_host(tmp_path)
    autostart.disable(host, restart=True)
    assert mac.calls == []


def test_without_sudo_nothing_changes(tmp_path):
    host, mac = make_host(tmp_path, sudo=False)
    mac.pid.write_text("1")
    agent = login_schedule(host)
    with pytest.raises(SystemExit, match="Nothing was changed"):
        autostart.enable(host, environ={})
    assert mac.pid.exists() and agent.exists() and not list(host.daemon_dir.iterdir())


def test_another_installations_services_are_left_alone(tmp_path):
    first, _ = make_host(tmp_path, "first")
    autostart.enable(first, environ={})
    second, mac = make_host(tmp_path, "second")
    with pytest.raises(SystemExit, match="another installation"):
        autostart.enable(second, environ={})
    autostart.disable(second)
    assert autostart.installed(first) == list(autostart.LABELS) and mac.calls == []


@pytest.mark.parametrize("on", [True, False])
def test_uninstall_honours_the_setting(tmp_path, on):
    host, mac = make_host(tmp_path)
    if on:
        autostart.enable(host, environ={})
    else:
        mac.pid.write_text("1")
    mac.calls.clear()
    inst = uninstall.Install(root=host.root, state=host.state, home=host.home, bindir=host.bindir,
                             daemon_dir=host.daemon_dir, run=mac, uid=501)
    for step in uninstall.plan(inst):
        if step.do:
            step.do()
    assert not list(host.daemon_dir.iterdir()) and not mac.pid.exists() and not mac.loaded
    assert bool(mac.privileged()) is on


def plan(tmp_path, applied, **keys):
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    return local.plan_install(
        "atma", root=root, state=root / ".omni-local", uv="uv", bindir=Path("/pg/bin"), env={},
        platform_name=keys.pop("platform_name", "darwin"), autostart_installer=applied.append, **keys)


def run_setting_steps(steps):
    for step in steps:
        if step.name in ("autostart", "write_install_state"):
            step.do()


def test_install_records_the_setting_and_a_rerun_keeps_it(tmp_path):
    applied = []
    state = tmp_path / "repo/.omni-local"

    def recorded():
        return install_profile.read_install_state(tmp_path / "repo", state=state).autostart

    run_setting_steps(plan(tmp_path, applied))                    # new install: off
    assert applied == [False] and recorded() is False
    run_setting_steps(plan(tmp_path, applied, autostart=True))
    run_setting_steps(plan(tmp_path, applied))                    # no flag: keep it
    assert applied == [False, True, True] and recorded() is True
    run_setting_steps(plan(tmp_path, applied, autostart=False))
    assert applied[-1] is False and recorded() is False


def test_autostart_is_macos_only(tmp_path):
    with pytest.raises(SystemExit, match="macOS"):
        plan(tmp_path, [], autostart=True, platform_name="linux")
    assert "autostart" not in [s.name for s in plan(tmp_path, [], platform_name="linux")]

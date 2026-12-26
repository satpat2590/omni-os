"""./install.sh uninstall: remove this checkout's installation, keeping data unless --purge."""
import io
import os
import plistlib
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import uninstall  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the macOS installation layout")


class Fake:
    """Stands in for launchctl, pg_ctl and pg_dump; records every command."""

    def __init__(self, cluster):
        self.cluster, self.calls = cluster, []

    def __call__(self, args, **kwargs):
        tool = Path(args[0]).name
        self.calls.append([tool, *args[1:]])
        if tool == "pg_ctl" and "stop" in args:
            (self.cluster / "postmaster.pid").unlink(missing_ok=True)
        if tool == "pg_ctl" and "start" in args:
            (self.cluster / "postmaster.pid").write_text("1")
        if tool == "pg_dump":
            assert (self.cluster / "postmaster.pid").exists(), "pg_dump needs the cluster running"
            Path(args[args.index("-f") + 1]).write_text("dump of " + args[args.index("-d") + 1])


def app(home, name, identifier, checkout):
    contents = home / "Applications" / f"{name}.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": identifier,
                                                          "OmniCheckout": str(checkout)}))
    return contents.parent


@pytest.fixture
def installed(tmp_path):
    root, home = tmp_path / "omni", tmp_path / "home"
    state = root / ".omni-local"
    for d in ("api/bin", "base/bin", "nlp", "classifier_cache", "postgres", "socket"):
        (state / d).mkdir(parents=True)
    (state / "postgres/PG_VERSION").write_text("17")
    (state / "postgres/postmaster.pid").write_text("1")
    (state / "classifier.json").write_text('{"key": "sk-test"}')
    (state / "registry.json").write_text("{}")
    (state / "OmniDesktop").write_text("binary")
    (state / "jobs.lock").write_text("")
    (root / "atma/bin").mkdir(parents=True)
    (root / "atma/bin/atma").write_text("#!/bin/sh\n")
    agents = home / "Library/LaunchAgents"
    agents.mkdir(parents=True)
    (agents / f"{uninstall.SCHEDULE_LABEL}.plist").write_bytes(plistlib.dumps(
        {"Label": uninstall.SCHEDULE_LABEL, "ProgramArguments": [str(state / "api/bin/python"), "classifier.py"]}))
    app(home, "Omni", "dev.omni.platform", root)
    app(home, "Atma", "dev.omni.atma", tmp_path / "another-checkout")
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/atma").symlink_to(root / "atma/bin/atma")
    fake = Fake(state / "postgres")
    inst = uninstall.Install(root=root, state=state, home=home, bindir=Path("/pg/bin"), run=fake, uid=501,
                               daemon_dir=tmp_path / "LaunchDaemons")
    return inst, fake


def apply(steps):
    for step in steps:
        if step.do:
            step.do()


def test_uninstall_removes_programs_and_keeps_data(installed):
    inst, fake = installed
    steps = uninstall.plan(inst)
    said = "\n".join(s.say for s in steps)
    assert "another-checkout" in said and "Keep your data" in said
    apply(steps)
    state, home = inst.state, inst.home
    assert sorted(p.name for p in state.iterdir()) == ["classifier.json", "postgres", "registry.json", "socket"]
    assert (state / "postgres/PG_VERSION").exists() and not (state / "postgres/postmaster.pid").exists()
    assert not (home / "Library/LaunchAgents" / f"{uninstall.SCHEDULE_LABEL}.plist").exists()
    assert not (home / "Applications/Omni.app").exists()
    assert (home / "Applications/Atma.app").exists()              # built from another checkout
    assert not (home / ".local/bin/atma").is_symlink()
    assert (inst.root / "atma/bin/atma").exists()                 # the code stays
    assert fake.calls == [["launchctl", "bootout", f"gui/501/{uninstall.SCHEDULE_LABEL}"],
                          ["pg_ctl", "-D", str(state / "postgres"), "-m", "fast", "stop"]]
    apply(uninstall.plan(inst))                                   # running it again is harmless


def test_purge_backs_up_then_deletes_everything(installed, tmp_path):
    inst, fake = installed
    backup = tmp_path / "backups" / "omni-os-backup"
    apply(uninstall.plan(inst, purge=True, backup=backup))
    assert not inst.state.exists() and inst.root.exists()
    assert sorted(p.name for p in backup.iterdir()) == ["atma.dump", "classifier.json", "omni.dump", "registry.json"]
    assert (backup / "atma.dump").read_text() == "dump of atma"
    assert (backup / "classifier.json").read_text() == '{"key": "sk-test"}'
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in backup.iterdir()} == {0o600}
    tools = [c[0] for c in fake.calls]
    assert tools == ["launchctl", "pg_dump", "pg_dump", "pg_ctl"]


def test_purge_starts_a_stopped_cluster_to_back_it_up(installed, tmp_path):
    inst, fake = installed
    (inst.cluster / "postmaster.pid").unlink()
    apply(uninstall.plan(inst, purge=True, backup=tmp_path / "b"))
    steps = [(c[0], c[-1]) for c in fake.calls if c[0] != "launchctl"]
    assert steps == [("pg_ctl", "start"), ("pg_dump", str(tmp_path / "b/atma.dump")),
                     ("pg_dump", str(tmp_path / "b/omni.dump")), ("pg_ctl", "stop")]


def test_a_schedule_or_link_from_elsewhere_is_left_alone(installed, tmp_path):
    inst, fake = installed
    plist = inst.home / "Library/LaunchAgents" / f"{uninstall.SCHEDULE_LABEL}.plist"
    plist.write_bytes(plistlib.dumps({"ProgramArguments": [str(tmp_path / "other/.omni-local/api/bin/python")]}))
    link = inst.home / ".local/bin/atma"
    link.unlink()
    link.symlink_to(tmp_path / "other/atma/bin/atma")
    apply(uninstall.plan(inst))
    assert plist.exists() and link.is_symlink()
    assert not any(c[0] == "launchctl" for c in fake.calls)


def test_refusals(installed, tmp_path):
    inst, _ = installed
    inst.state = tmp_path / "elsewhere"
    with pytest.raises(SystemExit, match="not this checkout"):
        uninstall.plan(inst)
    inst.state, inst.bindir = inst.root / ".omni-local", None
    with pytest.raises(SystemExit, match="pg_dump"):
        uninstall.plan(inst, purge=True, backup=tmp_path / "b")
    with pytest.raises(SystemExit, match="pg_ctl"):
        uninstall.plan(inst)
    with pytest.raises(SystemExit, match="--yes"):
        uninstall.confirmed(True, False, stream=io.StringIO())
    assert uninstall.confirmed(False, False, stream=io.StringIO())
    assert uninstall.confirmed(True, True, stream=io.StringIO())


def test_nothing_installed_is_a_no_op(tmp_path):
    root = tmp_path / "fresh"
    root.mkdir()
    inst = uninstall.Install(root=root, state=root / ".omni-local", home=tmp_path / "h", run=None,
                               daemon_dir=tmp_path / "LaunchDaemons")
    steps = uninstall.plan(inst)
    assert [s.do for s in steps] == [None] and "Keep the code" in steps[0].say

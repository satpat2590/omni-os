"""The home-lab controller (scripts/lab/lab.py): inventory, probes and the mesh scripts."""
import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "lab"))
import lab  # noqa: E402

KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA alice@pc"
KEY_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB bob@laptop"
CONTROLLER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC omni-lab-controller"


def setup_output(os_name="windows", address="192.0.2.10", user="alice", key=KEY_A):
    return ("omni-lab: trusted keys: 1 (1 new)\r\n\r\n--- omni-lab host ---\r\n"
            f"os: {os_name}\r\nhostname: PC\r\nuser: {user}\r\naddress: {address}\r\n"
            f"hardware-address: AA-BB-CC-DD-EE-FF (Ethernet)\r\npublic-key: {key}\r\n--- end ---\r\n")


def test_setup_output_becomes_an_inventory_entry():
    host = lab.host_from_setup("lab-win1", setup_output())
    assert (host.name, host.os, host.address, host.user, host.key) == ("lab-win1", "windows", "192.0.2.10",
                                                                       "alice", KEY_A)
    assert host.hardware == "AA-BB-CC-DD-EE-FF (Ethernet)"
    block = host.block()
    assert "Host lab-win1\n  HostName 192.0.2.10\n  User alice\n  HostKeyAlias lab-win1\n" in block


@pytest.mark.parametrize("name,text,message", [
    ("win1", setup_output(), "lab-"),
    ("lab-x", "no section here", "paste the setup script's whole output"),
    ("lab-x", setup_output(os_name="beos"), "Unknown os"),
    ("lab-x", setup_output(key="not a key"), "SSH public key"),
    ("lab-x", setup_output(address="1.2.3.4 ProxyCommand=evil"), "characters"),
    ("lab-x", setup_output(user="a b"), "characters"),
])
def test_bad_setup_output_is_refused(name, text, message):
    with pytest.raises(ValueError, match=message):
        lab.host_from_setup(name, text)


def test_inventory_round_trips_and_upserts():
    win = lab.host_from_setup("lab-win2", setup_output())
    ubuntu = lab.host_from_setup("lab-ubuntu2", setup_output("linux", user="bob", key=KEY_B))  # same address
    text = lab.render([win, ubuntu])
    assert lab.load(text) == [win, ubuntu]
    moved = lab.Host("lab-win2", "windows", "192.0.2.99", "alice", KEY_A)
    assert [h.address for h in lab.upsert([win, ubuntu], moved)] == ["192.0.2.99", "192.0.2.10"]
    assert [h.name for h in lab.upsert([win], ubuntu)] == ["lab-win2", "lab-ubuntu2"]


def test_include_goes_first_exactly_once():
    assert lab.include_first("") == "Include omni-lab.conf\n"
    assert lab.include_first("Host x\n  User y\nInclude omni-lab.conf\n") == \
        "Include omni-lab.conf\nHost x\n  User y\n"


def test_probes():
    posix = lab.probe_command("linux")
    assert "uname" in posix and "pg_config" in posix
    windows = lab.probe_command("windows")
    script = base64.b64decode(windows.split()[-1]).decode("utf-16-le")
    assert windows.startswith("powershell -NoProfile") and "'python'" in script and "'python3'" not in script


@pytest.mark.skipif(os.name == "nt", reason="runs the POSIX mesh script")
def test_posix_mesh_installs_keys_and_inventory_once(tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh/authorized_keys").write_text(KEY_A.replace("alice@pc", "old comment") + "\n")
    (home / ".ssh/config").write_text("Host github.com\n  User git\n")
    hosts = [lab.host_from_setup("lab-win1", setup_output()),
             lab.host_from_setup("lab-laptop", setup_output("linux", user="bob", key=KEY_B))]
    script = lab.mesh_posix([CONTROLLER, KEY_A, KEY_B], lab.render(hosts))
    for _ in range(2):
        done = subprocess.run(["sh", "-s"], input=script, text=True, capture_output=True,
                              env={**os.environ, "HOME": str(home)})
        assert done.returncode == 0 and "mesh: ok" in done.stdout, done.stderr
    keys = (home / ".ssh/authorized_keys").read_text().splitlines()
    assert len(keys) == 3 and keys[0].endswith("old comment")          # matched on the key, not the comment
    assert lab.load((home / ".ssh/omni-lab.conf").read_text()) == hosts
    assert (home / ".ssh/config").read_text() == "Include omni-lab.conf\nHost github.com\n  User git\n"
    assert oct((home / ".ssh/authorized_keys").stat().st_mode & 0o777) == "0o600"


def test_windows_mesh_script_carries_keys_and_inventory():
    inventory = lab.render([lab.host_from_setup("lab-win1", setup_output())])
    script = lab.mesh_windows([CONTROLLER, KEY_A], inventory)
    assert CONTROLLER in script and KEY_A in script and "Host lab-win1" in script
    assert "administrators_authorized_keys" in script and "S-1-5-32-544" in script
    for opener in ("@'\n", "\n'@"):
        assert script.count(opener) == 2                                # both here-strings open and close
    decoded = base64.b64decode(lab.powershell(script).split()[-1]).decode("utf-16-le")
    assert decoded == script

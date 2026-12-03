"""Run the Omni OS home lab from one controller machine.

    python3 scripts/lab/lab.py init                  # inventory file + the command to run on each machine
    python3 scripts/lab/lab.py add lab-win1 < out    # register a machine from its setup script's output
    python3 scripts/lab/lab.py check                 # who answers, which OS, which tools are installed
    python3 scripts/lab/lab.py mesh                  # every machine trusts every key and knows every name

The inventory is ~/.ssh/omni-lab.conf: plain ssh config (`Host lab-*` blocks), included from
~/.ssh/config, so `ssh lab-win1` works everywhere it has been copied. Machine names, addresses and
accounts live only there, never in the repository. `mesh` copies the file and the lab's public keys
to every machine that answers, which is what lets each machine SSH to every other.

Each block keeps its OS and public key in comments, so a machine that is off, or booted into its
other OS, still gets trusted. Two OSes on one dual-boot machine share an address: give each its own
name (`lab-win2`, `lab-ubuntu2`). Each name pins its own host key (HostKeyAlias), so whichever OS is
not booted shows as down instead of tripping a host-key warning.

Standard library only (Python 3.9+), and it shells out to the system `ssh`.
"""
import argparse
import base64
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

SSH_DIR = Path.home() / ".ssh"
INVENTORY = SSH_DIR / "omni-lab.conf"
INCLUDE = "Include omni-lab.conf"
NAME = re.compile(r"^lab-[a-z0-9][a-z0-9-]{0,30}$")
KEY = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+) [A-Za-z0-9+/=]+( .*)?$")
OSES = ("windows", "linux", "darwin")
TOOLS = ("uv", "git", "python3", "pg_config", "node", "npm")


@dataclass
class Host:
    name: str
    os: str
    address: str
    user: str
    key: str = ""
    hardware: str = ""

    def block(self):
        lines = [f"# >>> {self.name}", f"# os: {self.os}"]
        if self.hardware:
            lines.append(f"# hardware-address: {self.hardware}")
        if self.key:
            lines.append(f"# public-key: {self.key}")
        lines += [f"Host {self.name}", f"  HostName {self.address}", f"  User {self.user}",
                  f"  HostKeyAlias {self.name}", "  StrictHostKeyChecking accept-new", "  ConnectTimeout 5",
                  f"# <<< {self.name}"]
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- inventory

def parse_setup(text):
    """The `--- omni-lab host ---` section a setup script prints, as a dict."""
    match = re.search(r"--- omni-lab host ---\n(.*?)--- end ---", text.replace("\r\n", "\n"), re.S)
    if not match:
        raise ValueError("No '--- omni-lab host ---' section: paste the setup script's whole output")
    fields = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    missing = [k for k in ("os", "user", "address", "public-key") if not fields.get(k)]
    if missing:
        raise ValueError(f"The setup output is missing: {', '.join(missing)}")
    return fields


def host_from_setup(name, text):
    if not NAME.match(name):
        raise ValueError("Name machines lab-<something>: lowercase letters, digits and dashes")
    fields = parse_setup(text)
    if fields["os"] not in OSES:
        raise ValueError(f"Unknown os {fields['os']!r}")
    if not KEY.match(fields["public-key"]):
        raise ValueError("The public key doesn't look like an SSH public key")
    if not re.match(r"^[A-Za-z0-9.:-]+$", fields["address"]) or not re.match(r"^[A-Za-z0-9._@-]+$", fields["user"]):
        raise ValueError("The address or user name has characters ssh config can't hold")
    return Host(name, fields["os"], fields["address"], fields["user"], fields["public-key"],
                fields.get("hardware-address", ""))


def load(text):
    """Hosts in inventory order, from the blocks `Host.block` writes."""
    hosts = []
    for name, body in re.findall(r"^# >>> (\S+)\n(.*?)^# <<< \1$", text, re.S | re.M):
        meta = dict(re.findall(r"^# ([a-z-]+): (.*)$", body, re.M))
        conf = dict(re.findall(r"^\s+(HostName|User) (\S+)$", body, re.M))
        hosts.append(Host(name, meta.get("os", ""), conf.get("HostName", ""), conf.get("User", ""),
                          meta.get("public-key", ""), meta.get("hardware-address", "")))
    return hosts


def render(hosts):
    header = ("# Omni OS home lab, managed by scripts/lab/lab.py on the controller and copied to every\n"
              "# machine by `lab.py mesh`. Edit it on the controller only.\n\n")
    return header + "\n".join(h.block() for h in hosts)


def upsert(hosts, host):
    return [host if h.name == host.name else h for h in hosts] if any(h.name == host.name for h in hosts) \
        else hosts + [host]


def include_first(config_text):
    """~/.ssh/config with the Include line first (ssh applies the first value it reads)."""
    lines = [l for l in config_text.splitlines() if l.strip() != INCLUDE]
    return "\n".join([INCLUDE, *lines]).rstrip("\n") + "\n"


# ---------------------------------------------------------------- talking to machines

def ssh(name, command, *, stdin=None, timeout=60):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", name, command], input=stdin, capture_output=True,
                          text=True, timeout=timeout)


def powershell(script):
    """A command line that runs `script` in Windows PowerShell, whatever the SSH shell is."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    return f"powershell -NoProfile -NonInteractive -EncodedCommand {encoded}"


def probe_command(os_name):
    if os_name == "windows":
        tools = ",".join(f"'{t}'" for t in TOOLS).replace("'python3'", "'python'")
        return powershell(
            "$v = [Environment]::OSVersion.Version; "
            "Write-Output \"system: windows $($v.Major).$($v.Minor).$($v.Build) $env:PROCESSOR_ARCHITECTURE\"; "
            f"foreach ($t in @({tools})) {{ if (Get-Command $t -ErrorAction SilentlyContinue) {{ Write-Output \"tool: $t\" }} }}")
    tools = " ".join(TOOLS)
    probe = ("echo \"system: $(uname -s | tr A-Z a-z) $(uname -r) $(uname -m)\"; "
             f"for t in {tools}; do command -v $t >/dev/null 2>&1 && echo \"tool: $t\"; done; true")
    # A login shell, so PATH matches what an install in a terminal would see (Homebrew, uv, nvm).
    return f"exec \"${{SHELL:-/bin/sh}}\" -lc '{probe}'"


def check(host):
    try:
        done = ssh(host.name, probe_command(host.os), timeout=30)
    except subprocess.TimeoutExpired:
        return {"name": host.name, "up": False, "why": "timed out"}
    if done.returncode != 0:
        why = (done.stderr.strip().splitlines() or ["no answer"])[-1]
        if "Host key verification failed" in done.stderr or "REMOTE HOST IDENTIFICATION" in done.stderr:
            why = "a different host key: the other OS may be booted"
        return {"name": host.name, "up": False, "why": why}
    out = done.stdout
    system = (re.search(r"^system: (.*)$", out, re.M) or [None, "?"])[1].strip()
    tools = [t.replace("python", "python3") if t == "python" else t for t in re.findall(r"^tool: (\S+)", out, re.M)]
    return {"name": host.name, "up": True, "system": system, "tools": tools}


def mesh_posix(keys, inventory):
    """A sh script: trust each key once, install the inventory, and include it from ~/.ssh/config."""
    key_lines = "\n".join(keys)
    return f"""set -eu
umask 077
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
auth="$HOME/.ssh/authorized_keys"
touch "$auth" "$HOME/.ssh/config"
chmod 600 "$auth" "$HOME/.ssh/config"
while IFS= read -r key; do
    [ -n "$key" ] || continue
    body=$(printf '%s\\n' "$key" | awk '{{print $2}}')
    awk -v b="$body" '$2 == b {{found=1}} END {{exit !found}}' "$auth" || printf '%s\\n' "$key" >> "$auth"
done <<'OMNI_LAB_KEYS'
{key_lines}
OMNI_LAB_KEYS
cat > "$HOME/.ssh/omni-lab.conf" <<'OMNI_LAB_INVENTORY'
{inventory.rstrip()}
OMNI_LAB_INVENTORY
grep -vx '{INCLUDE}' "$HOME/.ssh/config" > "$HOME/.ssh/config.omni-lab" || true
{{ echo '{INCLUDE}'; cat "$HOME/.ssh/config.omni-lab"; }} > "$HOME/.ssh/config"
rm -f "$HOME/.ssh/config.omni-lab"
echo "mesh: ok"
"""


def mesh_windows(keys, inventory):
    """The PowerShell twin of mesh_posix. Administrators' keys go in the machine-wide file sshd reads for them."""
    key_lines = "\n".join(keys)
    return f"""$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$keys = @'
{key_lines}
'@ -split "`n" | ForEach-Object {{ $_.Trim() }} | Where-Object {{ $_ }}
$admin = (whoami /groups) -match 'S-1-5-32-544'
if ($admin) {{ $auth = Join-Path $env:ProgramData 'ssh\\administrators_authorized_keys' }}
else {{ $auth = Join-Path $env:USERPROFILE '.ssh\\authorized_keys' }}
$dir = Join-Path $env:USERPROFILE '.ssh'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$have = @()
if (Test-Path $auth) {{ $have = @(Get-Content $auth | Where-Object {{ $_.Trim() }}) }}
foreach ($k in $keys) {{
    $body = ($k -split ' ')[1]
    if (-not ($have | Where-Object {{ ($_ -split ' ')[1] -eq $body }})) {{ $have += $k }}
}}
[System.IO.File]::WriteAllLines($auth, [string[]]$have, $utf8)
if ($admin) {{ icacls $auth /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F' | Out-Null }}
$inventory = @'
{inventory.rstrip()}
'@
[System.IO.File]::WriteAllText((Join-Path $dir 'omni-lab.conf'), ($inventory -replace "`r?`n", "`n") + "`n", $utf8)
$config = Join-Path $dir 'config'
$lines = @()
if (Test-Path $config) {{ $lines = @(Get-Content $config | Where-Object {{ $_.Trim() -ne '{INCLUDE}' }}) }}
[System.IO.File]::WriteAllLines($config, [string[]](@('{INCLUDE}') + $lines), $utf8)
Write-Output 'mesh: ok'
"""


def mesh(hosts, controller_key):
    keys = [controller_key] + [h.key for h in hosts if h.key]
    inventory = render(hosts)
    results = {}
    for host in hosts:
        if host.os == "windows":
            done = ssh(host.name, powershell(mesh_windows(keys, inventory)), timeout=120)
        else:
            done = ssh(host.name, "sh -s", stdin=mesh_posix(keys, inventory), timeout=120)
        results[host.name] = "ok" if done.returncode == 0 and "mesh: ok" in done.stdout else \
            (done.stderr.strip().splitlines() or ["failed"])[-1]
    return results


# ---------------------------------------------------------------- commands

def controller_key():
    path = SSH_DIR / "id_ed25519.pub"
    if not path.exists():
        raise SystemExit(f"No {path}. Create the controller's key: ssh-keygen -t ed25519 -C omni-lab-controller")
    return path.read_text().strip()


def read_inventory():
    return load(INVENTORY.read_text()) if INVENTORY.exists() else []


def write_inventory(hosts):
    SSH_DIR.mkdir(mode=0o700, exist_ok=True)
    INVENTORY.write_text(render(hosts))
    INVENTORY.chmod(0o600)
    config = SSH_DIR / "config"
    config.write_text(include_first(config.read_text() if config.exists() else ""))
    config.chmod(0o600)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the inventory and print each machine's setup command")
    add = sub.add_parser("add", help="register a machine from its setup output (stdin or --file)")
    add.add_argument("name")
    add.add_argument("--file", type=Path)
    rm = sub.add_parser("remove", help="forget a machine")
    rm.add_argument("name")
    sub.add_parser("hosts", help="list the inventory")
    sub.add_parser("check", help="reach every machine and report its OS and tools")
    sub.add_parser("mesh", help="copy keys and the inventory to every machine that answers")
    args = parser.parse_args(argv)

    if args.command == "init":
        key = controller_key()
        write_inventory(read_inventory())
        print(f"Inventory: {INVENTORY}\n")
        print("On each Windows PC, in PowerShell opened with Run as administrator:")
        print(f'  powershell -ExecutionPolicy Bypass -File setup-windows.ps1 -AuthorizedKey "{key}"\n')
        print("On each Linux or Mac machine, as the account the lab should use:")
        print(f'  sh setup-unix.sh "{key}"\n')
        print("Then paste each machine's output into: python3 scripts/lab/lab.py add lab-<name>")
    elif args.command == "add":
        text = args.file.read_text() if args.file else sys.stdin.read()
        try:
            host = host_from_setup(args.name, text)
        except ValueError as error:
            raise SystemExit(str(error))
        write_inventory(upsert(read_inventory(), host))
        print(f"Added {host.name}: {host.os} {host.user}@{host.address}. Next: lab.py mesh, then lab.py check")
    elif args.command == "remove":
        write_inventory([h for h in read_inventory() if h.name != args.name])
    elif args.command == "hosts":
        for h in read_inventory():
            print(f"{h.name:<16} {h.os:<8} {h.user}@{h.address}  {h.hardware}")
    elif args.command == "check":
        for h in read_inventory():
            r = check(h)
            detail = f"{r['system']}  tools: {', '.join(r['tools']) or 'none'}" if r["up"] else f"down ({r['why']})"
            print(f"{r['name']:<16} {detail}")
    elif args.command == "mesh":
        hosts = read_inventory()
        if not hosts:
            raise SystemExit("No machines yet: lab.py add lab-<name> first")
        for name, result in mesh(hosts, controller_key()).items():
            print(f"{name:<16} {result}")


if __name__ == "__main__":
    main()

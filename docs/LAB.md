# Home lab

A handful of machines on one home network, running Windows, macOS and Linux, used to test Omni OS
installs on every system it supports. One machine is the **controller**: it keeps the inventory
and drives the others over SSH. After setup, every machine can also SSH to every other by name
(`ssh lab-win1`).

Nothing about your machines goes in this repository. The inventory is `~/.ssh/omni-lab.conf` on
the controller, an ordinary ssh config file, and `lab.py mesh` copies it to the other machines.

## Set up

1. **Controller.** Give it a key (`ssh-keygen -t ed25519 -C omni-lab-controller`) if it has none,
   then run `python3 scripts/lab/lab.py init`. It creates the inventory and prints the exact
   command for each machine, with the controller's key filled in.
2. **Each machine.** Copy `scripts/lab/` over (a USB stick, a download, or a shared folder) and
   run the printed command:
   - Windows: open PowerShell with **Run as administrator**, signed in as the account the lab
     should use, and run `setup-windows.ps1`. It installs and starts the OpenSSH Server, opens
     port 22 on private networks only, and makes PowerShell the SSH shell. If it warns that your
     home network is marked Public, run the `Set-NetConnectionProfile` command it prints.
   - Linux or macOS: run `sh setup-unix.sh` as the lab account (not root). It installs
     openssh-server on Linux (apt or dnf) and turns on Remote Login on macOS. On macOS, check
     that **System Settings → General → Sharing → Remote Login** allows this account.

   Each run gives that machine its own key and ends with a `--- omni-lab host ---` section.
3. **Register it.** On the controller, paste that section into
   `python3 scripts/lab/lab.py add lab-<name>` (or save it and pass `--file`).
4. **Connect everything.** `lab.py mesh` makes every machine trust every lab key and gives each the
   inventory. `lab.py check` shows which machines answer, their OS and architecture, and which of
   the tools Omni OS needs (`uv`, `git`, `python3`, PostgreSQL's `pg_config`, `node`, `npm`) each one has.
5. **Keys only.** Once `check` reaches a machine, rerun its setup script with `-DisablePasswords`
   (Windows) or `--disable-passwords` (Linux, macOS) so SSH stops accepting passwords.

## Addresses

Give each machine a **DHCP reservation** in your router, using the hardware address the setup
script printed, so its address never changes. Turn off private or random Wi-Fi addresses for the
home network on each machine first, or the hardware address changes and the reservation is lost:
Windows (Wi-Fi properties → Random hardware addresses), macOS (Wi-Fi details → Private Wi-Fi
address), Ubuntu (the connection's Identity → Cloned address, left empty). A wired connection
avoids the question.

## A machine that dual-boots

Both systems share one network card, so they get the same reserved address. Register each under
its own name (`lab-win2` and `lab-ubuntu2`) with the same address. Each name pins its own host key,
so `check` reports the system that isn't booted as down ("the other OS may be booted") rather
than raising a host-key warning, and `mesh` still trusts its key from the inventory.

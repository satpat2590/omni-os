# Install Omni

Omni has two parts: a **host** that stores your data, and **clients** that connect to it.

## Host or client

| Role | What you install | Where |
|---|---|---|
| Host | Python services, private PostgreSQL, Atma bridge | The machine that keeps your data |
| Client | Browser PWA, or Omni Desktop | Any supported device that can reach the host |

A client never needs the host installer. Pair it with a code from the host.

## Host prerequisites

| OS | Need |
|---|---|
| macOS | Xcode Command Line Tools, [uv](https://docs.astral.sh/uv/), PostgreSQL 16+, Python 3 |
| Linux | uv, PostgreSQL 16+ server tools (`pg_ctl`, `initdb`), Python 3, `python3` on PATH |
| Windows | uv, PostgreSQL 16+, Python 3. Use `.\install.ps1` |

Node 22+ is needed to build the web app (`./install.sh update`). Local NLP models need an **arm64** CPU or an **x86_64** CPU with AVX2. Other CPUs: `./install.sh install --static-only`.

## Install the host

```bash
git clone https://github.com/satpat2590/omni-os.git
cd omni-os
./install.sh check          # Windows: .\install.ps1 check
./install.sh                # Windows: .\install.ps1
./install.sh update         # build the web app the bridge serves
```

The installer uses `uv` for Python 3.12 venvs, creates `.omni-local/`, and registers the Atma bridge and daily 03:00 classifier services:

- macOS: boot LaunchDaemons `dev.omni.atma-postgres`, `dev.omni.atma-bridge`, and `dev.omni.atma-classifier` by default (asks for `sudo`; pass `./install.sh --no-autostart` for user LaunchAgents instead, or toggle later with `./install.sh autostart on|off|status`)
- Linux: `systemctl --user` units `omni-atma-bridge.service` and `omni-atma-classifier.timer`
- Windows: Task Scheduler jobs `Omni Atma Bridge` and `Omni Atma Classifier`

The bridge listens on `http://127.0.0.1:8765` by default. macOS also builds Atma.app and Omni.app.

## Clients

- Browser: open `http://127.0.0.1:8765/app/` on the host, or the host URL from another device.
- Desktop: [latest release](https://github.com/satpat2590/omni-os/releases/latest) — macOS `.dmg`/`.app`, Windows `.msi`/`.exe`, Linux `.AppImage`/`.deb`. Builds are unsigned; the OS will warn on first open. Code signing is an owner step.
- Phone: install the PWA from the browser. Native iOS/Android packages are unsigned CI scaffolds, not store builds.

Desktop stores the host credential in the OS keychain, accepts a custom bridge URL, and can pin a private LAN CA fingerprint.

## Upgrade

```bash
git pull
./install.sh update
```

On Windows use `.\install.ps1 update`. `web/dist` is served directly from disk; restart the bridge service when Python or bridge code changed.

## Uninstall

```bash
./install.sh uninstall           # keep databases and settings
./install.sh uninstall --purge   # back up, then delete them
```

The checkout itself is never deleted.

## Unsupported hosts

- 32-bit OS, Windows before 10, macOS before 13
- CPUs other than arm64 and AVX2 x86_64, unless you install `--static-only`
- Running the installer as root or Administrator

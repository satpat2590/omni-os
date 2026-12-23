<p align="center">
  <img src="docs/assets/omni-logo.svg" alt="Omni" width="640">
</p>

<h3 align="center">Color your soul.</h3>

<p align="center">
  Omni turns what you do every day into a living tree of who you're becoming.<br>
  It runs on your own computer, and your data stays there.
</p>

<p align="center">
  <a href="https://github.com/satpat2590/omni-os/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/satpat2590/omni-os?style=flat-square&color=c8fa84&labelColor=101110"></a>
  <a href="https://github.com/satpat2590/omni-os/actions/workflows/ci.yml"><img alt="CI status" src="https://img.shields.io/github/actions/workflow/status/satpat2590/omni-os/ci.yml?branch=main&style=flat-square&label=ci&labelColor=101110"></a>
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-fb923c?style=flat-square&labelColor=101110">
</p>

<p align="center">
  <a href="#get-started">Get started</a> ·
  <a href="#the-soul-tree">The Soul Tree</a> ·
  <a href="#release-notes">Release notes</a> ·
  <a href="docs/README.md">Docs</a>
</p>

![A Soul Tree in Omni: four glowing branches, Mental, Physical, Social and Financial, growing from one root, with points on each skill](docs/assets/soul-tree.jpg)

## The Soul Tree

Write down what you want to do. Omni works out which skill it grows and files it on your **Soul Tree**, which has four branches:

| Branch | Grows when you… |
|---|---|
| 🔵 **Mental** | practice piano, study Japanese, read, write, meditate |
| 🟢 **Physical** | run, lift, stretch, cook well, sleep on time |
| 🟠 **Social** | call family, see friends, volunteer, speak in public |
| 🟡 **Financial** | budget, save, invest, move your career forward |

Finish "Practice Für Elise" and **Piano** gains points. Those points also count toward **Music** and **Mental**. Over time, the balance of colors in your tree shows where your time has really gone.

Select any leaf to see its history, what's active, and how much of your credit is verified:

![The Piano leaf opened in Omni, showing its points, verified credit, active routine and recent check-ins](docs/assets/soul-tree-node.jpg)

## What you can do

- **Plan your day.** Keep tasks, routines and errands in one list. Errands never affect your tree.
- **Skip the filing.** Omni suggests a skill for each task and asks when it isn't sure. This works offline by default, with no AI bill.
- **Trust your progress.** Each check-in is marked verified, self-verified or unverified, so your points mean something.
- **Take it with you.** Use it in the browser, install it on your phone, or run the desktop app for Mac and Windows. Check-ins made offline are sent when you reconnect.
- **Bring your own AI.** Give an assistant limited access through MCP, and take it away whenever you like.
- **Explore music with Raga.** A companion app for listening, performing and making music.

![The Today view in Omni, listing routines with progress for this period](docs/assets/today.jpg)

<sub>Screenshots show the real app with sample data.</sub>

## Get started

Omni has two parts: a **host**, which stores your data, and the **apps** that connect to it.

**1. Install the host on a Mac.** You need Xcode Command Line Tools, [uv](https://docs.astral.sh/uv/), PostgreSQL 16 or later, and Node 22 or later for the web app.

```bash
git clone https://github.com/satpat2590/omni-os.git
cd omni-os
./install.sh check
./install.sh
```

This adds the **Atma** and **Omni** apps to your Applications folder. Open **Atma**, choose **New task**, and you're growing.

**2. Add the desktop app (optional).** Download it from the [latest release](https://github.com/satpat2590/omni-os/releases/latest), then connect it to your host:

- **Mac (Apple silicon):** `Omni-mac.zip`
- **Windows (64-bit):** the `x64-setup.exe` installer

The desktop builds aren't notarized or code-signed yet, so your system will warn you the first time you open one.

The [user guide](docs/USER-GUIDE.md) covers connecting devices, choosing how tasks are classified, updating and uninstalling.

## Release notes

### v0.0.13 (December 19, 2026)

- **The desktop app updates itself.** Apps from earlier releases need one last manual install.
- **Pairing is easier.** The desktop app connects without extra network settings and explains certificate problems more clearly.
- **Hosts stay separate.** Offline check-ins always go to the host they were made on.
- **Tagging handles bigger trees.** Omni is less likely to leave a clear task untagged.
- **Raga has keyboard controls.** Play, record and edit the Ensemble without a mouse.

<details>
<summary><strong>Earlier releases</strong></summary>

**v0.0.12 (December 18, 2026)**
- Raga Ensemble: play, edit and record a two-bar groove, then export it as WAV.

**v0.0.11 (December 17, 2026)**
- The living Soul Tree and a redesigned Omni app.
- Desktop app for Mac and Windows.
- Password sign-in, with owner and viewer accounts.
- Raga's listening room, two-deck mixing and audio-reactive scenes.

**v0.0.9 (December 14, 2026)**
- A larger finance branch, covering accounting, investing and exam prep.

**v0.0.8 (December 13, 2026)**
- First versioned release.

</details>

Every change is in the [changelog](CHANGELOG.md). Downloads are on the [releases page](https://github.com/satpat2590/omni-os/releases).

## Private by design

- Your tasks, history and settings live in a database on your own machine.
- Tasks are classified locally by default. Omni sends task text to an AI model only if you turn that on and choose the provider.
- There are no feeds, no guilt streaks and nothing built to keep you scrolling.

## Project status

Omni is in **alpha**. The host runs on macOS; Linux and Windows hosts aren't supported yet. Expect rough edges, and keep backups of anything you'd miss.

## Contributing

Found a bug or have an idea? [Open an issue](https://github.com/satpat2590/omni-os/issues). To work on the code, start with the [development guide](docs/DEVELOPMENT.md). Coding agents follow [AGENTS.md](AGENTS.md).

A license hasn't been chosen yet, so no reuse rights are granted for now.

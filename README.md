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

## Why I built this

I wanted software that treated my attention as something to grow, not something to harvest. So I wrote one: a place to write down what I intend to do, watch it land on a tree that is mine, and see the shape of who I am becoming — branch by branch, point by point.

It runs on your own machine and your data stays there, because a thing about your life should not live on someone else's server.

## The Soul Tree

Write down what you want to do in **Dharma**. **Odin** suggests where it belongs,
**Gardener** grows the vocabulary and **Dokim** checks the evidence behind your progress.
You can also connect a [Guiding Agent](atma/guides/README.md) to plan lessons and practice.
[See how Atma works](docs/ATMA-ARCHITECTURE.md).

Your **Soul Tree** has four roots.

| Branch | Grows when you… |
|---|---|
| 🔵 **Mental** | practice piano, study Japanese, read, write, meditate |
| 🟢 **Physical** | run, lift, stretch, cook well, sleep on time |
| 🟠 **Social** | call family, see friends, volunteer, speak in public |
| 🟡 **Financial** | budget, save, invest, move your career forward |

Finish "Practice Für Elise" and **Piano** gains points. Those points also count toward **Music** and **Mental**. Over time, the balance of colors in your tree shows where your time has really gone.

Select any leaf to see its history, what's active, and how much of your credit is verified:

![The Piano leaf opened in Omni, showing its points, verified credit, active routine and recent check-ins](docs/assets/soul-tree-node.jpg)

## What it does

Write down what you intend to do, in your own words. Omni works out what kind of thing it is: a **task** happens once and grows the tree, a **routine** happens on a schedule so practice compounds, and an **errand** keeps life running — tracked and completed, but it never colors your soul.

Then comes the question that everything else rests on: how do you know a thing you marked done is actually real? Every check-in here carries a mark — verified, self-verified, unverified — because a point is only worth what is behind it, and a tree you cannot trust is just a prettier to-do list.

Omni suggests the skill for each task and asks when it isn't sure — and that guess runs locally by default, so it works offline and there is no AI bill. Take it with you: the browser, your phone, or the desktop app for Mac, Windows and Linux, with offline check-ins sent when you reconnect. Hand an assistant a scoped key over MCP, and take it back whenever you like. And Raga lives beside all of it, for listening, performing and making music.

![The Today view in Omni, listing routines with progress for this period](docs/assets/today.jpg)

<sub>Screenshots show the real app with sample data.</sub>

## Get started

Omni has two parts: a **host**, which stores your data, and the **apps** that connect to it.

**1. Install the host.** See [INSTALL.md](INSTALL.md). On macOS and Linux run `./install.sh`; on Windows run `.\install.ps1`. You need [uv](https://docs.astral.sh/uv/), PostgreSQL 16 or later, and Node 22 or later to build the web app.

```bash
git clone https://github.com/satpat2590/omni-os.git
cd omni-os
./install.sh check
./install.sh
./install.sh update
```

The installer asks for your password (`sudo`) so Atma can [start when the Mac boots](docs/USER-GUIDE.md#start-at-boot); use `./install.sh --no-autostart` to skip that.

On macOS this also adds **Atma** and **Omni** to Applications. Open the web app at `http://127.0.0.1:8765/app/`, choose **New task**, and you're growing.

**2. Add the desktop app (optional).** Download it from the [latest release](https://github.com/satpat2590/omni-os/releases/latest):

- **Mac:** `.dmg` or `Omni-mac.zip`
- **Windows:** `.msi` or the `x64-setup.exe` installer
- **Linux:** `.AppImage` or `.deb`

The desktop builds aren't notarized or code-signed yet, so your system will warn you the first time you open one.

The [user guide](docs/USER-GUIDE.md) covers connecting devices, choosing how tasks are classified, updating and uninstalling.

## Release notes

### v0.0.20

- **[Atma’s four keepers](docs/ATMA-ARCHITECTURE.md).** Follow a task from Dharma through Odin and Dokim, and see how Gardener grows the Soul Tree.
- **Odin settings.** Find classification controls under **Omni Host → Odin**. Odin uses existing tags and leaves uncertain matches for review.
- **Tree changes.** Gardener stays within tree data. Contributors can check when Odin needs a refresh after an edit.

### v0.0.19 (December 26, 2026)

- **Mac, Linux and Windows hosts and desktop apps.** Install the host on macOS, Linux (`./install.sh`) or Windows (`.\install.ps1`), and run Omni Desktop on all three. On macOS, Atma now starts at boot by default.
- **Passkeys and OAuth 2.1.** Pair a remote browser with a device-bound WebAuthn passkey, or connect an MCP assistant over OAuth 2.1 with PKCE.
- **Skill mastery and placement.** Dokim tracks durable item recall, timed mastery quizzes, Japanese study and immersion evidence, and opt-out placement alongside level exams.
- **Sharded Soul Tree of over 1,000 nodes (Schema v3).** Each top-level branch lives in its own file with typed facets, depth budgets and fast semantic search.
- **WHOOP sleep and recovery.** Dokim can verify sleep and recovery routines alongside workouts.

### v0.0.18 (December 25, 2026)

- **More subjects to prove.** Music theory (108 questions) and Hindi (414 questions and a seven-skill branch) join Japanese and CFA Level I, and a learning guide can offer or write an exam.
- **Your Dharma on a calendar.** Plan on day and week views, publish to Google Calendar, or subscribe from any calendar app with a private link.
- **A clearer Soul Tree.** Foliage clouds, 2D clusters and semantic zoom make large trees easy to explore.
- **One bridge for every surface.** The CLI, apps and MCP tools share one task and classification path.

<details>
<summary><strong>Earlier releases</strong></summary>

**v0.0.17 (December 24, 2026)**
- CFA Level I exam pack (320 questions across ten topics), stricter exam pass rules, and a Soul Tree canvas built for 10,000+ nodes.

**v0.0.16 (December 23, 2026)**
- Level exams (starting with Japanese), path-level and weekly-streak points, 1,052 Soul Tree nodes, shared physical Dokim proof groups, and standalone Raga Studio voice-to-notes.

**v0.0.15 (December 23, 2026)**
- Flat-fusion local tagging, second homes (`also_in`) across branches, 999 Soul Tree nodes, and live plugin sync status.

**v0.0.14 (December 22, 2026)**
- Raga Ensemble Producer view with eight-bar WAV export, Odin `pack-1.1.0` retrain, and Dharma classification audits.

**v0.0.13 (December 19, 2026)**
- Signed self-updating desktop apps, simpler host pairing, per-host offline check-ins, and keyboard controls in Raga Ensemble.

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

## Why it lives on your machine

- Your tasks, history and settings live in a database on your own machine — nothing here is ours to hold.
- Classification runs locally by default. Task text only leaves for a model if you turn that on and choose who gets it.
- There are no feeds, no guilt streaks and nothing built to keep you scrolling. The point was never to hold your attention; it was to give it back.

## Project status

Omni is in **alpha**. The host installer runs on macOS, Linux and Windows. The web and desktop apps run on those systems and in modern browsers. Expect rough edges, and keep backups of anything you'd miss.

## Contributing

Found a bug or have an idea? [Open an issue](https://github.com/satpat2590/omni-os/issues). To work on the code, start with the [development guide](docs/DEVELOPMENT.md). Coding agents follow [AGENTS.md](AGENTS.md).

No license has been chosen yet, so no reuse rights are granted for now — ask if you would like to use it.

---

*The glories of the universe are ours to admire. Go grow something.*

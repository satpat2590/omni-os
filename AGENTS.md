# Omni OS: instructions for coding agents

This file is the contract for every agent that changes this repository: Claude Code, Codex,
OpenCode, Pi, or anything else. `CLAUDE.md` imports it. Read it before changing anything.

Omni OS is a self-hostable platform for personal growth. It runs a person's Atma and the domains
that automate parts of their life. The host installs on macOS, Linux, or Windows; the web and desktop apps connect to it.

| Part | Path | What it is |
|---|---|---|
| **Atma** | `atma/` | [Four keepers](docs/ATMA-ARCHITECTURE.md) share the Soul Tree. **Dharma** keeps entries, **Odin** maps them, **Gardener** curates the tree and **Dokim** checks proof |
| **Core** | `core/` | The platform: job registry, runner, run ledger, development board |
| **Omni app** | `web/` | One frontend for the browser and the Tauri desktop app |
| **Raga** | `raga/` | The music and listening domain |
| **Bhasa** | `bhasa/` | The language and linguistics learning domain (zero-AI studio, packs, FSRS, diagnostics) |

What Omni OS is: `docs/OMNI-OS.md`. The full component map: `.agents/skills/omni-architecture/SKILL.md`.

## Where you are decides what you may do

Run `whoami` first. A machine that runs Omni for real has two roles, each its own OS account.
Account names and paths belong in `~/.config/omni/host.env` (see `host.env.example`).

| Role | What it is | What you do here |
|---|---|---|
| production forgery | The agent-managed production account. Agent sessions, card worktrees, and refinement happen here, and production services run here. | **All agent work**, in worktrees: tests, commits, pushes, GitHub PRs, reviews, and merges. A deploy, migration, or restart needs the owner's explicit OK each time. |
| owner's personal test instance | The owner's own Omni. The owner uses it alone to test against their own goals. | **Stay off it.** Nothing agent-run may run, be scheduled, or read or write there. The owner updates it by hand. |
| anything else | A fresh install or a contributor's machine. | Base work, through a fork or pull request. |

If `whoami` matches the personal test instance in `host.env`, stop and tell the owner.
`$OMNI_ROOT` defaults to `$HOME/omni`. On the production forgery that checkout is on
`instance/<name>`; never edit it in place. `$OMNI_DEV_ROOT` (default `$HOME/omni-main`) is the
base checkout, with card worktrees beside it. GitHub auth (`gh auth login`) is scoped to the
base repo. Services load secrets through `omni-svc`; agent sessions do not get them. Base is
`main` of `github.com/satpat2590/omni-os`. An instance branch such as `instance/<name>` adds one
machine's domains, registry, and configuration.

## The loop: card, branch, test, commit, pull request

Nothing is built outside this loop. Two agents never work on the same thing at once, and every
commit can be traced to the card and the agent behind it. Those commands use the one repository
board on the development machine ([The one board](docs/DEVELOPMENT.md#the-one-board)). On
`board conflict`, re-read the card and retry. On `board identity mismatch` or `board not configured`,
stop. Production and UAT are not on this board.

1. **Find or create the card.** `OMNI_AGENT=<you> core/bin/omni-board list`. If no card covers
   your work, `add` one. Don't do work that has no card.
2. **Claim it.** `omni-board claim <id>`. If it's held by someone else, stop and coordinate on the
   card with `comment`. Never fork their work.
3. **Branch in a worktree.** Branch name: `agent/<agent>/omni-<id>-<slug>`, from the current
   `main` (base) or the instance branch (instance). Use `omni-sdlc/bin/omni-sdlc branch`, or
   `git worktree add`. Then `omni-board link <id> --branch <name>`.
4. **Change only what the card covers.** If you notice other work, `add` a card for it, and
   leave it.
5. **Test.** Run the suites for everything you touched (`.agents/skills/omni-test`). Paste the
   result into the card with `comment`.
6. **Commit with trailers.** Every commit message ends with:
   ```
   Card: OMNI-<id>
   Agent: <the same value as OMNI_AGENT>
   ```
   CI rejects commits without them. Keep your tool's own trailer (Co-Authored-By) as well.
7. **Push and open the pull request on GitHub.** On the production forgery (authenticated via `gh auth login`
   scoped strictly to the base repo), push the branch to the public GitHub remote
   (`github`, or `origin` when cloned from GitHub) and open the pull request with
   `gh pr create`. Then link the PR (`omni-board link <id> --pr <url>`) and move the card to
   `review`. **Never** treat a local bare repo as the merge destination while leaving the
   public GitHub repo stale, and **never** work from the owner's personal test instance.
8. **Done means merged on GitHub.** On the production forgery, merge into `main` once CI is green
   and review passes, then move the card to `done`. Merged `main` reaches production only through
   the `omni-release` deploy, with the owner's OK. Release a card you stop working on
   (`omni-board release <id> --note ...`); don't leave it claimed.

`OMNI_AGENT` names you on the board and in trailers: `claude-code`, `codex`, `antigravity`,
`opencode/omni-dev`, `pi`, `dsh`, or `human`. Use it consistently. Install the repo-managed git
hooks (`python3 scripts/install_hooks.py`) to enforce hygiene and commit trailers locally before
pushing.

## Hard rules

These come from real incidents in this repository.

- **Base never names a person or a machine.** No personal names, emails, home paths, hostnames,
  agent personas or domain names in base. Everything machine-specific is configuration: an env
  var with a neutral default, or a `*.example.*` file. `scripts/hygiene.py` checks this, and CI
  runs it.
- **Base and an instance never edit the same path.** Base ships `core/registry.example.yaml`; an
  instance has `core/registry.yaml`. Instance-only tests and docs go in files that base doesn't
  have.
- **Secrets live only in `~/.config/omni/*.env`** (or the instance's own env file), loaded by
  `core/bin/omni-svc`. Never print, copy, commit or log them. Never parse a URL that holds a
  password in a way that could echo it.
- **Migrations are append-only.** Never edit a migration that may have run somewhere. Add the next
  number. Each one must apply to an empty database and to an existing one; the tests build every
  database from the migrations.
- **Never edit `$OMNI_ROOT` in place.** Instance work uses a worktree. `omni launchd apply` and
  `launchctl` run only on the production forgery, and only for a deploy, migration, or restart
  the owner approved. Never stop processes by pattern (`pkill -f`, `killall`); kill only PIDs
  you started.
- **A deploy rebuilds the web app.** The bridge serves `web/dist` from disk, and `git pull` does
  not refresh it. After pulling, run `./install.sh update` (or `omni deploy`) before restarting
  the bridge. It rebuilds `web/dist` when `web/` sources or the lockfile changed, stamps the git
  SHA into the bundle, and exits non-zero if the build fails. Do not restart onto a failed
  build. First-time `./install.sh` does not build the app.
- **Never touch the owner's personal test instance.** Nothing agent-run may run, be scheduled,
  or read or write its files, database, or secrets.
- **Never `git stash`, never force-push a shared branch, never rewrite published history.**
- **Money and production data need the owner.** No trades, transfers, or production database
  writes outside the code path a card asks for.
- **Say what you verified.** Report what you ran and what it printed. Label anything you did not
  run as unverified.

## Testing

`.agents/skills/omni-test/SKILL.md` has every suite and the environment each one needs. In
short: the Atma API and the board need a **local** Postgres (`ATMA_TEST_SERVER_URL`,
`OMNI_TEST_SERVER_URL`), and they build and drop their own databases. In an installed checkout,
`./install.sh test` runs everything. CI runs the same suites on every pull request.

## Skills

| Skill | Use it when |
|---|---|
| `omni-change` | Making any change, start to finish. |
| `omni-board` | Finding work, claiming, handing off. |
| `omni-test` | Choosing and running the right tests. |
| `omni-review` | Reviewing a branch or pull request, yours or someone else's. |
| `omni-architecture` | Finding how a part works, or where something belongs. |
| `omni-migrations` | Changing a database schema. |
| `omni-release` | Merging base PRs, or deploying merged `main` with the owner's OK. |
| `atma-soul-tree` | Soul Tree schema, packs and CLI reference. |
| `soul-tree-probe` | Diagnosing how a task is tagged. |
| `soul-tree-curate` | Editing nodes, rubrics, examples and benchmarks. |
| `soul-tree-audit` | Independently verifying a Soul Tree change. |
| `soul-tree-retrain` | Refreshing or retraining classifiers after drift. |

## Domains and scope

Each domain has local rules (read them before editing there) and a manifest at
`.agents/agents/<domain>/manifest.yaml`.

| Domain | Local rules | Fence |
|---|---|---|
| `platform` (alias `omni`) | `core/AGENTS.md` | None |
| `atma` | `atma/AGENTS.md` | None |
| `raga` | `raga/AGENTS.md` | None |
| `bhasa` | `bhasa/AGENTS.md` | None |
| `soul-tree` | `atma/soul_tree/AGENTS.md` | Can't edit `odin` files, governance or secrets |
| `odin` | `atma/soul_tree/AGENTS.md` | Can't edit `soul-tree` files, governance or secrets |

- For work outside your domain, file a `--domain <slug>` card instead of editing.
- Only fenced scopes (`soul-tree`, `odin`, and `gardener`) set `OMNI_SCOPE`; unfenced domains
  (`platform`, `atma`, `raga`, `bhasa`) leave it unset. An unknown or stale value fails closed in
  `scripts/hooks/pre-commit`; clear it with `unset OMNI_SCOPE`. Cross-cutting commits use
  `OMNI_ALLOW_OUT_OF_SCOPE=1`.
- The `gardener` launcher sets `OMNI_SCOPE=gardener`, which limits edits to Soul Tree data. Benchmark cases
  come from a separate writer through its add tool, and only the reviewed sync tool generates release metadata. The owner reviews and merges its release
  PRs. See [Gardener](docs/GARDENER.md).
- New domains follow `docs/DOMAIN-AGENT-TEMPLATE.md`.

## This machine

If `docs/INSTANCE.md` exists, read it. It's the instance's own notes (its domains, services and
what is frozen), and it is never part of base.

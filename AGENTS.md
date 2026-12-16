# Omni OS: instructions for coding agents

This file is the contract for every agent that changes this repository: Claude Code, Codex,
OpenCode, Pi, or anything else. `CLAUDE.md` imports it. Read it before changing anything.

Omni OS is Omni's self-hostable platform for personal growth: it runs a person's Atma and the
domains that automate parts of their life. Today it installs on the owner's Mac. **Atma** (`atma/`)
is its growth core and the one built-in domain, organized around three pillars: **Dharma** (personal task manager, routines,
schedules, and completions), **Soul Tree** (swappable hierarchical taxonomy of subjects & skills,
curation tooling, and classification pipeline), and **Dokim** (governance rules, verification,
testing, and validated point awarding). **Core** (`core/`) is the platform: the job registry, the
runner, the run ledger, and the development board. The full map is in
`.agents/skills/omni-architecture/SKILL.md`; what Omni OS is, and how Atma and domains fit
together, is in `docs/OMNI-OS.md`.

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
| `omni-board` | Reading or updating the board: finding work, claiming, handing off. |
| `omni-change` | Making any change, start to finish. |
| `omni-test` | Choosing and running the right tests. |
| `omni-review` | Reviewing a branch or a pull request, yours or someone else's. |
| `omni-architecture` | You need to know how a part works, or where something belongs. |
| `omni-migrations` | You're changing a database schema. |
| `omni-release` | Opening or merging base PRs on GitHub from the production forgery, or deploying merged `main` to production with the owner's OK. |
| `atma-soul-tree` | You need the Soul Tree schema v2, Soul Tree Pack, or general `atma soul-tree` CLI reference. |
| `soul-tree-probe` | You're probing how live capture + Odin classifiers tag a task, diagnosing mis-tags, or triaging onto the Soul Tree board. |
| `soul-tree-curate` | You're adding, splitting, merging, moving, or refining nodes, rubrics, examples, and stratified benchmarks in Atma's Soul Tree. |
| `soul-tree-audit` | You're running independent strict validation, dense semantic audit, drift tiering, `expand-check`, and hygiene checks. |
| `soul-tree-retrain` | You're executing Tier 0/1/2 classifier refreshes, calibration, full retraining, or trained baseline snapshots after Soul Tree drift. |

For any work inside `atma/soul_tree/`, read the folder-local rules in `atma/soul_tree/AGENTS.md` (and `.agents/agents/soul-tree/manifest.yaml`) before editing.

## Three-Tier Agentic Hierarchy & Scope Fence

| Tier | Domain | Local Rules | Manifest | Fence |
|---|---|---|---|---|
| Tier 1 | `platform` (alias `omni`) | `core/AGENTS.md` | `.agents/agents/platform/manifest.yaml` | Unfenced (`fence_mode: none`) |
| Tier 2 | `atma` (template: `docs/DOMAIN-AGENT-TEMPLATE.md`) | `atma/AGENTS.md` | `.agents/agents/atma/manifest.yaml` | Unfenced (`fence_mode: none`) |
| Tier 2 | `raga` (music and listening; `docs/RAGA.md`) | `raga/AGENTS.md` | `.agents/agents/raga/manifest.yaml` | Unfenced (`fence_mode: none`) |
| Tier 3 | `soul-tree` | `atma/soul_tree/AGENTS.md` | `.agents/agents/soul-tree/manifest.yaml` | `deny_only` (blocks `odin` + governance/secrets) |
| Tier 3 | `odin` | `atma/soul_tree/AGENTS.md` | `.agents/agents/odin/manifest.yaml` | `deny_only` (blocks `soul-tree` + governance/secrets) |

**Pi Gardener exception.** The standalone `gardener` launcher sets `OMNI_SCOPE=gardener`.
Pi may edit both Soul Tree content and related Odin classifier code with regression tests.
The allowlist in `.agents/agents/gardener/manifest.yaml` applies. See [Gardener](docs/GARDENER.md).
The owner reviews and merges release PRs.

**Scope fence behavior for standard domain agents:** Only `soul-tree` and `odin` are fenced (mutually against each other); `atma` and `platform` are unfenced and never auto-set `OMNI_SCOPE`. An unknown, stale, or non-fenced `OMNI_SCOPE` fails closed in `scripts/hooks/pre-commit` — clear it with `unset OMNI_SCOPE` (or `OMNI_ALLOW_OUT_OF_SCOPE=1` for cross-cutting commits). File separate `--domain <slug>` cards instead of editing outside your tier.

## This machine

If `docs/INSTANCE.md` exists, read it. It's the instance's own notes (its domains, services and
what is frozen), and it is never part of base.

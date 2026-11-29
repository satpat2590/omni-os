# Omni OS: instructions for coding agents

This file is the contract for every agent that changes this repository: Claude Code, Codex,
OpenCode, Pi, or anything else. `CLAUDE.md` imports it. Read it before changing anything.

Omni OS is a personal growth platform that runs on the owner's Mac. **Atma** (`atma/`) is its one
built-in domain, organized around three pillars: **Dharma** (personal task manager, routines,
schedules, and completions), **Soul Tree** (swappable hierarchical taxonomy of subjects & skills,
curation tooling, and classification pipeline), and **Dokim** (governance rules, verification,
testing, and validated point awarding). **Core** (`core/`) is the platform: the job registry, the
runner, the run ledger, and the development board. The full map is in
`.agents/skills/omni-architecture/SKILL.md`.

## Where you are decides what you may do

Run `whoami` first.

| Account | What it is | What you do here |
|---|---|---|
| `omnidev` | The sole base development & GitHub PR account. Has no personal instance secrets, runs its own Postgres, and authenticates to GitHub (`gh auth login`) scoped strictly to the public base repo. | All **base** work: branches, tests, commits, pushes, GitHub PRs, reviews, and merges directly to `main` on GitHub. |
| `omni` | The personal live instance: the owner's real Omni, with private domains and secrets. | **Read-only consumer of base `main`** (pulls merged updates from GitHub into `instance/<name>`). Instance-only work happens in a worktree, never in `~/omni` itself (services run from it). **NEVER** a coding, PR, review, or merge account for base. |
| anything else | A fresh install or a contributor's machine. | Base work, through a fork or pull request. |

Base is everything on `main` of `github.com/satpat2590/omni-os`. An instance is a branch such as
`instance/<name>` that adds one machine's domains, registry and configuration.

## The loop: card, branch, test, commit, pull request

Nothing is built outside this loop. Two agents never work on the same thing at once, and every
commit can be traced to the card and the agent behind it.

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
7. **Push and open the pull request on GitHub.** As `omnidev` (authenticated via `gh auth login`
   scoped strictly to the base repo), push the branch directly to the public GitHub remote
   (`github`, or `origin` when cloned directly from GitHub) and open the pull request with
   `gh pr create`. Then link the PR (`omni-board link <id> --pr <url>`) and move the card to
   `review`. **Never** treat a local bare repo as a final merge destination while leaving the
   public GitHub repo stale or empty, and **never** use the personal `omni` account to open,
   review, or merge base PRs.
8. **Done means merged on GitHub.** As `omnidev`, merge the pull request into `main` on GitHub once
   CI is green and review passes, then move the card to `done`. The personal `omni` instance pulls
   merged updates read-only from public `main`. Release a card you stop working on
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
- **Never touch the live tree or the live services.** On `omni`, work in a worktree. Never run
  `omni launchd apply` or `launchctl` as `omnidev`. Never stop processes by pattern
  (`pkill -f`, `killall`); kill only PIDs you started.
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
| `omni-release` | Opening/merging base PRs on GitHub as `omnidev`, or pulling read-only `main` updates into a personal instance (`omni`). |
| `atma-soul-tree` | You need the Soul Tree schema v2, Soul Tree Pack, or general `atma soul-tree` CLI reference. |
| `soul-tree-probe` | You're probing how live capture + Odin classifiers tag a task, diagnosing mis-tags, or triaging onto the Soul Tree board. |
| `soul-tree-curate` | You're adding, splitting, merging, moving, or refining nodes, rubrics, examples, and stratified benchmarks in Atma's Soul Tree. |
| `soul-tree-audit` | You're running independent strict validation, dense semantic audit, drift tiering, `expand-check`, and hygiene checks. |
| `soul-tree-retrain` | You're executing Tier 0/1/2 classifier refreshes, calibration, full retraining, or trained baseline snapshots after Soul Tree drift. |

For any work inside `atma/soul_tree/`, read the folder-local rules in `atma/soul_tree/AGENTS.md` (and `.agents/agents/soul-tree/manifest.yaml`) before editing.

## This machine

If `docs/INSTANCE.md` exists, read it. It's the instance's own notes (its domains, services and
what is frozen), and it is never part of base.

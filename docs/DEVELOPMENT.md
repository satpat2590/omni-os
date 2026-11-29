# Developing Omni OS

Omni OS is the base: core, Atma and the SDLC tooling. A machine that runs Omni for real adds its
own domains on top, on an instance branch. Base development happens somewhere that can't reach that
instance, and a change only moves on after its tests pass there.

## Two roles, one source of truth on GitHub

```
 base development & GitHub PRs         public GitHub repo (source of truth)       personal live instance
 macOS user `omnidev`   ──PR/merge──▶  github.com/satpat2590/omni-os      ──pull──▶  user `omni`, ~/omni
 ~/omni-main (+ worktrees)             (canonical `main`)                 (read-only) branch instance/<name>
```

1. **Base development & GitHub account (`omnidev`).** `omnidev` is the **sole** account for base
   development, branches, commits, pushes, GitHub pull requests, reviews, and merges. It is a
   separate macOS user with its own checkout at `~/omni-main` (and card worktrees under
   `~/omni-worktrees/`), its own venvs, its own local Postgres, and **no** personal instance
   secrets (`~/.config/omni/*.env`). If a test passes here, it passes on a clean machine. `omnidev`
   authenticates to GitHub via `gh auth login` (fine-grained token scoped strictly to the public
   base repository) and pushes directly to the `github` remote.
2. **Public GitHub repo (`github` remote).** `github.com/satpat2590/omni-os` is the single
   canonical source of truth for base `main`. **Never** treat a local bare repo (such as
   `/Users/Shared/omni-os.git`) as a final merge destination while leaving the public GitHub repo
   stale or empty; if a local mirror exists at all, it is an optional local cache only, never the
   merge target.
3. **Personal live instance (`omni`).** This account runs the owner's live services and private
   domains on `instance/<name>`. It is a **read-only consumer of base `main`**: it pulls
   already-merged `main` directly from GitHub (`public` remote), verifies diffs/migrations, and
   merges into `instance/<name>`. `omni` is **never** a coding, PR, review, or merge account for
   base.

Changes flow one way: from `omnidev` via PR and green CI into `main` on GitHub, and from public
`main` read-only into each personal instance. Nothing moves from an instance back into `main`.

### Direct `omnidev -> github` remote setup

Configure the GitHub CLI and remote once as `omnidev`:

```bash
# as omnidev — authenticate with credentials scoped strictly to the public base repo
gh auth login --hostname github.com --git-protocol https
gh auth setup-git

cd ~/omni-main
git remote add github https://github.com/satpat2590/omni-os.git   # or point `origin` directly to GitHub
git fetch github
```

## Rules that keep merges conflict-free

- **Base and an instance never edit the same path.** Base ships configs as `*.example.*`. Each
  loader takes the machine's real file when it exists:

  | Real file | Base fallback |
  |---|---|
  | `core/registry.yaml` | `core/registry.example.yaml` |
  | `core/rules/GLOBAL.md` | `core/rules/GLOBAL.example.md` |
  | `omni-sdlc/repos.yaml` | `omni-sdlc/repos.example.yaml` |
  | `classify/omni_ontology.yaml` | `classify/omni_ontology.example.yaml` |

- **Instance-only tests** go in files that base never has, for example
  `core/tests/test_instance_registry.py`.
- **A base commit that deletes instance files** is merged into the instance with `git merge -s ours`.
  The instance records that it has seen the commit and keeps its own copies.
- **No domain code on `main`.** Atma is the only domain base ships.

## Testing ground rules

- **No secrets.** `omnidev` has no `~/.config/*.env`. A test that needs a live API key must skip
  itself when the key is missing; for example, the live Jev check in `classify/tests`.
- **No production databases.** Tests mock their clients or use a local database. Atma's database
  tests run against the testing ground's own Postgres.
- **Use Omni's own interpreter.** Tools resolve `$OMNI_PYTHON`, then `core/.venv/bin/python`, then
  `python3`. Never rely on a machine-specific `python3`.
- **Its own Postgres.** The testing ground runs its own cluster, socket-only, on its own port.
  `ATMA_TEST_SERVER_URL` points the Atma tests at it, and every run builds and drops its own
  database.
- **Never install launchd jobs from the testing ground.** `/Library/LaunchDaemons` is shared by
  every user, and the base registry's labels (`dev.omni.*`) are the instance's labels too.
  `omni check` reports the collision, and `omni launchd apply` refuses to rewrite another user's
  plist.
- **Quote env values.** `~/.config/omni/*.env` files are sourced by bash, so an unquoted `&` in a
  URL silently drops the line.

## One change, start to finish

```bash
# as omnidev (sole base dev, PR, review, and merge account)
cd ~/omni-main
OMNI_AGENT=<you> core/bin/omni-board claim <id>     # the card first (see .agents/skills/omni-change)
git fetch github
git worktree add -b agent/$OMNI_AGENT/omni-<id>-<slug> ~/omni-worktrees/omni-<id> github/main
cd ~/omni-worktrees/omni-<id>
uv venv --python 3.12 core/.venv && uv pip install --python core/.venv/bin/python -e "core[dev]" -e lib
(cd core && .venv/bin/python -m pytest -q)
bash omni-sdlc/tests/test_omni_branch.sh && bash omni-sdlc/tests/test_omni_merge_lane.sh
git commit -am "…"                                  # ends with Card: OMNI-<id> and Agent: <you>
git push -u github agent/$OMNI_AGENT/omni-<id>-<slug>
gh pr create --repo satpat2590/omni-os --base main --head agent/$OMNI_AGENT/omni-<id>-<slug> \
  --title "<card title>" --body "Card: OMNI-<id>. <what changed, why, what was verified>"
# Once CI is green and review passes, merge on GitHub as omnidev:
gh pr merge <pr-number> --repo satpat2590/omni-os --merge --delete-branch
cd ~/omni-main && git pull --ff-only github main

# as omni (personal live instance — read-only pull from public main ONLY; never base PRs/merges)
cd ~/omni
git fetch public                                    # public -> https://github.com/satpat2590/omni-os.git
git diff --stat HEAD public/main                    # inspect before merging into instance/<name>
git merge public/main                               # run migrations & instance tests; restart affected services
```

## The agent suite: how agents develop Omni

Every coding agent (Claude Code, Codex, Antigravity, OpenCode, Pi, DeepSeek Harness) works from the
same context, on the same board, and through the same gate.

| File | Read by | What it is |
|---|---|---|
| `AGENTS.md` | Codex, Antigravity, OpenCode, Pi, DSH (and Claude Code through `CLAUDE.md`) | The contract: accounts, the card-to-PR loop, the hard rules |
| `.agents/skills/*/SKILL.md` | Antigravity, Pi, OpenCode, Codex; Claude Code through `.claude/skills` | Board, change, test, review, architecture, migrations, release, and `atma-soul-tree` |
| `.opencode/` | OpenCode | `omni-dev` (the default builder) and `omni-reviewer` (read-only), with permissions that ask before pushing and refuse `git stash`, `pkill`, `launchctl` and `sudo` |
| `.claude/agents/omni-reviewer.md` | Claude Code | The same read-only reviewer |
| `scripts/omni-dev` | you | `scripts/omni-dev opencode` or `scripts/omni-dev pi ...`: starts the harness with its board identity. It refuses to start in a live instance tree, and it never loads the machine's secrets into the agent |
| `scripts/omni-dispatch` | you / coordinator | Delegates cards across harnesses (`claude-code`, `codex`, `antigravity`, `opencode`, `pi`, `dsh`), verifies dependencies are clear, builds structured non-vague card briefs, and prepares card worktrees |
| `scripts/install_hooks.py` & `scripts/hooks/` | git | Installs repo-managed `pre-commit`, `commit-msg`, and `pre-push` hooks (`core.hooksPath`) to block direct commits to `main`/`instance/*`, check hygiene, and validate `Card:`/`Agent:` trailers locally |
| `scripts/review_gate.py` & `omni-sdlc/bin/omni-review-gate` | CI / reviewers | Classifies a branch diff as `auto` (localized/test/doc changes eligible for automated merge when CI is green) or `human` (architectural/security/migration/CI/large diffs requiring human review) |

**The board.** `core/bin/omni-board` (`omni board` in core) is the shared list of work: cards,
atomic claims, actionable ordering (`in_progress`, `review`, `blocked`, `ready`, `backlog`),
card-dependency DAG scheduling (`depend`, `undepend`, `graph`, `next` via `board_graph.py`), and an
append-only audit log recording which agent and account did what. Point every account at one board
with `OMNI_BOARD_URL`; without it, the board uses the ledger's database. Apply board migrations
(`001`–`003`) with `omni board migrate`.

**The gate.** `.github/workflows/ci.yml` runs every suite against Postgres 16, `scripts/hygiene.py`
(the base names nobody and no machine; a machine adds private patterns through
`OMNI_HYGIENE_EXTRA`), `scripts/check_trailers.py` (every commit in a pull request carries
`Card: OMNI-<id>` and `Agent: <identity>`), and `review-tier` (`scripts/review_gate.py`). Protect
`main` so these checks must pass before merging.

**Headless agents.** An instance can run Pi or OpenCode as a registry job, with a spend cap and a
ledger row for every run:

```yaml
# core/registry.yaml on the instance branch
jobs:
  dev-triage:
    domain: omni
    harness: pi
    prompt: "Load the omni-board skill. List ready cards and comment on any that lack a clear definition of done."
    monthly_usd: 5
    workdir: ~/worktrees/dev-triage
```

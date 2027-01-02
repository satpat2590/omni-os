# Developing Omni OS

Base is core, Atma, and the SDLC tooling. An instance branch adds one machine's domains.

Account roles, the card loop, and the hard rules are in [AGENTS.md](../AGENTS.md). In short:
agents work only on the **production forgery**, where agent sessions, card worktrees, and
refinement happen, and where production services run. The **owner's personal test instance**
is the owner's alone.
Nothing agent-run may run, be scheduled, or read or write there. This page is the checkout,
test, and release sketch. It does not repeat those rules.

Host names and paths go in `~/.config/omni/host.env` (see [`host.env.example`](../host.env.example)).
`$OMNI_ROOT` defaults to `$HOME/omni`.

## Remotes

| Remote | URL | Use |
|---|---|---|
| `github` or `origin` | `https://github.com/satpat2590/omni-os.git` | Canonical base `main` |
| `public` | same URL, on the production checkout `$OMNI_ROOT` | Read-only pull of merged `main` at deploy |

A local bare mirror is an optional cache. GitHub `main` is the merge target.

```bash
gh auth login --hostname github.com --git-protocol https
gh auth setup-git
cd "$HOME/omni-main"
git remote add github https://github.com/satpat2590/omni-os.git
git fetch github
```

## Paths base and an instance do not share

Base ships `*.example.*`. Loaders use the real file when it exists.

| Real file (instance) | Base fallback |
|---|---|
| `core/registry.yaml` | `core/registry.example.yaml` |
| `core/rules/GLOBAL.md` | `core/rules/GLOBAL.example.md` |
| `omni-sdlc/repos.yaml` | `omni-sdlc/repos.example.yaml` |

Instance-only tests live in files base does not have, for example
`core/tests/test_instance_registry.py`. A base commit that deletes instance files is merged
with `git merge -s ours`. Atma and Raga are the domains on `main`.

## Testing on the forgery

- Tests and agent sessions run in card worktrees with no secrets loaded. A test that needs an API
  key skips when the key is missing.
- No production databases. Atma tests use `ATMA_TEST_SERVER_URL` (a local test cluster, never
  production) and build and drop their own database.
- Tools resolve `$OMNI_PYTHON`, then `core/.venv/bin/python`, then `python3`.
- Do not install launchd jobs from a worktree or a test run. `dev.omni.*` labels are shared by
  every account on the machine. `omni launchd apply` refuses to rewrite another user's plist,
  including the personal test instance's.
- Quote values in `~/.config/omni/*.env`. An unquoted `&` drops the rest of the line.

Suites and commands: [`.agents/skills/omni-test/SKILL.md`](../.agents/skills/omni-test/SKILL.md).

## One change

Follow [`.agents/skills/omni-change/SKILL.md`](../.agents/skills/omni-change/SKILL.md).
On the production forgery:

```bash
cd "$HOME/omni-main"
OMNI_AGENT=<you> core/bin/omni-board claim <id>
git fetch github
git worktree add -b agent/$OMNI_AGENT/omni-<id>-<slug> "$HOME/omni-worktrees/omni-<id>" github/main
```

Test, commit with `Card:` and `Agent:` trailers, push, and open the PR. Merge steps are in
[`.agents/skills/omni-release/SKILL.md`](../.agents/skills/omni-release/SKILL.md).

Deploying merged `main` into the production checkout (`instance/<name>` at `$OMNI_ROOT`) is
part B of the same skill. It needs the owner's OK. After the pull, rebuild the app the bridge
serves before restarting it:

```bash
./install.sh update    # or: omni deploy
```

That rebuilds `web/dist` when `web/` sources or the lockfile changed, and exits non-zero if the
build fails. `GET /.well-known/atma` reports `commit`, `web_build`, and `web_stale` beside
`version` (still `1`). The owner's personal test instance is updated by the owner, never by an
agent.

## Agent suite

| File | What |
|---|---|
| `AGENTS.md` | Roles, the card loop, hard rules |
| `.agents/skills/` | Board, change, test, review, architecture, migrations, release, Soul Tree |
| `.opencode/` | `omni-dev` builder and read-only `omni-reviewer` |
| `.claude/agents/omni-reviewer.md` | Same reviewer for Claude Code |
| `scripts/omni-dev` | Starts a harness with its board identity. Refuses `$OMNI_ROOT` and does not load machine secrets. |
| `scripts/omni-dispatch` | Delegates cards. Run with `--execute`. Pi project trust for this run is `--execute --approve`. |
| `scripts/install_hooks.py` | `pre-commit`, `commit-msg`, `pre-push` |
| `scripts/review_gate.py` | `auto` vs `human` review tier |

## The one board

There is exactly one kanban board for `satpat2590/omni-os`. It is tied to the repository, not to a worktree, a checkout, or an instance. A second board is not allowed. Other docs link here instead of restating this.

`config/board.yaml` names it: `repo: satpat2590/omni-os` and `board_id: omni-os`. It holds no connection string. The database is on the development machine. Its `board.identity` row must match that file.

Dev agents read and write that database concurrently through `OMNI_BOARD_URL`, the member credential. `core/bin/omni-board` loads it. With no URL the CLI fails with `board not configured`. There is no fallback to `OMNI_DATABASE_URL` or to an instance database. `OMNI_BOARD_OWNER_URL` is only for the owner running `omni board migrate` (and `grant` / `revoke`). Agents do not use it.

Production and UAT are not connected to the board. Do not set `OMNI_BOARD_URL` on those instances, and do not migrate an instance database.

`board identity mismatch` means the URL points at a different board. Stop. Do not migrate it.

Card writes compare-and-set on `board.cards.version`. On `board conflict: OMNI-<id> changed; retry`, re-read the card and retry. Comments are append-only. Keep one pull request per card, and end commits with `Card: OMNI-<id>` and `Agent: <name>`.

`omni board sync` reconciles the board with GitHub: it moves open cards whose linked `pr_url` is merged to `done`, releases the claim, and records the merge in the card's history. `--dry-run` previews, `--merged-pr URL_OR_NUMBER` supplies the merged set without calling GitHub, and `--force` is required to move a stale card held by another agent (and is recorded).

The board is copied into git only when a person explicitly asks. That sync is planned: it will open a pull request with the board's state. The command does not exist yet.

**Board access.** One owner role owns the `board` schema, and only it changes it. Every dev account
connects as its own login role, a member. Members can do everything the commands need, but they
can't edit or delete history, and they can't change the schema. `omni board doctor` shows any
caller its role, its `OMNI_AGENT`, the applied and pending migrations, and any privileges it's
missing. The owner sets this up once, then reruns `migrate` after any change that adds a board
migration:

```bash
# as a database superuser: one owner, one login role per account, the database owned by the owner
#   create role board_owner login;  create role board_<account> login password '...';
#   create database omni_board owner board_owner;
# in the owner's env file only (never an agent's): OMNI_BOARD_OWNER_URL=postgresql://board_owner@.../omni_board
OMNI_AGENT=human core/bin/omni-board migrate                  # applies pending migrations, re-grants every member
OMNI_AGENT=human core/bin/omni-board grant board_<account>    # add an account; `revoke` removes one
```

Every event records the agent's declared `OMNI_AGENT` and the database role that wrote it. The
server sets the role, so two agents sharing one account are told apart by `OMNI_AGENT`, and two
accounts by their roles.
CI is `.github/workflows/ci.yml` (tests, web, path-gated `raga-desktop`, hygiene, traceability, review-tier) and
`.github/workflows/soul-tree-ci.yml` (Soul Tree validate, audit, drift, expand-check). They run in
three tiers:

- **Pull request.** The light gates (`hygiene`, `traceability`, `review-tier`) always run. A
  `changes` job diffs the pull request against its base and starts only the suites the diff can
  affect: a docs-only change runs no suite; a `web/` change runs `web` and `tests` but not the
  Atma API shards; `atma/`, `lib/`, `core/`, `scripts/` or `tests/` runs the shards; `raga-desktop`
  only when `raga/` changed; `bhasa-app` only when Bhasa or the shared bridge contracts changed.
  A change to `.github/workflows/` runs everything.
- **Push to `main`.** The full suite on every merge. Pushes to `main` do not cancel each other:
  the run in flight finishes and the newest pending run replaces older pending ones, so a burst
  of merges is tested as one batch on the latest `main`.
- **Tag `v*`.** `omni-desktop.yml` calls `ci.yml` and `soul-tree-ci.yml` on the tagged commit
  (`verify`, `soul-tree`); `release` needs both to succeed before it publishes the installers.

### Where CI runs

The long jobs (`atma-api` shards, `tests`, `web`) take their runner from a repository variable,
so a machine can point them at its own runners without editing a workflow; leaving the variables
unset keeps everything on GitHub. The quick gate jobs (`hygiene`, `traceability`, `review-tier`,
`changes`, `bhasa-app`) always stay hosted: they take seconds there and would only queue behind
the long jobs on a small self-hosted pool.

| variable | value | unset means |
|---|---|---|
| `OMNI_CI_RUNNER_ATMA` | JSON labels, e.g. `["self-hosted","omni-ci"]` — Linux and macOS runners both take shards | `["ubuntu-latest"]` |
| `OMNI_CI_RUNNER_LINUX` | JSON labels, e.g. `["self-hosted","linux","x64","omni-ci"]` — `tests` and `web` need a Postgres service container, so Linux only | `["ubuntu-latest"]` |
| `OMNI_CI_RUNNER_MACOS` | JSON labels, e.g. `["self-hosted","macOS","ARM64","omni-ci"]` | `["macos-latest"]` |
| `OMNI_CI_PYTEST_WORKERS` | xdist workers per `atma-api` shard, e.g. `4` | `auto` |

`atma-api` starts its own Postgres so that both operating systems can run it: docker `postgres:16`
on Linux, Homebrew's `postgresql@16` on macOS (`initdb` into the runner temp directory, a free
port, stopped at the end of the job). Give a macOS runner a label that matches `OMNI_CI_RUNNER_ATMA`
as well as `OMNI_CI_RUNNER_MACOS` and it takes shards between `raga-desktop` runs.

A pull request whose head branch is in another repository always runs on the hosted default,
whatever the variables say.

A runner joins a label by registering with it:

```bash
./config.sh --url https://github.com/satpat2590/omni-os --token <registration-token> \
  --name <runner-name> --labels self-hosted,linux,x64,omni-ci --work _work --unattended
sudo ./svc.sh install && sudo ./svc.sh start
```

The macOS runner installs the same way with the `osx-arm64` package and `macOS,ARM64,omni-ci`
in place of `linux,x64,omni-ci`.

`ci.yml` also splits the Atma API suite over four shards (`atma-api` matrix); `tests` needs it,
so the required `tests` check still covers every shard when the shards run. On a pull request
the `changes` job may skip them (`tests` still runs when `code` is true); a push to `main`, the
nightly run and a tag call run them. Run a branch by hand with `gh workflow run ci.yml --ref <branch>`.

A headless Pi or OpenCode job on an instance is a registry entry with a spend cap. Instance jobs are not board clients. `monthly_usd` caps that Core job only. External agents and the Atma host gateway keep their own budgets.

```yaml
# core/registry.yaml on the instance branch
jobs:
  dev-triage:
    domain: omni
    harness: pi
    prompt: "Report which registered jobs are overdue."
    monthly_usd: 5
    workdir: $HOME/worktrees/dev-triage
```

## Releases

Every Atma UAT rebuild is a release:

1. Bump `VERSION` (semver; minor for a new feature, patch otherwise), then run
   `python3 scripts/version_sync.py --write`. It stamps the number into the web app's, Bhasa's and
   their desktop shells' package files (`package.json`, its lockfile, `tauri.conf.json`, `Cargo.toml`, its
   lockfile), so the desktop installers carry it too. CI fails a pull request whose packages
   disagree with `VERSION`.
2. Add a `## vX.Y.Z — YYYY-MM-DD` section to `CHANGELOG.md`, grouped by feature, one line per PR.
3. Merge, deploy that merge commit to UAT, then tag it: `git tag -a vX.Y.Z` and a GitHub release
   with the changelog section. The tag push runs the full CI suite (`verify`) and the Soul Tree
   gate (`soul-tree`) beside the package builds; `release` waits for both.

`/.well-known/atma` reports the deployed `release` and `commit`.

### Desktop updates

Pushing the tag also builds the desktop installers (`.github/workflows/omni-desktop.yml`) and
attaches them to the release, with each platform's signed update bundle and `latest.json`. An
installed desktop app reads `latest.json` from the latest release when it opens and every six
hours. When a newer signed build is out, the app offers to restart into it. It checks the
signature against the public key built into the app, and that the signed version matches the
manifest's, so a tampered manifest can't push an older build. The tag must match `VERSION`, or
the build stops.

One-time setup, by the repository owner (agents never hold the key):

1. Generate a keypair: `cd web && npx tauri signer generate -w ~/.tauri/omni-updater.key`.
   Keep the private key and its password somewhere safe: losing them means installed apps can
   no longer update, and every user has to reinstall by hand.
2. In the repository's Settings → Environments, create an environment named `release`:
   - Deployment branches and tags: **Selected**, with one tag rule `v*`. GitHub then refuses
     the environment, and its secrets, to every branch and pull request, even one that edits the
     workflow.
   - Required reviewers: yourself, so each release waits for you to approve its build.
   - Environment secret `TAURI_SIGNING_PRIVATE_KEY` (the private key file's contents) and, if
     you set one, `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`. Environment variable
     `TAURI_UPDATER_PUBKEY` (the `.pub` file's contents).
   Never add the key as a repository secret: those reach any pull request from a branch here.

Without the key a release still ships its installers, with a warning, but it has no
`latest.json`. It still becomes the latest release, so installed apps find no update until the
next signed one. Pull request builds sign with a throwaway key made in CI and point at an
address that serves no updates, so they prove the pipeline without the real key and never offer
an update. A local `scripts/omni-desktop build` has no updater. The Tauri CLI is pinned in
`web/package.json`. Update bundles exist for Apple-silicon macOS, 64-bit Windows, and Linux AppImage. Desktop packaging CI is path-filtered on pull requests (`web/**`, `scripts/omni-desktop`, `scripts/updater_manifest.py`, `.github/workflows/omni-desktop.yml`, `VERSION`) so unrelated pull requests stay off the macOS runners.

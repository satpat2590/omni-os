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
| `classify/omni_ontology.yaml` | `classify/omni_ontology.example.yaml` |

Instance-only tests live in files base does not have, for example
`core/tests/test_instance_registry.py`. A base commit that deletes instance files is merged
with `git merge -s ours`. Atma is the only domain on `main`.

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
| `scripts/omni-dispatch` | Delegates cards. Run with `--execute`. Pi auto-approve is `--execute --approve`. |
| `scripts/install_hooks.py` | `pre-commit`, `commit-msg`, `pre-push` |
| `scripts/review_gate.py` | `auto` vs `human` review tier |

The board is `core/bin/omni-board`. There is one board for this repository. `config/board.yaml` names it (`repo`, `board_id`). `OMNI_BOARD_URL` is the connection string and is not committed. Every checkout uses that same URL. On connect the database's `board.identity` row must match the file; otherwise the command stops with `board not configured` or `board identity mismatch`. The owner runs `omni board migrate` once on that database to stamp the identity. Claims and status changes are compare-and-set on `board.cards.version`: a loser sees `board conflict: OMNI-<id> changed; retry`.

**Board access.** One owner role owns the `board` schema, and only it changes it. Every account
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
CI is `.github/workflows/ci.yml` (tests, web, hygiene, traceability, review-tier) and
`.github/workflows/soul-tree-ci.yml` (Soul Tree validate, audit, drift, expand-check). Both run
on every pull request and every push to `main`.

A headless Pi or OpenCode job on an instance is a registry entry with a spend cap:

```yaml
# core/registry.yaml on the instance branch
jobs:
  dev-triage:
    domain: omni
    harness: pi
    prompt: "Load the omni-board skill. List ready cards and comment on any that lack a clear definition of done."
    monthly_usd: 5
    workdir: $HOME/worktrees/dev-triage
```

## Releases

Every Atma UAT rebuild is a release:

1. Bump `VERSION` (semver; minor for a new feature, patch otherwise).
2. Add a `## vX.Y.Z — YYYY-MM-DD` section to `CHANGELOG.md`, grouped by feature, one line per PR.
3. Merge, deploy that merge commit to UAT, then tag it: `git tag -a vX.Y.Z` and a GitHub release with the changelog section.

`/.well-known/atma` reports the deployed `release` and `commit`.

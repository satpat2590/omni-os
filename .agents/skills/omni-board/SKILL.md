---
name: omni-board
description: Use the shared Omni development board to find work, claim a card, record progress, hand off, or file a new card. Use before starting any Omni change, when you finish or pause one, and whenever you find work outside your card.
---

# The Omni development board

There is one board for this repository. The rules are [The one board](../../../docs/DEVELOPMENT.md#the-one-board). Production and UAT are not connected to it.

Run it through `core/bin/omni-board`. That loads `OMNI_BOARD_URL` and does not fall back to `OMNI_DATABASE_URL`. Set `OMNI_AGENT` on every write. Add `--json` when you need to read the result. On `board conflict: OMNI-<id> changed; retry`, re-read the card and retry. On `board not configured` or `board identity mismatch`, stop. Do not migrate a database that mismatches.

```bash
export OMNI_AGENT=codex            # or claude-code, antigravity, opencode/omni-dev, pi, dsh, human

core/bin/omni-board doctor                       # your role and identity, schema state, what you can't do
core/bin/omni-board status                       # multi-tier snapshot: active, waiters, next runnable (alias: coord)
core/bin/omni-board status --scope base --json   # machine-readable coordination snapshot for one scope
core/bin/omni-board list                         # open cards, actionable first (in_progress -> backlog)
core/bin/omni-board list --domain soul-tree --label missing-node  # filter by domain and/or label(s)
core/bin/omni-board next                         # runnable ready cards ranked by unblock fan-out
core/bin/omni-board next --domain soul-tree      # runnable cards in one domain (cross-domain deps honored)
core/bin/omni-board graph                        # dependency DAG view (--domain, --label, --format text|dot|json)
core/bin/omni-board list --mine                  # what you hold
core/bin/omni-board show 12                      # one card, its domain/labels/metadata, dependencies, and history
core/bin/omni-board add "Short imperative title" --body-file notes.md --scope base --domain platform --priority 2
core/bin/omni-board add "Add literature leaf node" --scope base --domain soul-tree --label missing-node --meta-json '{"node_id":"learning/literature"}' --priority p2 --description "Triage notes" --status ready
core/bin/omni-board edit 12 --domain soul-tree --label rubric-overlap --meta-json '{"drift_tier":1}'
core/bin/omni-board depend 15 --on 12            # declare OMNI-15 depends on OMNI-12 (cycle-checked)
core/bin/omni-board undepend 15 --on 12          # remove dependency edge
core/bin/omni-board claim 12 --branch agent/codex/omni-12-fix-categories
core/bin/omni-board comment 12 "core: 138 passed; api: 105 passed"
core/bin/omni-board link 12 --pr https://github.com/satpat2590/omni-os/pull/7
core/bin/omni-board move 12 review
core/bin/omni-board release 12 --note "stopping: blocked on a decision, see comment"
core/bin/omni-board sync --dry-run                 # preview cards whose linked PRs are merged
core/bin/omni-board sync --force                   # move them to done (including stale claims)
scripts/omni-dispatch delegate 12 --harness antigravity --review-tier auto
scripts/omni-dispatch plan 12 --json             # build structured card brief & launch plan (auto-profiles soul-tree cards)
```

## When a board command is refused

Run `core/bin/omni-board doctor`. It says which role you connect as and which migrations or
privileges are missing.

- **"schema is behind"**: the board lacks migrations that your checkout has. Only the board's
  owner can apply them (`omni board migrate` with `OMNI_BOARD_OWNER_URL`). Don't try to get around
  this: comment on your card with what you couldn't record, and add a card for the owner if there
  isn't one already.
- **"insufficient database privilege"**: your role isn't a member yet, or it lost a grant. The
  owner runs `omni board grant <your role>`.
- Never borrow another account's board URL or the owner's. The role on every event is how the board
  tells accounts apart.
- **`board not configured`**: `OMNI_BOARD_URL` is unset. Do not point the command at an instance database.
- **`board identity mismatch`**: this URL is a different board. Stop. Do not run `migrate`.
- Copying the board into git is planned, and only when a person asks. It will open a pull request with the board's state. That command does not exist yet. Do not invent it.

## Reconciling merged pull requests

`omni board sync` checks the `pr_url` on every open card with `gh pr view`, and moves a card to
`done` when its pull request is merged, releasing the claim and recording the merged PR in the
card's history. It is repeatable: cards already `done` are ignored. Run `sync --dry-run` first.
A merged card held by another agent is refused unless you pass `--force`, which is recorded; use
that for stale claims. `--merged-pr URL_OR_NUMBER` (repeatable) supplies the merged set directly
and skips the GitHub lookup, which is useful when offline or for a card whose PR was not linked.
Bare PR numbers refer to the repository in `config/board.yaml`.

## What the statuses mean

| Status | Meaning | Who moves it there |
|---|---|---|
| `backlog` | Known work, not ready to start. | Anyone adding a card. |
| `ready` | Clear enough that an agent can pick it up. | Whoever refines the card. |
| `in_progress` | Claimed. **Exactly one agent holds it.** | `claim` does this. |
| `review` | A pull request is open on GitHub. | The holder, after pushing to GitHub from the production forgery and opening the PR. |
| `blocked` | Waiting on a decision or another card. Say which in a comment. | The holder. |
| `done` | Merged into public `main` on GitHub (or `instance/<name>` for instance cards), with CI green. | The holder or the owner, after the merge. |
| `dropped` | Not going to happen. Say why. | The owner. |

Moving a card to `backlog`, `ready`, `done` or `dropped` releases the claim.

## Rules

- **Claim before you write code.** If `claim` says the card is held by another agent, don't start
  a parallel version. Comment on the card, or pick another one.
- **Only the holder moves a card.** `--force` exists for the owner and for stale claims. It's
  recorded against you, so say why in `--note`.
- **One card, one branch, one pull request.** If the work splits, add cards and link them in
  comments (`see OMNI-14`).
- **Write the result on the card.** Test output, the decision you need, or why you stopped.
  The next agent reads the card, not your chat history.
- **New findings become cards.** A bug you noticed, a refactor you'd like, a review comment
  outside the change: `add` it with enough context that someone else can start, and don't do it in
  your current branch.
- **Scope.** `base` is work for the public repo. Branches, pushes, GitHub PRs, reviews, and merges
  are done on the production forgery against `github.com/satpat2590/omni-os` (never left only in
  a local bare repo). `instance` is the production `instance/<name>` branch, also done in a
  worktree on the forgery. No card is ever worked on the owner's personal test instance. Roles
  are in `AGENTS.md`.

- **Domain, labels, and metadata.** `domain` is orthogonal to `scope` (`base`/`instance`): use a
  lowercase slug (`^[a-z0-9][a-z0-9-]{0,39}$`, default `platform`, e.g. `soul-tree`, `odin`) so
  subsystem boards share one `OMNI-<id>` namespace and cross-domain dependencies. Repeat `--label`
  to attach tags (e.g. `--label missing-node --label odin`; `--clear-labels` on `edit` clears them),
  and use `--meta-json '<json object>'` for structured triage fields. Cards with `domain=soul-tree`
  automatically activate `profile=soul-tree` (`OMNI_SCOPE=soul-tree`) and `soul-tree-` branch naming
  in `scripts/omni-dispatch` unless `--profile` is explicitly overridden.
- **Priority & status shorthand.** `--priority` accepts `1..5` or `p1..p5` (1 = most urgent,
  default 3). On `add`, `--description` is an alias for `--body`, and `--status ready|backlog` may
  be used alongside `--ready`.

## Multi-tier coordination (concurrent agents)

Up to three agents may work concurrently across tiers on the same board:

- **Tier 1 (`platform`, alias `omni`)**: `core/`, `lib/`, `scripts/`, board/dispatch/CI tooling.
- **Tier 2 (`atma`, `raga`)**: Atma API, Dharma, Dokim, desktop/web app integration, and the Raga music/listening domain.
- **Tier 3 (`soul-tree`, `odin`)**: taxonomy curation (`soul-tree`) and local classifiers (`odin`).

Before claiming a card, run `core/bin/omni-board status` (alias `coord`) to see:
1. **`active_by_tier`**: `in_progress` and `review` cards per domain with `@assignee`, branch, PR, and `unblocks` count.
2. **`waiters`**: open cards blocked on unfinished dependencies, flagging `[CROSS-TIER]` handoffs with each blocker's `(domain, status, @assignee)`.
3. **`next_by_tier`**: the top 3 runnable `ready` cards per domain.

When `claim` is refused because of unfinished dependencies, the error names each blocker's domain, status, and owner (e.g. `OMNI-190 (soul-tree, in_progress, @codex)` or `unassigned`). Coordinate by commenting on the blocker card instead of using `--force`; when the blocker PR merges and moves to `done`, downstream tiers see it in `next` and `status` automatically.

## Writing a good card

The title is an imperative under 70 characters ("Restrict tasks.category to the four roots").
The body says what's wrong or wanted, where it is (paths and lines), what done looks like, and how
to verify it. Priority runs from 1 (now) to 5 (someday); most cards are 3.

## Remote agents with an Atma connection

An agent that cannot run `core/bin/omni-board` on the host can read and file cards through the Atma
bridge instead. Use its MCP tools `board_list`, `board_show`, `board_add` and `board_comment`, or
their REST twins under `/api/board`. A `read` connection can list and show; a `manage` connection
can add and comment. The connection name is the board actor, and `request_id` makes writes
idempotent. `board_list` includes `done` and `dropped` by default so you can dedupe before filing.
Only existing domains and labels are accepted. There are no remote claim, move, link or edit tools;
file the card and leave the development workflow to a coding agent on the host.

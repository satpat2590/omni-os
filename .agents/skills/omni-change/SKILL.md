---
name: omni-change
description: The end-to-end workflow for any change to Omni OS or an Omni instance, from card to merged pull request. Use whenever you're about to edit code, configuration, migrations or docs in an Omni repository.
---

# Making a change to Omni

## 1. Know where you are

```bash
whoami                     # production forgery = all agent work; owner's personal test instance = stop
git -C . rev-parse --show-toplevel && git branch --show-current
```

Roles are in `AGENTS.md`. Names and paths are in `~/.config/omni/host.env` (`host.env.example`).
`$OMNI_ROOT` defaults to `$HOME/omni`.

- **Base** (anything that ships publicly) is done on the production forgery in `$HOME/omni-main`
  and card worktrees (`$HOME/omni-worktrees/omni-<id>`), branched from `main` of the public GitHub
  repo (`github` remote, or `origin` when cloned from GitHub). A local bare repo is not the
  merge destination.
- **Instance** work is also done on the production forgery, branched from `instance/<name>`, in a
  worktree. Never edit `$OMNI_ROOT` in place: production services run from it.
- **The owner's personal test instance** is the owner's alone. Do not run, schedule, or read
  or write there, for base or instance work. If you find yourself there, stop and tell the owner.

## 2. Card and branch

The board is [the one repository board](../../../docs/DEVELOPMENT.md#the-one-board). If a write returns `board conflict`, re-read the card and retry.

Before claiming, check concurrent work across tiers with `core/bin/omni-board status` (alias `coord`,
optional `--scope base|instance` and `--json`). It shows active cards by domain, `[CROSS-TIER]`
waiters with blocker owner/status, and the top 3 runnable cards per domain.

```bash
export OMNI_AGENT=<you>
core/bin/omni-board status --scope base
core/bin/omni-board claim <id>
git fetch github           # or `origin` if cloned directly from GitHub
git worktree add -b agent/$OMNI_AGENT/omni-<id>-<slug> "$HOME/omni-worktrees/omni-<id>" github/main
core/bin/omni-board link <id> --branch agent/$OMNI_AGENT/omni-<id>-<slug>
```

### Concurrent 3-agent & cross-tier handoff protocol

- Each agent works in its own isolated worktree (`$HOME/omni-worktrees/omni-<id>`) off `main` and
  stays inside its tier's domain (`platform`, `atma`, `raga`, `soul-tree`, `odin`).
- Declare cross-tier ordering with `omni-board depend <downstream> --on <upstream>` before starting
  dependent work. If `claim` is blocked, it reports the blocker's `(domain, status, @assignee)` —
  comment on that card rather than bypassing with `--force`.
- When an upstream PR merges, move its card to `done` so waiting tiers immediately see it unblocked
  in `omni-board next` and `omni-board status`.

(Use `omni-sdlc/bin/omni-sdlc branch <repo> <agent> <slug>` where the repo is in `repos.yaml`;
it does the same and places the worktree under `<repo>/.worktrees/`.)

## 3. Change

- Read the code you're changing and the tests that cover it first.
- Stay inside the card. Anything else you'd like to fix becomes a new card.
- Keep base free of anything personal. Run `python3 scripts/hygiene.py` before committing.
- A schema change follows the `omni-migrations` skill.
- Configuration is an env var with a neutral default, documented in the component's README. It is
  never a constant with someone's value in it.

## 4. Test

Use the `omni-test` skill. Run at least the suites for every component you touched, and the full
set before asking for review. Put the counts on the card:

```bash
core/bin/omni-board comment <id> "core 138 passed; atma/api 105 passed; sdlc ALL PASSED"
```

## 5. Commit

One logical change per commit. Write a subject line that says what changed, then a body that says
why and what you verified. End every commit with:

```
Card: OMNI-<id>
Agent: <OMNI_AGENT>
```

Your tool may add its own trailer (`Co-Authored-By: ...`) as well; keep it. CI fails any commit in
a pull request that lacks `Card:` or `Agent:`. `python3 scripts/check_trailers.py origin/main..HEAD`
checks this locally.

## 6. Push, pull request, review

Base pushes, GitHub pull requests, reviews, and merges happen only on the production forgery, using
`gh auth login` scoped strictly to the public base repository. See `AGENTS.md`.

```bash
git push -u github agent/$OMNI_AGENT/omni-<id>-<slug>
gh pr create --repo satpat2590/omni-os --base main --head agent/$OMNI_AGENT/omni-<id>-<slug> \
  --title "<card title>" --body "Card: OMNI-<id>. <what changed, why, what was verified>"
core/bin/omni-board link <id> --pr <url>
core/bin/omni-board move <id> review --note "PR opened on GitHub; awaiting CI and review"
```

- **Never** treat a local bare repo as the merge destination while leaving the public GitHub
  repo stale.
- **Never** open, review, or merge from the owner's personal test instance.

CI must be green. Another agent, or the owner, reviews with the `omni-review` skill. Fix the
findings on the same branch, with the same card.

## 7. After the merge

Merge the PR into `main` on GitHub from the production forgery (`gh pr merge <num> --repo satpat2590/omni-os`),
fast-forward `$HOME/omni-main` from `github/main`, and run `omni-board move <id> done`. Delete the
worktree (`git worktree remove "$HOME/omni-worktrees/omni-<id>"`) once it's merged and clean.

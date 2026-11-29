---
name: omni-change
description: The end-to-end workflow for any change to Omni OS or an Omni instance, from card to merged pull request. Use whenever you're about to edit code, configuration, migrations or docs in an Omni repository.
---

# Making a change to Omni

## 1. Know where you are

```bash
whoami                     # omnidev = sole base dev & GitHub PR account; omni = personal instance only
git -C . rev-parse --show-toplevel && git branch --show-current
```

- **Base** (anything that ships publicly) is done exclusively as `omnidev` in `~/omni-main` and
  card worktrees (e.g. `~/omni-worktrees/omni-<id>`), branched from `main` of the public GitHub
  repo (`github` remote, or `origin` when cloned directly from GitHub). Never treat a local bare
  repo as a final merge destination while leaving the public GitHub repo stale or empty.
- **Instance** work is done as `omni`, branched from `instance/<name>`, in a worktree such as
  `~/worktrees/<card>`. Never edit `~/omni` itself: launchd services run from it. `omni` only pulls
  read-only base updates from public `main` and is **never** used for base coding, PRs, reviews, or
  merges.

## 2. Card and branch

```bash
export OMNI_AGENT=<you>
core/bin/omni-board claim <id>
git fetch github           # or `origin` if cloned directly from GitHub
git worktree add -b agent/$OMNI_AGENT/omni-<id>-<slug> ~/omni-worktrees/omni-<id> github/main
core/bin/omni-board link <id> --branch agent/$OMNI_AGENT/omni-<id>-<slug>
```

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

`omnidev` is the **only** account for base pushes, GitHub pull requests, reviews, and merges, using
`gh auth login` scoped strictly to the public base repository:

```bash
git push -u github agent/$OMNI_AGENT/omni-<id>-<slug>
gh pr create --repo satpat2590/omni-os --base main --head agent/$OMNI_AGENT/omni-<id>-<slug> \
  --title "<card title>" --body "Card: OMNI-<id>. <what changed, why, what was verified>"
core/bin/omni-board link <id> --pr <url>
core/bin/omni-board move <id> review --note "PR opened on GitHub; awaiting CI and review"
```

- **Never** treat a local bare repo (such as `/Users/Shared/omni-os.git`) as a final merge
  destination while leaving the public GitHub repo stale or empty.
- **Never** involve the personal `omni` account in opening, reviewing, or merging base pull
  requests (`omni` only pulls read-only updates from public `main`).

CI must be green. Another agent, or the owner, reviews with the `omni-review` skill. Fix the
findings on the same branch, with the same card.

## 7. After the merge

Merge the PR into `main` on GitHub as `omnidev` (`gh pr merge <num> --repo satpat2590/omni-os`),
fast-forward `~/omni-main` from `github/main`, and run `omni-board move <id> done`. Delete the
worktree (`git worktree remove ~/omni-worktrees/omni-<id>`) once it's merged and clean.

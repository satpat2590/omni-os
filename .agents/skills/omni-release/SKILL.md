---
name: omni-release
description: Publish base pull requests and merges on GitHub from the production forgery, and deploy merged public `main` into the production checkout (`instance/<name>` at `$OMNI_ROOT`) with the owner's OK. Never used on the owner's personal test instance.
---

# Releasing base and deploying to production

Roles are in `AGENTS.md`. Everything here runs on the production forgery: part A opens, reviews,
and merges base PRs, and part B deploys already-merged `main` into production. The owner's
personal test instance is out of scope. The owner updates it by hand. Names and paths are in
`~/.config/omni/host.env` (`host.env.example`). `$OMNI_ROOT` defaults to `$HOME/omni`.

> **Hard rule:** A local bare repo is not the merge destination. Public GitHub `main`
> (`github.com/satpat2590/omni-os`) is the source of truth for base.

## Part A: Open, review, and merge base PRs (production forgery)

| Name | What |
|---|---|
| `github` (or `origin`) | `https://github.com/satpat2590/omni-os.git` |
| `$HOME/omni-main` | Clean `main` checkout tracking `github/main` |
| `$HOME/omni-worktrees/omni-<id>` | Per-card worktrees |

```bash
gh auth login --hostname github.com --git-protocol https
gh auth setup-git
```

### 1. Push and open the PR

```bash
cd "$HOME/omni-worktrees/omni-<id>"
python3 scripts/hygiene.py
python3 scripts/check_trailers.py github/main..HEAD
git push -u github agent/$OMNI_AGENT/omni-<id>-<slug>
gh pr create --repo satpat2590/omni-os --base main --head agent/$OMNI_AGENT/omni-<id>-<slug> \
  --title "<card title>" \
  --body "Card: OMNI-<id>. <what changed, why, what was verified>"
core/bin/omni-board link <id> --pr <url>
core/bin/omni-board move <id> review --note "PR opened on GitHub"
```

CI must be green and reviewed (`omni-review`) before merging.

### 2. Merge on GitHub and fast-forward local `main`

```bash
gh pr merge <pr-number> --repo satpat2590/omni-os --merge --delete-branch
cd "$HOME/omni-main"
git fetch github && git checkout main && git merge --ff-only github/main
core/bin/omni-board move <id> done --note "Merged PR #<pr-number> to github/main"
```

Fast-forward an optional local bare mirror from `github/main` only after the GitHub merge.

## Part B: Deploy merged base to production (production forgery, owner's OK)

Pull already-merged commits from `github.com/satpat2590/omni-os` (`public` remote) into
`instance/<name>`. Get the owner's explicit OK for this deploy first. Do not merge into
`$OMNI_ROOT` without reading the diff.

```bash
cd "$OMNI_ROOT"
git fetch public                                         # public -> https://github.com/satpat2590/omni-os.git
git diff --stat HEAD public/main                         # what will change
git diff --name-only --diff-filter=D HEAD...public/main  # what base deletes
```

1. **Deletions.** If base deletes files the instance still uses, merge, then restore those
   paths from the pre-merge commit (`git checkout <pre> -- <paths>`) and commit "instance: keep ...".
2. **New settings.** Base defaults are neutral. Set real values in the instance env file
   before restarting anything.
3. **Migrations.** Back up first (`pg_dump -Fc`, and verify the dump restores), then run the
   Atma and core migrations.
4. **Restart only the services whose code changed** (`sudo launchctl kickstart -k
   system/<label>`), then check their routes and `omni check`.
5. **Run the instance's own tests** (`core/tests/test_instance_registry.py` and the suites).

Record what you did on the card.

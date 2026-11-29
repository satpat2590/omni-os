---
name: omni-release
description: Publish base pull requests and merges directly to GitHub as `omnidev`, and pull read-only updates from public `main` into a personal instance (`omni`). Use as `omnidev` when opening or merging base PRs on GitHub, or as `omni` when pulling merged public `main` into `instance/<name>`.
---

# Releasing base and updating a personal instance

`omnidev` is the **sole** account for base development, GitHub pull requests, reviews, and merges.
The personal `omni` instance is strictly a **read-only consumer** of public `main` from GitHub —
`omni` is **never** used to write base code or to open, review, or merge base PRs.

> **Hard rule:** Never treat a local bare repo (such as `/Users/Shared/omni-os.git`) as a final
> merge destination while leaving `github.com/satpat2590/omni-os` stale or empty. Public GitHub
> `main` is the single canonical source of truth for base.

## Part A: Open, review, and merge base PRs (as `omnidev` ONLY)

### Remotes and auth (`omnidev`)

| Name | What |
|---|---|
| `github` (or `origin`) | `https://github.com/satpat2590/omni-os.git`: the canonical public base repo |
| `~/omni-main` | Clean `main` checkout tracking `github/main` |
| `~/omni-worktrees/omni-<id>` | Per-card worktrees for `agent/<agent>/omni-<id>-<slug>` branches |

Authenticate `omnidev` with GitHub credentials scoped strictly to the public base repository:

```bash
gh auth login --hostname github.com --git-protocol https
gh auth setup-git
```

### 1. Push the card branch and open the PR on GitHub

```bash
cd ~/omni-worktrees/omni-<id>
python3 scripts/hygiene.py
python3 scripts/check_trailers.py github/main..HEAD
git push -u github agent/$OMNI_AGENT/omni-<id>-<slug>
gh pr create --repo satpat2590/omni-os --base main --head agent/$OMNI_AGENT/omni-<id>-<slug> \
  --title "<card title>" \
  --body "Card: OMNI-<id>. <what changed, why, what was verified>"
core/bin/omni-board link <id> --pr <url>
core/bin/omni-board move <id> review --note "PR opened on GitHub"
```

CI runs on the pull request. It must be green and reviewed (`omni-review`) before merging.

### 2. Merge on GitHub and fast-forward local `main`

```bash
gh pr merge <pr-number> --repo satpat2590/omni-os --merge --delete-branch
cd ~/omni-main
git fetch github && git checkout main && git merge --ff-only github/main
core/bin/omni-board move <id> done --note "Merged PR #<pr-number> to github/main"
```

If an optional local bare mirror exists on the machine, you may optionally fast-forward it from
`github/main` *after* the GitHub merge — never instead of GitHub.

## Part B: Pull read-only base updates into the personal instance (as `omni`)

`omni` never pushes to base and never opens or merges base PRs. It only pulls already-merged
commits from `github.com/satpat2590/omni-os` (`public` remote) into `instance/<name>`. Never merge
into `~/omni` blind: services run from it.

```bash
cd ~/omni
git fetch public                                         # public -> https://github.com/satpat2590/omni-os.git
git diff --stat HEAD public/main                         # what will change
git diff --name-only --diff-filter=D HEAD...public/main  # what base deletes
```

1. **Deletions.** If base deletes files the instance still uses (its own services, specs or
   tools), merge, then restore exactly those from the pre-merge commit
   (`git checkout <pre> -- <paths>`) and commit "instance: keep ...".
2. **New settings.** Base defaults are neutral. Set the instance's real values in its env file
   before restarting anything.
3. **Migrations.** Back up the database first (`pg_dump -Fc`, and verify the dump restores), then
   run the Atma and core migrations.
4. **Restart only the services whose code changed** (`sudo launchctl kickstart -k
   system/<label>`), then check their routes and `omni check`.
5. **Run the instance's own tests** (`core/tests/test_instance_registry.py` and the suites).

Record what you did on the card.

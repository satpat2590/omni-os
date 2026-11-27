---
name: atma-soul-tree
description: How to inspect, edit, validate, diff, sync, and submit pull requests for Atma's decoupled open-source Soul Tree (`atma/soul_tree/omni_soul_tree.yaml`) using the CLI-first backend (`atma/bin/atma`).
---

# Editing Atma's Soul Tree

Atma's tag hierarchy is called the **Soul Tree**. Its canonical open-source catalog lives in
`atma/soul_tree/omni_soul_tree.yaml` and is completely **decoupled from user tasks**
(`public.tasks` and `public.task_completions`). Contributors and agents evolve the Soul Tree via
CLI commands and pull requests, while users can swap to custom Soul Tree files without losing task
history.

## Schema contract

Every Soul Tree YAML file follows version `1`:

```yaml
version: 1
name: omni-soul-tree
roots:
  - physical
  - mental
  - financial
  - social
nodes:
  - id: mental/languages
    name: Languages
    category: mental
    parent: null
    description: Practicing and acquiring human languages.
    outcome: I intend to practice or learn a language.
    examples:
      - Practice a language
    governance: null
```

Invariants enforced by `atma tree validate`:
- `version` is `1` and `roots` are drawn from `physical`, `mental`, `financial`, `social`.
- Every node has a unique canonical slug `id` of the form `<category>/<slug>` (top-level) or
  `<parent>/<slug>` (nested), lowercase hyphenated segments only.
- Every `parent` exists in the same `category` with no cycles.
- Sibling names under the same parent are unique (case-insensitive) and at most 50 characters.
- Every node has a non-empty `description` and first-person `outcome` hypothesis (used by
  classifiers and review).
- Content in `omni_soul_tree.yaml` must stay 100% neutral and public (no personal names, emails,
  machine paths, or private domains).

## Workflow: branch, edit via CLI, validate, diff, open PR

Follow `omni-change` (claim a card and branch in a worktree off `main`), then edit the Soul Tree
through `atma/bin/atma` rather than hand-editing IDs so ordering and descendant paths stay clean.

### 1. Inspect the current Soul Tree

```bash
atma/bin/atma tree show
atma/bin/atma tree show --category mental
atma/bin/atma tree show --json
```

### 2. Apply mutations with the CLI

Add a new node:
```bash
atma/bin/atma tree add "Pitch Accent" \
  --category mental \
  --parent mental/languages/japanese \
  --description "Japanese pitch accent patterns and pronunciation drills." \
  --outcome "I intend to practice Japanese pitch accent." \
  --example "Practice Japanese pitch accent"
```

Move a node (automatically rewrites descendant IDs and blocks cycles or cross-category moves):
```bash
atma/bin/atma tree move mental/languages/japanese/pitch-accent \
  --parent mental/languages/japanese/listening
```

Move a nested node back to top-level under its root category:
```bash
atma/bin/atma tree move mental/some/node --parent root
```

Rename a node (updates slug and descendant IDs):
```bash
atma/bin/atma tree rename mental/languages/japanese/listening --name "Listening Comprehension"
```

Remove a leaf (or an entire subtree with `--recursive`):
```bash
atma/bin/atma tree remove mental/languages/japanese/pitch-accent
atma/bin/atma tree remove mental/languages/japanese/old-branch --recursive
```

### 3. Validate and review the diff

```bash
atma/bin/atma tree validate
atma/bin/atma tree validate --json
git diff atma/soul_tree/omni_soul_tree.yaml
```

To compare two Soul Tree YAML files semantically (added, removed, moved, modified):
```bash
atma/bin/atma tree diff path/to/proposed_soul_tree.yaml
atma/bin/atma tree diff path/to/proposed_soul_tree.yaml --json
```

### 4. Preview database sync (optional, non-destructive)

Syncing adds missing nodes to `public.tags` with `auto_created=false` and never deletes tasks or
completion history:

```bash
atma/bin/atma tree sync --dry-run
atma/bin/atma tree sync --json
```

### 5. Hygiene, tests, commit, and PR

```bash
python3 scripts/hygiene.py
(cd atma/api && ATMA_TEST_SERVER_URL="postgresql:///postgres?host=$HOME/pgdata&port=5434" .venv/bin/python -m pytest -q tests/test_soul_tree_cli.py)
```

Commit with `Card: OMNI-<id>` and `Agent: <OMNI_AGENT>` trailers, verify with
`python3 scripts/check_trailers.py origin/main..HEAD`, push your branch, and open a pull request
for Soul Tree review.

## Using a custom or swapped Soul Tree

Every `atma tree` subcommand accepts `--file <path/to/custom_tree.yaml>`. Because user tasks live
in `public.tasks` independently of the YAML catalog, you can validate, diff, and sync an alternate
Soul Tree file without mutating or deleting any task history.

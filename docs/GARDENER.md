# Gardener

Gardener grows the Soul Tree. It reads Dharma through `dharma_tasks` and `dharma_audit`
to find gaps and leaves the owner's tasks and tags untouched. Describe a goal and Gardener
can propose reusable nodes, examples, facets and links to existing Dokim proof groups.
The [manifest](../.agents/agents/gardener/manifest.yaml) limits edits to tree data.
Route missing [exam packs](../atma/exams/README.md), benchmark cases and Odin changes
to separate cards. If expansion needs new cases, land those before syncing.

Run `gardener` to resume a Pi worktree, `gardener --new` for a new conversation, or
`gardener trace [latest|list|stats|<file>] [--json]` to inspect session telemetry.

## Checking Odin after any tree edit

Run `atma/bin/atma soul-tree drift --against trained`. CI runs this for every author.
`current` means the tree matches the last snapshot marked trained. `stale` means the
tree changed. Use the tier below to choose a candidate refresh. This comparison cannot
tell which model a particular host has activated. A Tier 0 refresh can still differ
from the trained baseline. Use `--against latest` to inspect changes since the last snapshot.

## Releasing a batch

Say **sync Odin** as a standalone instruction. Pi finds or creates and claims a base
card as `pi`, leaves the batch unstaged, and invokes `gardener_sync_odin`. The tool
requires an independent read-only review of the current Git content. It checks
structural validity, semantic collisions, benchmark expansion, hygiene and trailers.
It rejects edits outside the manifest or manual edits to snapshots and pack metadata.

Drift uses the last snapshot marked trained. A newer untrained snapshot may exist.
The release tool runs classifier tests and selects the minimum drift tier.

| Tier | Candidate | Pack version |
| --- | --- | --- |
| 0 | Re-embed with the existing local encoder, using the backend Atma ships as its default | Patch |
| 1 | Train and calibrate a prototype head | Minor |
| 2 | Train a PyTorch encoder and score its exported ONNX logits | Minor |

The trainer receives only `dev_cal`. The complete holdout and the trained-node
regression cohort must each reach at least 90% coverage and at most 7% wrong answers.
Never tune on holdout. Failed gates leave the version and snapshot unchanged.
A Tier 0 snapshot records a refresh without claiming retraining. Other tiers record
a trained snapshot with candidate metrics. The tree schema version stays unchanged.

Release also runs:

- cheap second-opinion triage (`scripts/review_triage.py`): structural and classifier
  changes always require review
- Dharma cohort replay (`scripts/dharma_cohort.py`): zero regressions on owner-confirmed labels
  when `OMNI_DHARMA_COHORT` supplies cases. Without cases the gate records zero checks.
- artifact publish (`scripts/odin_artifacts.py`): a snapshot is never marked trained if
  the candidate exists only on the originating machine. After merge, verify retrievability
  with `python3 scripts/odin_artifacts.py verify --snapshot <snapshot.json>`

Gardener publishes candidate files to `ATMA_ODIN_ARTIFACT_STORE` (default cache under the
user cache dir) and records a content-hash locator. The worktree `gardener-candidates`
directory is a staging area, not a trained artifact.
It pushes a review branch, opens or updates the PR and links the board card.
Review the metrics, tree changes and snapshot before merging. Model activation
and production deployment remain separate. A failed push or PR creation can be
retried by saying **sync Odin** with the same card and clean release commit.
Reconcile a diverged branch before the next batch. Keep the worktree until artifacts
have been retained for deployment.

## Adding many nodes at once

For a separate Soul Tree contributor, `atma soul-tree import batch.yaml` adds a file of nodes with their benchmark cases, whole or not
at all. It validates, audits and expand-checks the result first and lists every problem the batch
would introduce; `--dry-run` stops there. The file has two lists: `nodes` (the fields of the tree
file; the ID is the parent's ID plus the name) and `cases` (`id`, `title`, `node`, `split`).

Gardener can preview with `--dry-run`. Benchmark writes belong to the separate contributor.
After a large batch, the Odin maintainer can refit confidence with `scripts/fit_flat_fusion.py` (dev_cal only), then
check `--report`. Tasks that were routed automatically or are still waiting are routed again by the
daily pass when the tree, its text or the model changes.

## Pi tester loop

`.pi/soul-tree-dev.yaml` is the Soul Tree Pi dev config. `scripts/soul_tree_pi_loop.py`
reviews unclassified and below-gate UAT tasks plus owner feedback, can run probe-suite
over the curated and real benchmarks, deduplicates cards, and hands new cards to the
curator. With no fixture flags it loads live read-only `atma task list`, `atma task feedback`,
`atma soul-tree dharma-audit`, and `omni-board list --json`. The loop never rewrites tags.
Gardener's `dharma_audit` tool returns aggregate counts only and never rewrites manual tags.

Schedule it from the instance registry using the commented `soul-tree-pi-loop` job in
`core/registry.example.yaml`.

## Local setup

Link `scripts/gardener` into PATH from a persistent base checkout. Install Pi, Git and
authenticated GitHub CLI. When `OMNI_DEV_ROOT` is unset, the launcher and `gardener_sync.py`
derive the base checkout from the repository containing `scripts/gardener` (never an implicit
`~/omni-main` fallback) and place the worktree beside it at `<parent>/omni-worktrees/gardener`.
Both refuse `instance/*` checkouts and `OMNI_ROOT`. Override the paths with `OMNI_DEV_ROOT`,
`OMNI_WORKTREES_DIR`, and `OMNI_GARDENER_WORKTREE`. The base checkout supplies the board CLI
and its environment. The board is [the one repository board](DEVELOPMENT.md#the-one-board), not a board of its own.
For model training, from the repository root run

```sh
uv venv --python 3.12 ~/.local/share/omni/gardener
uv pip install --python ~/.local/share/omni/gardener/bin/python -r atma/api/requirements-dev.txt torch transformers onnx onnxscript scikit-learn
```

Set `OMNI_GARDENER_PYTHON` to use another interpreter. Set `ATMA_NLP_DIR` to the
local encoder, verifier and tokenizer directory. Tier 2 uses the trainer's default
backbone unless `GARDENER_ENCODER_MODEL` specifies another model ID or local directory.
The first run may download weights. A failed candidate never authorizes publication.
The independent Pi reviewer inherits only basic path, identity and locale settings,
`OMNI_SCOPE`, and `OPENROUTER_API_KEY` for the project's configured provider. It runs
with `OMNI_GARDENER_SUBAGENT=1`. Other providers must use Pi's own authentication
store. Database URLs and unrelated credentials stay out of the reviewer's environment.

Pi's `--approve` flag grants project trust for this run so headless Gardener can load
repository extensions; it does not gate individual tool calls. Pi's shell runs with the
local account's permissions. Scope checks do not provide an operating system sandbox.

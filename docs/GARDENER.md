# Gardener

Gardener grows the Soul Tree. It reads Dharma through `dharma_tasks` and `dharma_audit`
to find gaps and leaves the owner's tasks and tags untouched. Describe a goal and Gardener
can propose reusable nodes, examples, facets and links to existing Dokim proof groups.
The [manifest](../.agents/agents/gardener/manifest.yaml) limits edits to tree data.
Route missing [exam packs](../atma/exams/README.md), Odin changes and edits to existing
benchmark cases to separate cards.

Run `gardener` to resume a Pi worktree, `gardener --new` for a new conversation, or
`gardener trace [latest|list|stats|<file>] [--json]` to inspect session telemetry.

## Growing the tree

Ask for it in the session, or run it unattended (the redirect matters: Pi waits for piped input):

```sh
gardener -p "Grow the Soul Tree. Work three rounds, themes of your choice." </dev/null
```

Each round uses two tools, both backed by `scripts/gardener_batch.py`:

1. `soul_tree_gaps` takes a theme. A separate model makes up 40 tasks people would type, and the tool
   shows where Odin files each one today: nowhere, unsure, stops at a parent, or lands.
2. `soul_tree_add_nodes` takes the nodes Gardener proposes and adds them whole or not at all.
   Another separate model writes four test tasks per node. It is told what the node is, not its
   examples, and Gardener never sees the two that go to holdout. Reworded copies of an example are
   thrown away. The batch is refused when:
   - it breaks a schema, rubric or duplicate rule;
   - another branch already answers for most of a node's examples;
   - none of a node's development tasks reach it;
   - a task that used to go to the right node now goes to a new one.

A refused draft stays in the worktree's Git directory with its test tasks, so a retry sends only the
changed nodes and cannot draw easier tasks. The local encoder is required (`ATMA_NLP_DIR`, found
automatically in `.omni-local/nlp` of the base checkout).

## Activities that belong to two roots

Yoga is exercise and mental practice. It has **one node**, in the root of what it mainly builds in the
person doing it (coaching a football team builds people skills, so it is social, not physical), and
names a **second home** in another root with `also_in`. Every task on it, or under it, is tagged with
both. Use one only when nearly every ordinary task builds both (at least four of five you write down).
When it depends on the task, as with dinner for friends, leave it out. Studying yoga philosophy is
a different activity and gets its own node.

- **Routing** scores one node, so two copies never compete. The second tag is as sure as the first.
  It takes the one spare place on the task, so a guessed third area is only suggested.
- **Points** are awarded once per check-in and shared equally between the two nodes. Level comes from
  the more practised of the two paths, so a second home never pays twice.
- **Limits:** one second home per node, always in a different root. A child inherits its parent's
  unless it names its own.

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

Gardener uses `soul_tree_add_nodes` instead and can only preview an import with `--dry-run`.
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

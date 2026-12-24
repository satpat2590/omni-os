# Gardener

Run `gardener` to resume a dedicated Pi worktree or `gardener --new` for a new conversation.
Describe your goals. Gardener generalizes them into reusable Soul Tree concepts, works out how each
one is proved, and can change related Odin classifier code and tests under the Gardener manifest.
Proof means the Dokim groups in `atma/soul_tree/dokim_groups.yaml` and the question packs in
[`atma/exams/`](../atma/exams/README.md). Its tree view shows the proof of every node it lists. Normal
Soul Tree and Odin agents retain their own separate scopes.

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

Gardener retains model files under the worktree Git directory in `gardener-candidates`.
It pushes a review branch, opens or updates the PR and links the board card.
Review the metrics, classifier changes and snapshot before merging. Model activation
and production deployment remain separate. A failed push or PR creation can be
retried by saying **sync Odin** with the same card and clean release commit.
Reconcile a diverged branch before the next batch. Keep the worktree until artifacts
have been retained for deployment.

## Adding many nodes at once

`atma soul-tree import batch.yaml` adds a file of nodes with their benchmark cases, whole or not
at all. It validates, audits and expand-checks the result first and lists every problem the batch
would introduce; `--dry-run` stops there. The file has two lists: `nodes` (the fields of the tree
file; the ID is the parent's ID plus the name) and `cases` (`id`, `title`, `node`, `split`).

After a large batch, refit the confidence with `scripts/fit_flat_fusion.py` (dev_cal only), then
check `--report`. Tasks that were routed automatically or are still waiting are routed again by the
daily pass when the tree, its text or the model changes.

## Local setup

Link `scripts/gardener` into PATH from a persistent checkout. Install Pi, Git and
authenticated GitHub CLI. The launcher defaults to `~/omni-main` and
`~/omni-worktrees/gardener`. Override these with `OMNI_DEV_ROOT` and
`OMNI_GARDENER_WORKTREE`. The base checkout supplies the board CLI and its environment. The board is [the one repository board](DEVELOPMENT.md#the-one-board), not a board of its own.
For model training, from the repository root run

```sh
uv venv --python 3.12 ~/.local/share/omni/gardener
uv pip install --python ~/.local/share/omni/gardener/bin/python -r atma/api/requirements-dev.txt torch transformers onnx onnxscript scikit-learn
```

Set `OMNI_GARDENER_PYTHON` to use another interpreter. Set `ATMA_NLP_DIR` to the
local encoder, verifier and tokenizer directory. Tier 2 uses the trainer's default
backbone unless `GARDENER_ENCODER_MODEL` specifies another model ID or local directory.
The first run may download weights. A failed candidate never authorizes publication.
Pi's shell runs with the local account's permissions. Scope checks do not provide
an operating system sandbox.

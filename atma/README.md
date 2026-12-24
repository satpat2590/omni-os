# Atma

Atma is the growth core of Omni OS. You live as usual and enter what you do. Atma maps each task onto your Soul Tree, and completed tasks earn points that roll up the tree, coloring your soul. It runs on its own and as the built-in domain of Omni OS (see [what Omni OS is](../docs/OMNI-OS.md)). It is organized around three decoupled pillars:

- **Dharma** — Personal task manager, routines, schedules, and completions (`atma dharma ...` / `atma task ...`), decoupled from the Soul Tree so any person, organization, or group can swap its own taxonomy without losing task history.
- **Soul Tree** — Unbounded hierarchical/graph taxonomy of subjects & skills (`atma/soul_tree/omni_soul_tree.yaml`), curation tooling (`atma tree` / `atma soul-tree`), and the swappable classification & training pipeline (`api/utils/classifiers/`, `scripts/atma-classify`, `scripts/atma-distill`, `scripts/atma-train`).
- **Dokim** — Governance rules, verification, testing, and validated point awarding. It stores evidence for completions and an append-only ledger of verdicts on them (see [the data model](../docs/DATA-MODEL.md#completion-proof-dokim)). [Level exams](exams/README.md) test how good you are at a language or a subject such as CFA Level I, and prove study; Opt-Out Exams that award points are future work.

It ships with a **CLI-first backend** (`atma/bin/atma`), an MCP bridge (`mcp/`), and a native Mac application.

## CLI quickstart

```bash
atma/bin/atma install-cli          # install `atma` onto ~/.local/bin
atma migrate                       # apply pending Atma SQL migrations
atma dharma list                   # list Dharma tasks (alias for `atma task list`)
atma dharma add "Practice piano"   # create a Dharma task (or `atma add-task` for interactive menu)
atma complete-task                 # interactive picker (or `atma dharma complete <id>`)
atma tree show                     # inspect the Soul Tree (alias: `atma soul-tree`)
atma tree validate                 # validate Soul Tree YAML
atma tree sync                     # sync Soul Tree nodes into public.tags
scripts/atma-classify eval         # evaluate hierarchical root -> leaf classification
scripts/atma-classify eval --benchmark real   # the same on real task phrasing
```

## Classification

No model is required: see [tagging tasks with or without a model](../docs/ATMA-CLASSIFIERS.md) for every option, from Dharma only to a fine-tuned model.

A new task is tagged in this order: the activity catalog, then the Soul Tree classifier. The
catalog (`atma/soul_tree/activity_catalog.yaml`, shipped with the Soul Tree, or a Soul Tree Pack's
`catalog_file`) pre-tags everyday activities ("leg day", "run 5k", "read 20 pages", "meditate 10
min") onto tree nodes. A bare title that equals an entry or one of its aliases, or has the same
content words once filler and numbers are dropped, is tagged with confidence 1.0 and
`source: catalog`, with no model; a catalog errand ("do the dishes") is filed as an errand.
Questions, negations and titles with a description go to the classifier. `atma soul-tree validate`
fails when a catalog entry points at a node the tree doesn't have. A
route at or above the auto-tag confidence links its tags, and a task can carry tags in two roots
(a skill and a venture, say). A weaker route is stored on the task as a `suggestion` and the task
stays `pending` for the daily pass (03:00, or **Classify now**), which also picks up tasks captured
without any classification. A category you choose is a constraint: a route into another root is
only a suggestion. Choosing a tag yourself, or changing the category, records a row in
`classification_feedback`, the labels the classifier is evaluated and distilled on.

| Setting | Default | Meaning |
|---|---|---|
| `ATMA_CLASSIFIER` | `hierarchical` | `catalog` turns Soul Tree routing off: only activity catalog hits are tagged, with no model loaded. |
| `ATMA_ACTIVITY_CATALOG` | unset | Catalog file to use; `""` turns the catalog off. Unset: the pack's catalog, else `activity_catalog.yaml` beside the Soul Tree YAML. |
| `ATMA_DOKIM_GROUPS` | unset | Dokim groups file to use; `""` turns them off. Unset: the pack's `dokim_file`, else `dokim_groups.yaml` beside the Soul Tree YAML. |
| `ATMA_CLASSIFIER_BACKEND` | `flat_fusion` | `flat_fusion` or `local` (both offline), `decision`, `llm`, or `module:Class`. Remote backends fall back to `local`. |
| `ATMA_CLASSIFIER_NLP_DIR` | unset | ONNX encoder directory for the offline backends. Without it they match words only. |
| `ATMA_AUTOTAG_MIN_CONFIDENCE` | `0.65` | Link tags at or above this confidence; below it, keep a suggestion. Unset, a calibration's fitted gate applies. |
| `ATMA_CLASSIFIER_CALIBRATION` | unset | Calibration JSON from `atma-classify calibrate`. Remaps the backend's confidence to how often it is right on real tasks. |
| `ATMA_CLASSIFIER_MULTI_ROOT` | `1` | `0` limits a task to one tag. |
| `ATMA_LEGACY_AUTOTAG` | unset | `1` restores the background LLM tagger for category-only API captures. It can invent tags. |

### Distilling a local decision model

The `decision` backend asks one bounded-choice question per tree level. A small model can be
trained to answer those questions from three sources: your corrections (`atma task feedback
--json`), reviewed cases in the benchmark format, and cases a strong teacher model writes for each
node (`scripts/atma-distill teacher-prompts`). `scripts/atma-distill build` turns them into one
row per level, `{state, questions, gold}`, by walking the real classifier with the gold answers,
so training requests are identical to inference requests. Pass `--exclude` with the evaluation
benchmark so it keeps measuring unseen phrasing.

Serve the trained model on this machine and point the backend at it:

| Setting | Meaning |
|---|---|
| `ATMA_JEV_LOCAL_URL` | Loopback URL of a Jev-compatible decision server, e.g. `http://127.0.0.1:8426`. When set, it is the only provider: task text is never sent elsewhere. |
| `ATMA_JEV_LOCAL_MODEL` | Model name to request (default `laya-atma`). |

Promote it only when `scripts/atma-classify eval --benchmark real --backend decision` beats the
`local` backend on exact path and wrong-answer rate.

A model distilled from teacher-written tasks is overconfident on how you actually phrase tasks, so
calibrate it on real labeled cases before trusting the auto-tag gate:

    scripts/atma-classify calibrate --backend decision --multi-root --model laya-atma --out calibration.json

The fit is a monotone two-parameter (Platt) map, so it never changes which tag wins. It applies
only to results the model itself produced; a fallback to `local`, or a catalog match, keeps its own
confidence. The report is cross-validated, each case remapped by a fit that never saw it, and the
file records the lowest gate whose held-out precision reaches `--target-precision` (default 0.93)
on at least a tenth of the answered cases, or none if no gate does.
Set `ATMA_CLASSIFIER_CALIBRATION` to the file and leave `ATMA_AUTOTAG_MIN_CONFIDENCE` unset to use
that gate. Refit after every retrain: a calibration belongs to one model.

## Native app & routines

Choose **New task** to set the activity, outcome, tag and schedule together. Automatic tagging considers the activity and outcome. Choosing a tree path yourself takes precedence over classification. In **Edit task**, keep the current tags, select a replacement or switch back to automatic classification.

For a daily gym goal choose **Daily**. For gym every third day choose three. For three flexible gym days choose **Days per week** and three. The task list shows the current count and target. See [Points](#points) for what a check-in earns. Once today's check-in or the period target is recorded, the check-in control is disabled. **History** retains each recorded completion and optional note after edits or archival. **Soul Tree** uses the current tree for rollups.

## Points

A check-in earns **10 × path level × streak**, rounded, and at least 1.

| Part | How it grows |
|---|---|
| Path level | A path is a skill: the second level of the Soul Tree, such as Languages → Japanese, with everything under it. Level 2 takes 5 days of practice, level 3 takes 15, level 4 takes 30, up to level 10 at 225. Each level adds 20%. Levels never drop. A task on a broad area only, such as Movement, stays at level 1. |
| Streak | Each week you keep a routine adds 10%, up to double. A missed week takes one step back. A weekly routine is kept by meeting its target, a daily one by checking in on 6 of 7 days. |
| Quality | One-off tasks only: 4 or 5 adds 20%; 1 or 2 takes 20% off. A routine pays for showing up. |
| Late | A task finished after its due date earns half. |

Errands earn nothing. The award and its parts are stored with the check-in (`check_in.award`) and never
recalculated. Whether the points are verified is Dokim's decision. The numbers live in
`api/utils/points.py`.

## Structure

* `soul_tree/` — version-controlled Soul Tree YAML (`omni_soul_tree.yaml`) and pure schema/validation/diff/sync operations (`schema.py`), kept separate from user tasks so Soul Trees are swappable and PR-editable (see `.agents/skills/atma-soul-tree/SKILL.md`).
* `cli.py` & `bin/atma` — CLI-first task, migration, and Soul Tree interface (interactive terminal menus for humans, `--json` for agents and dashboards).
* `api/` — domain logic, append-only SQL migrations (`000`–`013`), governed classification, swappable hierarchical classifiers (`api/utils/classifiers/`), routines, and optional FastAPI interface.
* `mcp/` — scoped local MCP bridge and Telegram phone pilot. See [Atma MCP setup](mcp/README.md) and [Omni's data model](../docs/DATA-MODEL.md).

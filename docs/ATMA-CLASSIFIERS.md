# Tagging tasks with or without a model

Atma works without Odin. Dharma (tasks, routines, errands, completions, proof) never needs a
classifier, and a fresh install already tags tasks with an offline scorer that downloads nothing.
A model only makes the tags better. This page lists every way a task gets onto the Soul Tree,
from none at all to a fine-tuned model, what each needs, and how to switch.

Capture tries, in order: a catalog activity, then the configured Soul Tree backend. A route
at or above the auto-tag gate links its tags. A weaker one is kept as a suggestion and retried by
the daily pass. Nothing is ever lost by tagging poorly: an untagged task is still tracked and
completed, and it earns its points when it is tagged later.

## The options

| # | Option | Needs | Set |
|---|---|---|---|
| 1 | Dharma only | nothing | `ATMA_CLASSIFIER=catalog` |
| 2 | You pick the tag | nothing | the app's tree picker, or `tag_id` over MCP/REST |
| 3 | Activity catalog | nothing | always on |
| 4 | Flat fusion | nothing (better with the optional ~110 MB ONNX encoder) | default `ATMA_CLASSIFIER_BACKEND=flat_fusion` |
| 5 | Your own model | any OpenAI-compatible endpoint | `ATMA_CLASSIFIER_BACKEND=llm` + `OMNI_AI_*` |
| 6 | The connected agent | an MCP or REST client | `atma_preview_task`, `atma_list_tags`, `tag_id` |
| 7 | A distilled decision model (Odin) | a served model on this machine | `ATMA_CLASSIFIER_BACKEND=decision` + `ATMA_JEV_LOCAL_URL` |

### 1. Dharma only

`ATMA_CLASSIFIER=catalog` turns Soul Tree routing off. Tasks matching a catalog activity
are still tagged; everything else is filed without tags and waits. Use it to run Atma purely as a
task manager.

### 2. You pick the tag

Choose the tree path in the app's **New task** or **Edit task**, or pass `tag_id` to
`atma_create_task` / `atma_update_task` or `POST /api/tasks`. `atma_list_tags` lists the tree's
paths. The CLI's `atma add-task --category` narrows routing to one root but does not pick a tag. A chosen tag always wins over classification, and it is recorded in
`classification_feedback`, which is what a model is later evaluated and trained on.

### 3. Activity catalog

Everyday activities ("leg day", "run 5k", "read 20 pages", "meditate 10 min") are pre-tagged onto
tree nodes in `atma/soul_tree/activity_catalog.yaml`, shipped with the Soul Tree (a Soul Tree Pack
can bring its own `catalog_file`). A title with no description matches an entry when it equals the
phrase or an alias, or has the same content words once filler and numbers are dropped ("run 10k"
matches "run 5k"). A match is tagged with confidence 1.0 and `source: catalog`, with no model; a
catalog errand ("do the dishes") is filed as an errand. Questions and negations ("no run today")
never match. `ATMA_ACTIVITY_CATALOG` picks another file (`""` turns the catalog off), and
`atma soul-tree validate` fails when an entry points at a node the tree doesn't have. Adding
entries is the cheapest way to tag more tasks with no model.

### 4. Flat fusion (the default)

The `flat_fusion` backend scores every node of the tree at once and never walks it root by root, so
one wrong turn near the top can't lose the task. A node's score adds up how close the task is in
meaning to the node's description, how close it is to its nearest examples, and the keywords they
share. How far the first node leads the next unrelated one sets the confidence. It runs on any OS,
takes a few milliseconds per task, and never sends task text anywhere.

It works with no downloads. With the optional ONNX assets (`scripts/nlp_assets.py`: MiniLM encoder
and a DeBERTa-v3 verifier, ~110 MB, checksum-pinned) it understands meaning and not only words. The
pinned ONNX files are the arm64 int8 builds; other architectures need their own pinned files.
`ATMA_CLASSIFIER_BACKEND` picks another backend (`local`, `decision`, ...). The staged
`coarse_to_fine` and `dual-system` backends were removed in OMNI-313; an install still set to one of
them uses `flat_fusion`.

Measured 2026-12-22 on the holdout cases, which were never used for tuning. "Linked" tasks clear the
auto-tag gate; "right" means the expected node or a more specific one under it.

| Nodes | Mode | Linked | Right | Wrong | Right node in top 3 |
|---|---|---|---|---|---|
| 242 long-standing | words only | 85% | 82% | 3% | 98% |
| | with the ONNX encoder | 93% | 88% | 4% | 99% |
| | and `gemma4:e4b` for close calls | 93% | 90% | 4% | 99% |
| 752 added in OMNI-308 | words only | 41% | 34% | 8% | 72% |
| | with the ONNX encoder | 67% | 57% | 10% | 86% |
| | and `gemma4:e4b` for close calls | 71% | 61% | 10% | 86% |

The new nodes are harder on purpose: they are narrow, and many have close neighbours. On them the
backend does not yet meet the release gate of 90% linked and 7% wrong. The earlier default,
`dual-system`, linked 88% of those tasks and got 21% of them wrong.

An unsure route offers up to three nodes to pick from. `scripts/fit_flat_fusion.py --report` prints
these figures, and with no option refits the confidence on the `dev_cal` cases; run it after a
large batch of new nodes (`--no-model` for the word-only mode).

**An optional local model for close calls.** Set `ATMA_DECIDER_URL` (an OpenAI-compatible server on
this machine, such as `http://127.0.0.1:11434/v1` for Ollama; other addresses are refused) and
`ATMA_DECIDER_MODEL` (tested with `gemma4:e4b`). It is asked only when the two best nodes are nearly
tied, about one task in five, and picks from the best eight. If it agrees with the scores the task
is linked. If it overrules them its pick is right only about half the time, so it is a suggestion.
If it is slow or down, the scores decide alone.

**Two homes.** Some activities belong to two roots: yoga is physical and mental. Such a node names
the other one in the tree (`also_in`), and a task on it, or on a node under it, is linked to both.
`ATMA_CLASSIFIER_MULTI_ROOT=0` links one root only.

The older `local` backend scores each tree level with lexical, stem and n-gram overlap.

### 5. Your own model

The `llm` backend asks one bounded question per tree level, showing only that level's siblings,
through `omnikit.providers`:

| `OMNI_AI_PROVIDER` | Endpoint | Also set |
|---|---|---|
| `local` | an OpenAI-compatible server on this machine (Ollama, LM Studio, llama.cpp), loopback only | `OMNI_LOCAL_BASE_URL` (default `http://127.0.0.1:8080/v1`), `OMNI_AI_MODEL` |
| `compatible` | any OpenAI-compatible HTTPS API | `OMNI_AI_BASE_URL`, `OMNI_AI_KEY`, `OMNI_AI_MODEL` |
| `openrouter` | OpenRouter | `OPENROUTER_API_KEY`, `OMNI_AI_MODEL` |

```sh
# A local Ollama model: task text stays on this machine.
ATMA_CLASSIFIER_BACKEND=llm OMNI_AI_PROVIDER=local OMNI_LOCAL_BASE_URL=http://127.0.0.1:11434/v1 OMNI_AI_MODEL=qwen2.5:7b
```

With `compatible` or `openrouter`, task titles leave the machine. If the endpoint fails, the
backend falls back to `local`. Measure before trusting it (see below).

### 6. The connected agent

An agent connected over MCP or REST can do the classifying itself. It reads the tree
(`atma_list_tags`), asks what Atma would do (`atma_preview_task`, which returns the backend's
suggestions), and passes `tag_id` to `atma_create_task`. The agent's model does the thinking, and
nothing needs installing on the Atma machine. The choice is recorded as feedback like any manual
tag. This is the natural path for someone who already runs an agent: see
[connecting an agent](../atma/mcp/README.md).

### 7. A distilled decision model (Odin)

A small model trained on your corrections and on teacher-written cases, served on this machine and
asked one bounded choice per tree level. `ATMA_JEV_LOCAL_URL` (loopback only) makes it the only
provider, so task text never leaves the machine. Training, calibration and the promotion rule are
in [Atma's README](../atma/README.md#distilling-a-local-decision-model).

## Choosing

Start with the default (4) and the catalog (3), and tag by hand (2) whatever they miss. Every
manual tag is a labelled example. Add a model (5, 6 or 7) when you want fewer suggestions to
confirm. Promote any backend only when it beats `flat_fusion` on the same benchmark:

```sh
scripts/atma-classify eval --benchmark real --backend flat_fusion
scripts/atma-classify eval --benchmark real --backend llm
```

Compare exact-path rate and wrong-answer rate, and calibrate (`atma-classify calibrate`) before
lowering the auto-tag gate. A wrong tag costs more than a suggestion.

## Apps without a model

A client app (web, desktop or phone) is a Dharma task manager over the bridge's REST API with a
paired connection ([pairing](../atma/mcp/README.md#pair-a-client-with-a-one-time-code)). It never
runs a classifier itself. Tags come from whichever option the Atma installation is configured for,
or from the person choosing a path in the app. An installation with no model at all still gives
the app everything Dharma does.

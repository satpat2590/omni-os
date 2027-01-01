# Odin maps Dharma onto the Soul Tree

[Odin](ATMA-ARCHITECTURE.md) is Atma's task classifier. It chooses among existing
Soul Tree nodes or abstains. Gardener handles gaps in the vocabulary. Dokim
assesses completion evidence. Neither relies on a confident Odin prediction.

Capture honors an owner's choice, checks the activity catalog and then asks Odin
about free text. Matches above the confidence gate can link immediately. Weaker
ones can remain suggestions for review. The daily pass can revisit a pending entry.
You can track and complete tasks without Odin and file them manually later.

A fresh install uses an offline scorer that downloads nothing. Open **Omni Host → Odin**
to configure the daily pass. See [Gardener](GARDENER.md) for drift checks, candidate
training, independent review and promotion thresholds.

## Which Atma components use a model?

| Component | What runs | Where to check |
|---|---|---|
| Dharma capture, edits and check-ins | Task state and routine dates use deterministic rules. A manual tag or an activity catalog hit needs no inference. | [Dharma](../atma/api/utils/dharma.py), [governance](../atma/api/utils/governance.py), [catalog](../atma/api/utils/taxonomy.py) |
| Soul Tree | The selected pack supplies nodes, examples and relationships. The tree itself has no model. | [Pack format](../atma/soul_tree/PACKAGES.md) |
| Odin at capture | The default `flat_fusion` ranks the nodes with keyword scores plus local vectors. The standard encoder is `sentence-transformers/all-MiniLM-L6-v2` via ONNX. Without the files it uses `HashingTextEncoder` on text features. Neither path uses a paid API. | [Router](../atma/api/utils/router.py), [flat fusion](../atma/api/utils/classifiers/flat_fusion.py), [model pins](../scripts/nlp_assets.py) |
| Errand detection and owner corrections | Local similarity compares errands with growth examples. Feedback memory can reuse a correction. Both can share the router's encoder. | [Errands](../atma/api/utils/classifiers/errand.py), [memory](../atma/api/utils/classifiers/memory.py) |
| Odin daily pass | The desktop pass defaults to `local`. `static` disables ONNX for that pass. `hybrid` and `api` can send task text to the model and endpoint chosen in settings. Check the capture backend independently. | [Daily job](../scripts/classifier.py), [settings](../lib/src/omnikit/classifier_settings.py) |
| Dokim, exams, points and tree totals | Rules evaluate evidence and quizzes. Stored awards and credit states determine totals. Classifier confidence is never proof of completion. | [Dokim](DOKIM-ARCHITECTURE.md), [points](../atma/api/utils/points.py), [tree totals](../atma/api/utils/skill_tree.py) |
| Web, desktop (macOS, Windows, Linux) and native Mac clients | Paired clients display the host's tags, suggestions and credit without installing models on the client device. | [Bridge](../atma/mcp/README.md), [native RPC](../scripts/desktop.py) |

**System One is optional.** Selecting `ATMA_CLASSIFIER_BACKEND=decision` asks a bounded
question at each level. With `ATMA_JEV_LOCAL_URL` it uses only the local Jev-compatible server
(model name `ATMA_JEV_LOCAL_MODEL`, default `laya-atma`). Without that URL, a configured
[provider](../lib/src/omnikit/jev.py) can send task text to TypeSafe (`jev-latest`) or
OpenRouter (`~typesafe/jev-latest`). `ATMA_JEV_MODEL` overrides the remote model name.
The router falls back to the offline scorer if the provider cannot answer.

**Other optional paths.** Flat fusion's [tie-breaker](../atma/api/utils/classifiers/decider.py)
uses the explicitly configured loopback chat model. It can decline all choices. The standard
asset bundle also includes `cross-encoder/nli-deberta-v3-xsmall` for the
[`onnx_flat` verifier](../atma/api/utils/classifiers/flat_discriminative.py).
Flat fusion uses only the encoder from that bundle. All HTTP captures use governed tagging.
The former `ATMA_LEGACY_AUTOTAG` switch has no effect. An unknown Odin path is never
a new node. A missing primary leaves the entry pending and a missing secondary is discarded.

For a static setup, use the catalog alone or leave the backend on `flat_fusion` with
`ATMA_CLASSIFIER_NLP_DIR=""` and no decider. Use `static` for the daily pass too.
To add local semantic matching, install the standard assets and point the router at their
directory. If a title has no clear match, leave it pending or choose a tag manually.
A connected agent can suggest a tag using its own model and budget.

## The options

| # | Option | Needs | Set |
|---|---|---|---|
| 1 | Dharma only | nothing | `ATMA_CLASSIFIER=catalog` |
| 2 | You pick the tag | nothing | the app's tree picker, or `tag_id` over MCP/REST |
| 3 | Activity catalog | nothing | always on |
| 4 | Flat fusion | nothing (better with the optional local ONNX encoder) | default `ATMA_CLASSIFIER_BACKEND=flat_fusion` |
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
and a DeBERTa-v3 verifier, ~110 MB, checksum-pinned) it understands meaning and not only words.
`scripts/nlp_assets.py` pins int8 ONNX builds for both `arm64`/`aarch64` (`qint8`) and AVX2
`x86_64`/`amd64` (`quint8`); other architectures use `--static-only` or need their own pinned files.
`ATMA_CLASSIFIER_BACKEND` picks another backend (`local`, `decision`, `modern_discriminative`, `hosted`, ...). The staged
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
That holds whoever chose the node: the activity catalog, the classifier, or you by hand. One task can
leave its second home out (`second_home: false` when setting its node, `--one-home` in the CLI).
`ATMA_CLASSIFIER_MULTI_ROOT=0` links one root only.

The app shows such a node in both places. Under its second home it is a *linked* entry: the same node,
with only the points it gave there, which that place's totals already include. In the skill-tree payload the
node carries `second_home` and its second home carries `linked`; neither is ever added to a total. A task's
`soul_tree_paths` starts with its chosen node, whose `second_home.linked` says whether the task counts there too.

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

## Measuring accuracy as the tree grows

The expansion test asks whether Odin still finds the branch the previous trained tree could
express. It also reports exact matches at the current granularity. For example, if a new
trail-walking node sits under a previously trained walking node, predicting trail walking
for a walking case preserves that branch. If walking and hiking were both trained, a hiking
prediction still fails the walking case. The evaluator follows real parent links and stops
at the first trained node. An answer on a case that requires abstention still counts as wrong.

The following development run used the tree at `83ab3ef` with 1,059 nodes. All 247 IDs from
the marked `pack-1.1.0` snapshot were present, with 812 additional IDs. The real benchmark
had 2,142 cases across development and holdout. The 510 regression cases included 494
taggable tasks and 16 expected abstentions. The other 1,632 targeted newer nodes.

| Flat fusion on the 510 regression cases | Answered | Exact primary matches | New descendants accepted for regression only | Wrong at trained granularity |
|---|---:|---:|---:|---:|
| Hashed text | 461/510 | 348/494 | 87 | 26/510 (5.10%) |
| Standard MiniLM | 480/510 | 333/494 | 113 | 34/510 (6.67%) |

Both modes correctly abstained on 13 of 16 cases. MiniLM's 147 non-exact answers include
113 new descendants and 34 errors at the trained granularity. Scoring them separately does
not change a single prediction. On the newer cases MiniLM answered 1,390/1,632, with
1,152 exact primary matches and 238 wrong answers (14.58%). These cases remain visible
even while the expansion check gates only the earlier branches.

An answer here means the classifier returned a path, including suggestions below the default
0.65 auto-link threshold. The test runs the backend directly without a catalog, owner feedback,
local tie-breaker or external provider. It measures neither end-to-end capture nor a fresh
holdout. The [full holdout gate](../scripts/gardener_sync.py) still uses the original exact
error rate. The historical auto-link figures above use a different split and denominator.

To reproduce the regression check from the repository root with the standard assets installed,
use the API environment and set the test directory explicitly. Without the encoder this test skips.

```sh
ATMA_TEST_NLP_DIR="$PWD/.omni-local/nlp" atma/api/.venv/bin/python -m pytest -qs \
  atma/api/tests/test_classifier_gates.py::test_live_backend_real_benchmark_coverage
```

### When expansion mode ends (`OMNI-226`)

`evaluate_trained_split()` reports `untrained_node_count` and `untrained_node_ratio` alongside
the untrained-slice wrong-answer rate so staleness is always visible. `check_expansion_regression_gate()`
keeps untrained nodes report-only by default during active taxonomy waves, and accepts optional
`max_untrained_node_ratio` and `max_untrained_wrong_answer_rate` guardrails to flag when a wave
has outgrown expansion-only gating. Before closing an expansion wave or promoting a release to
UAT, run a Tier 2 retrain and pass the absolute full-benchmark holdout gate; that gate is never
relaxed.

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

# Atma architecture

**One Soul Tree, four keepers, one optional Guiding Agent.** Dharma records what you
do. Odin maps it to the tree. Gardener grows the tree. Dokim checks the evidence
behind your progress.

For example, enter “Practice hiragana every morning.” Dharma keeps the routine and
its check-ins. A catalog match or Odin can place the practice under Mental → Languages
→ Japanese → Hiragana. If a lesson has evidence, Dokim can assess it. If the tree
lacks a skill you need, Gardener can propose it for review. You can keep practicing
while that review is open.

## The map

Solid arrows end where a write lands. Dashed arrows supply inputs. Edge 7 describes
how a curator can use a signal today. There is no automatic handoff.

```mermaid
flowchart TB
    U([Owner]) -->|1. Entries and check-ins| D[Dharma]
    A([Guiding Agent · optional]) -->|2. Scoped actions| D
    D -.->|3. Read-only gaps| G[Gardener]
    G -->|4. Curated data| T[(Soul Tree)]
    G -->|5. Reviewed batch| R{Release gate}
    R -->|6. Approved candidate| O[Odin]
    O -.->|7. Abstentions · manual review| G
    T -.->|8. Vocabulary| O
    O -->|9. Classification| D
    D -->|10. Completion and evidence| K[Dokim]
    T -.->|11. Proof requirements| K
    K -->|12. Credit state| T
    U -->|13. Owner confirmation| K
```

## Who owns what

| Component | Responsibility and boundary | Start in the code |
|---|---|---|
| **Dharma** | Keeps tasks, routines, errands, schedules, check-ins and completion history. It can record work with no tag. Changing trees preserves that history. | [Dharma](../atma/api/utils/dharma.py), [governed writes](../atma/api/utils/governance.py) |
| **Odin** | Classifies a Dharma entry against the active vocabulary. Returns paths, confidence and kind, or abstains. It never invents a tag, edits the tree or decides credit. | [Router](../atma/api/utils/router.py), [backends](../atma/api/utils/classifiers/), [daily pass](../atma/api/utils/daily.py) |
| **Gardener** | Reads Dharma for gaps. Proposes changes to Soul Tree data, examples, facets and proof groups. It cannot rewrite tasks, implement Odin, change exams or approve its own release. | [Manifest](../.agents/agents/gardener/manifest.yaml), [Pi tools](../.pi/extensions/gardener.ts), [release lane](../scripts/gardener_sync.py) |
| **Dokim** | Evaluates evidence and exams, records verdicts and governs trust in credit. It does not classify tasks or curate nodes. | [Assessments](../atma/api/utils/dokim.py), [rules](../atma/api/utils/dokim_rules.py), [exams](../atma/api/utils/exams.py) |
| **Guiding Agent** | Optional teacher on the owner's chosen harness. Can plan practice and offer exams within its connection scopes. Cannot confirm on the owner's behalf or award itself credit. | [Portable package](../atma/guides/README.md), [connections](../atma/api/utils/connections.py) |

The [Soul Tree](../atma/soul_tree/omni_soul_tree.yaml) is the common vocabulary.
Its index points to [branch files](../atma/soul_tree/tree/). Each node has a place
in the hierarchy, and facets can describe further dimensions. The [activity catalog](../atma/soul_tree/activity_catalog.yaml)
maps familiar activities to known targets. [Proof groups](../atma/soul_tree/dokim_groups.yaml)
link nodes to shared requirements. Branches and rules can change independently of a person's history.

## Follow the numbers

### Capture and curation

1. The owner writes a task, routine or errand in Dharma and records check-ins. Errands carry no growth points.
2. A Guiding Agent can read allowed context, plan lessons, offer an exam or submit a permitted check-in. The owner grants each connection its scopes. The harness keeps the private profile.
3. Gardener uses `dharma_tasks` and `dharma_audit` to inspect untagged, stale or unresolved tasks and conflicts with manual choices. These reads leave the owner's words and tags intact.
4. Gardener generalizes gaps into reusable nodes and examples, describes how to prove them and links existing proof groups. Missing exam packs and benchmark changes go to separate contributors.

### Release and classification

5. A curator proposes a batch. Any author can run `atma/bin/atma soul-tree drift --against trained`. CI compares the tree to the last snapshot marked trained. A newer untrained snapshot cannot hide drift. This check says nothing about a host's active model.
6. An explicit **sync Odin** starts the [reviewed release lane](GARDENER.md). Independent review, validation, semantic audit and expansion checks precede the candidate build. Tier 0 re-embeds, Tier 1 refits and calibrates a prototype head, and Tier 2 retrains the encoder. The holdout and trained-node checks require at least 90% coverage and at most 7% wrong answers. Replay allows zero regressions on supplied owner-confirmed Dharma cases. Without `OMNI_DHARMA_COHORT` there are no such cases to check. Passing produces a reviewable candidate. Merge and host activation are separate decisions.
7. Repeated abstentions can point a curator toward a gap. A reviewer can inspect them or run the [Pi tester loop](GARDENER.md#pi-tester-loop). Odin never proposes a nonexistent leaf or automatically dispatches Gardener.
8. Odin reads node paths, examples and descriptions from the selected tree. A new node enters the vocabulary through tree curation.
9. Dharma honors manual choices and checks the activity catalog first. For free text, Odin returns existing paths or abstains. Dharma stores the decision in `tasks.classification` and links confident matches. A pending entry can show up to three existing suggestions. The owner can correct the choice, leave it pending or file it manually.

### Completion and trust

10. Dharma records the completion and its evidence. A growth completion can carry points before corroboration.
11. Dokim checks the applicable rules, proof groups and separately maintained [exam packs](../atma/exams/README.md).
12. Dokim appends a verdict. The [tree view](../atma/api/utils/skill_tree.py) rolls up the credited activity. A change of trust state never books the same points twice or edits the YAML.
13. The owner can confirm a `needs_owner` case as `self_verified`. Corroboration can yield `verified`. With no proof, credit stays `unverified`. Confirming a completion is separate from correcting an Odin classification.

## Atma Compass and Dharma Goals

**Atma Compass** is a read-only orientation and discovery capability over the Soul Tree, Dharma history, and optional Dharma Goals. It is **not** Odin and **not** a fifth keeper: it never classifies tasks, never edits the Soul Tree, and never writes to Dharma or auto-creates tasks.

- **Three open-ended discovery lenses:**
  1. **Progression ("What unlocks next"):** directed `tag_dependencies` unlocks and unexplored child branches from skills you have already practiced.
  2. **Subspace & Siblings ("Round out the topic"):** same-parent siblings, `also_in` bridges, and local semantic neighbors in the same area.
  3. **Cross-Domain Sparks ("Thirst for knowledge"):** semantic neighbors strictly outside your active L1 branches (plus cross-root `also_in` links) to surface unexpected connections across roots.
- **Zero-training Tier-0 + Graph geometry:** Compass pairs a cached `.npz` index of frozen local `all-MiniLM-L6-v2` embeddings (rebuilt per `content_hash` in a single forward pass per new node) with the Soul Tree's graph links (`parent`, siblings, `tag_dependencies`, `also_in`). Any custom Soul Tree YAML works out of the box with no training.
- **Dharma Goals ("compass, not a cage"):** Goals are optional and decoupled from any single Soul Tree. Zero-goal mode is first-class—you can always traverse the tree from your completed/point-bearing nodes or any node you inspect. When goals exist, they add a **Toward Your Goals** bridge lane and subtle focus indicators without hiding or scoping out the rest of the tree.
- **UI vs. Guiding Agent boundary:** The Atma UI uses strictly local MiniLM node-pickers and manual tree browsing (no embedded LLM or agent harness). External Guiding Agents run on the owner's chosen harness over MCP/REST, read Compass + Goals for orientation, and propose tasks for explicit owner confirmation before anything lands in Dharma.

## Three data pillars

The [data model](DATA-MODEL.md) separates **Dharma** history, **Soul Tree** vocabulary
and links, and **Dokim** evidence and verdicts. This separation lets a tree be
reorganized or replaced without losing task history or proof. The four keepers
describe who acts on those records.

## The single-door test

Could a keeper move behind a separate process without changing what its callers
request or receive? Follow one interface per responsibility. Dharma accepts an
entry or check-in, Odin returns a classification, Dokim returns a verdict, Gardener
submits a bounded change for review, and a Guiding Agent uses a scoped connection.
These are boundaries within today's code. They do not require five running services.

You can enter tasks without a guide, file them by hand without Odin, use a stable
tree without Gardener and keep unverified progress without automated Dokim checks.

## Vocabulary

| Existing wording | Architecture name |
|---|---|
| Task classifier, classifier for Dharma | [Odin](ATMA-CLASSIFIERS.md) |
| Verification of a completion | [Dokim](DOKIM-ARCHITECTURE.md) |
| Soul Tree curation | [Gardener](GARDENER.md) |
| Atma guide | [Guiding Agent](../atma/guides/README.md) |

Use these names in architecture, help and settings. Keep implementation names
such as `classifier.json`, `scripts/classifier.py`, `/api/host/classifier` and
the `atma-classifier` job stable so existing installations continue to work.

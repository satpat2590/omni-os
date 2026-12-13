# Soul Tree packages

A Soul Tree package is a tree with an identity. omni-os ships one, the **reference tree** in this
folder. Community members fork it or start fresh, publish their own packages, and an instance
installs the ones it wants. This file defines the package format, the instance's registry, and what
switching trees does to tasks and their history.

## Package format (pack format 2)

A package is a folder with `soul-tree-pack.json` beside the files it names:

```json
{
  "pack_version": 2,
  "tree_id": "language-learning",
  "version": "1.2.0",
  "name": "Language learning",
  "owner": "polyglot-guild",
  "schema_version": 2,
  "license": "CC-BY-4.0",
  "description": "Deeper language nodes for people learning several languages.",
  "tree_file": "tree.yaml",
  "catalog_file": "activity_catalog.yaml",
  "drift_policy": "drift_policy.yaml",
  "snapshots_dir": "snapshots",
  "governance": {
    "forked_from": {"tree_id": "omni-soul-tree", "version": "1.0.0"},
    "review": "Two maintainers approve each node change.",
    "contact": "https://example.org/language-learning/issues"
  }
}
```

| Field | Required | Meaning |
|---|---|---|
| `pack_version` | yes | `2`. Format 1 packs (no identity) still load with `--file` and `ATMA_SOUL_TREE_PACK`, but can't be installed. |
| `tree_id` | yes | The tree across all its versions: a lowercase slug, at most 64 characters. Its node ids are stable across versions (a rename keeps the id). |
| `version` | yes | Semantic version of this release. `tree_id@version` names one immutable release. |
| `owner` | yes | Who publishes the tree: a project or group name. |
| `schema_version` | yes | The tree YAML's schema (`version:` in the tree file); they must agree. |
| `license` | no | The license of the tree's content. |
| `tree_file`, `catalog_file`, `drift_policy`, `snapshots_dir` | no | Relative paths inside the folder; the defaults are `tree.yaml`, `activity_catalog.yaml`, `drift_policy.yaml` and `snapshots/`. |
| `governance` | no | `forked_from` (`{tree_id, version}`), `review` (how changes are approved), `contact`. |

Roots are fixed in base: a package uses `physical`, `mental`, `financial` and `social`, as the
database constrains `tasks.category` to them.

The reference package is `omni-soul-tree` (`soul-tree-pack.json` in this folder). Its version is
bumped by the curator who changes the tree for a release. Between releases the registry tells its
revisions apart by `content_hash`.

## The registry

Each instance keeps its installed packages in `ATMA_SOUL_TREE_REGISTRY` (default:
`<checkout>/.omni-local/soul-trees`, outside git):

```
soul-trees/
  registry.json                       # installed releases and the active tree
  packages/<tree_id>/<version>/       # exactly the files the manifest names
```

```bash
atma/bin/atma soul-tree package check path/to/pack     # the install gates, nothing written
atma/bin/atma soul-tree package install path/to/pack
atma/bin/atma soul-tree package list
atma/bin/atma soul-tree package show language-learning [1.2.0]
atma/bin/atma soul-tree package use omni-soul-tree
atma/bin/atma soul-tree package remove language-learning 1.1.0
```

**Install gates** are the bar CI holds the reference tree to:

1. The manifest has a format 2 identity, and the tree file's schema matches `schema_version`.
2. `validate`: the tree's structure.
3. The activity catalog: every entry points at a node the tree has.
4. `audit --strict`: errors and warnings both fail (`--lenient` lets warnings through).
5. The drift policy loads.

Installing a newer version of an installed tree records its drift tier from the previous one
(0 re-embed, 1 prototype refresh, 2 full retrain), which tells the classifier owner what a
switch would cost.

**Releases are immutable.** The same `tree_id@version` with different content is refused: bump the
version. Installing the same release again changes nothing. A package can't claim the reference
tree's `tree_id`; a fork names its origin in `governance.forked_from`.

**The reference tree is built in.** It is always listed and always installed. It is the active
tree unless `use` records another, and it can't be removed. The active tree can't be removed
either.

## Switching trees

`use` records which tree the instance runs. **Today it accepts only the reference tree**
(`runtime_accepts` in `registry.py`). Until OMNI-214 and OMNI-216 land, a switch would mis-tag new
tasks and strand the points of old ones:

- **OMNI-214:** Dharma's task links are keyed to the database tags synced from the reference tree.
- **OMNI-216:** Odin is trained on the reference tree.

Nothing in Atma's runtime reads the registry yet. `ATMA_SOUL_TREE_PACK` and `ATMA_SOUL_TREE_PATH`
keep working as before, for testing a tree locally.

When the gate opens, a switch follows these rules. OMNI-214 implements them and OMNI-167 holds
node identity steady.

1. **A task link is `(tree_id, version, node_id)`.** It is the key at the time the link was made.
   Database tags become a projection of the active tree, not the identity of a link.
2. **History is never rewritten.** Completions keep the snapshot they were booked with. The
   classification history (`classification_feedback`, OMNI-213) keeps every node a task was on.
   Points stay attributed to the tree and node they were earned on.
3. **Upgrading within a tree** (same `tree_id`, newer `version`) carries links by node id. A
   renamed or moved node keeps its links. A removed node's links stay in history, shown as
   retired, and the task waits to be reclassified.
4. **Switching to another tree** (different `tree_id`) leaves existing links untouched. Tasks are
   placed in the new tree only by the owner: one at a time (reclassify) or with an explicit
   old-node to new-node mapping file. Atma never guesses a mapping silently. Switching back shows
   the old links again.
5. **Classifiers and rules follow the tree.** An Odin artifact is bound to `tree_id` and the tree's
   `content_hash`, and a mismatched pair is refused (OMNI-216). Dokim subtree rules name
   `tree_id` and node ids (OMNI-217).

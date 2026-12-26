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
  "dokim_file": "dokim_groups.yaml",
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
| `tree_id` | yes | The tree across all its versions: a lowercase slug, at most 64 characters. |
| `version` | yes | Semantic version of this release. `tree_id@version` names one immutable release. |
| `owner` | yes | Who publishes the tree: a project or group name. |
| `schema_version` | yes | The tree YAML's schema (`version:` in `1`, `2`, or `3` in the tree file); they must agree. |
| `license` | no | The license of the tree's content. |
| `tree_file`, `tree_files`, `catalog_file`, `dokim_file`, `drift_policy`, `snapshots_dir` | no | Relative paths inside the folder; the defaults are `tree.yaml`, `activity_catalog.yaml`, `dokim_groups.yaml`, `drift_policy.yaml` and `snapshots/`. Sharded trees declare `shards:` in `tree_file` (and optionally `tree_files` in `soul-tree-pack.json`), and `package check` / `package install` copy and verify every shard automatically. |
| `governance` | no | `forked_from` (`{tree_id, version}`), `review` (how changes are approved), `contact`. |

Roots are fixed in base: a package uses `physical`, `mental`, `financial` and `social`, as the
database constrains `tasks.category` to them.

The reference package is `omni-soul-tree` (`soul-tree-pack.json` in this folder). Curators bump its
version for a release. Between releases its content changes while its version stays the same, so
anything that must name exact content also records the tree's `content_hash`.

**Node ids today follow the path.** `rename` and `move` change a node's id and the ids of
everything under it. OMNI-167 makes node identity stable across renames, moves and syncs. Until
then, a package's node ids name positions in its tree, not durable concepts.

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

**Install copies the package, then checks the copy**, so what is installed is exactly what passed:

1. The manifest has a format 2 identity, and the tree file's schema matches `schema_version`.
2. The package is plain files: a member that is a symlink or lies outside the folder is refused.
3. `validate`: the tree's structure.
4. The activity catalog and the Dokim groups: every entry points at a node the tree has.
5. `audit --strict`: errors and warnings both fail (`--lenient` lets warnings through).
6. The drift policy loads.

These are the structural checks CI runs on the reference tree. CI also runs `expand-check`, which
needs the reference tree's benchmark; packages don't ship one yet.

When the tree already has an installed version, install records the drift tier from the highest
version below the new one: 0 re-embed, 1 prototype refresh, 2 full retrain. That tells the
classifier owner what a switch would cost. The tier is graded with omni-os's own drift policy; a
package's `drift_policy.yaml` is its curators' advice. `show` and `use` without a version pick the
highest installed version.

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

When the gate opens, a switch follows these rules. OMNI-214 implements them, and depends on
OMNI-167 for stable node identity.

1. **A task link records `tree_id`, `version`, `content_hash` and `node_id`** as they were when the
   link was made. `content_hash` names the exact content: the reference tree changes between
   releases without a version bump. Database tags become a projection of the active tree, not the
   identity of a link.
2. **History is never rewritten.** Completions keep the snapshot they were booked with. Points stay
   attributed to the tree and node they were earned on. The classification history
   (`classification_feedback`, migration `024`) keeps every node a task was on.
3. **Upgrading within a tree** (same `tree_id`, newer `version`) carries links forward by node
   identity. Once OMNI-167 lands, that is the node id, and a renamed or moved node keeps its links.
   Until then, links follow the drift diff's moved-or-renamed map between the two versions, and a
   node it can't match counts as removed. A removed node's links stay in history, shown as
   retired, and the task waits to be reclassified.
4. **Switching to another tree** (different `tree_id`) leaves existing links untouched. Tasks are
   placed in the new tree only by the owner: one at a time (reclassify) or with an explicit
   old-node to new-node mapping file. Atma never guesses a mapping silently. Switching back shows
   the old links again.
5. **Classifiers and rules follow the tree.** An Odin artifact is bound to `tree_id`, `version` and
   `content_hash`, and a mismatched pair is refused (OMNI-216). An installed release has exactly one
   `content_hash`; the reference tree's changes between releases. Dokim subtree rules name
   `tree_id` and node ids (OMNI-217).

# Omni OS Extensibility Guide (`OMNI-218`)

Omni OS separates its **standardized platform core** from **swappable community packs** so
taxonomies, classifiers, and verification rules can evolve independently of user tasks and
completion history.

## What Is Standardized vs. Extensible

| Layer | Standardized Core | Extensible Pack / Plugin |
|---|---|---|
| **Dharma** (`tasks`, `task_completions`) | Task schema, immutable completion ledger ("book credit once"), feedback history | Multi-tree tag mappings keyed by `(tree_id, node_id)` and stamped onto `public.task_tags` (`tree_id`, `tree_version`, `tree_content_hash`, `node_id`) |
| **Soul Tree** (`atma/soul_tree/`) | Schema v1/v2/v3 invariants, validation, strict/ANN audit, drift policy, package format 2 (`soul-tree-pack.json`) | Community trees with their own `tree_id`, semver `version`, per-L1 shards (`tree/<root>/<l1>.yaml`), `activity_catalog.yaml`, and optional `facets` (`genre`, `subject`, `medium`, `value`, `relationship`) |
| **Odin Classifiers** (`atma/api/utils/classifiers/`) | `SoulTreeClassifier` protocol, `ModelArtifactManifest`, `Calibration`, hardware-agnostic runtime | Per-tree trained weights and Platt calibrations bound to `(tree_id, tree_version, tree_hash)`; mismatched artifacts are refused |
| **Dokim** (`dokim_rules.py`, `dokim_groups.py`) | Rule precedence (`task.verification` > owner `dokim_subtree_rules` > pack `dokim_groups.yaml` > builtin), `auto_complete: false` for packs, credit states | Community `dokim_groups.yaml` rule packs scoped to a tree's node IDs and owner-approved on install |
| **Domain Plugins** (`core/plugins/`, `lib/`) | Registry, runner, run ledger, secret loading via `omni-svc` | External telemetry providers and domain apps following `docs/DOMAIN-AGENT-TEMPLATE.md` |

## Active Tree Resolution Order (`OMNI-223`)

Every runtime reader (`atma soul-tree`, `SoulTreeView.load_default()`, `taxonomy`, `router`,
`dokim_groups`, and `skill_tree`) uses one canonical precedence order:

1. Explicit path passed by caller
2. `ATMA_SOUL_TREE_PACK` (pack directory)
3. `ATMA_SOUL_TREE_PATH` (YAML index or single-file tree)
4. Active installed package recorded in the registry (`ATMA_SOUL_TREE_REGISTRY`, default `.omni-local/soul-trees/registry.json`)
5. Bundled reference package (`atma/soul_tree/`)

## Developing, Installing, and Activating a Community Soul Tree

1. **Fork or start fresh:** Copy `atma/soul_tree/soul-tree-pack.json` and choose a unique lowercase
   slug `tree_id` (record provenance in `governance.forked_from` when forking `omni-soul-tree`).
   Never reuse `tree_id: omni-soul-tree` for a fork.
2. **Shard large trees:** Keep the index file thin with `shards:` pointing to per-L1 files under
   `tree/<root>/<l1-slug>.yaml` so parallel edits do not conflict.
3. **Include optional companion files:**
   - `activity_catalog.yaml`: deterministic everyday activity shortcuts
   - `dokim_groups.yaml`: node-scoped verification rules (`auto_complete` is disallowed in packs)
   - `drift_policy.yaml`: curator retraining thresholds (install/upgrade drift still uses base policy)
4. **Validate and audit before sharing:**
   ```bash
   atma/bin/atma soul-tree validate --file path/to/my-pack
   atma/bin/atma soul-tree audit --file path/to/my-pack --strict --semantic
   atma/bin/atma soul-tree package check path/to/my-pack
   ```
5. **Install and activate (owner-approved):**
   ```bash
   atma/bin/atma soul-tree package install path/to/my-pack
   atma/bin/atma soul-tree package use my-tree-id
   ```
   Installed releases are immutable (`tree_id@version` cannot change bytes once installed). Switching
   back with `atma/bin/atma soul-tree package use omni-soul-tree` leaves all historical links and
   completion points for the previous tree intact in Postgres.

## Node Identity Across Upgrades (`OMNI-167`)

When syncing a tree update into Postgres (`sync_to_db`), Atma matches existing tags by
`(tree_id, node_id)` first, then optional `rename_map` (`old_node_id -> new_node_id`), then legacy
`(tree_id, category, parent_tag_id, lower(name))`. Renames and reparents update the existing row in
place so `tags.id`, `task_tags`, and `task_completions` stay intact. Removed nodes can be marked
with `retired_at` (`retire_missing=True`) without deleting history.

## Domain Fences & Contributing

- Keep personal names, emails, paths, and secrets out of base and community packs (`scripts/hygiene.py`).
- Respect domain fences in `.agents/agents/*/manifest.yaml` (`soul-tree` vs `odin` vs `atma` vs `platform`).
- Open changes against a repository board card with `Card: OMNI-<id>` and `Agent: <you>` commit trailers.

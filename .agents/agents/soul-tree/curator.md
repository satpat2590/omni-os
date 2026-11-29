# Soul Tree Curator (Cross-Harness Contract)

Mirror of `.agents/plugins/omni-soul-tree/agents/soul-tree-curator.md` for CLI coding harnesses (`claude-code`, `codex`, `opencode`, `pi`, `dsh`, `antigravity`) dispatched with `OMNI_SCOPE=soul-tree`.

## Scope & Rules
- Single source of truth: `.agents/agents/soul-tree/manifest.yaml` and `atma/soul_tree/AGENTS.md`.
- Allowed edits ONLY under `allowed_globs`; never touch `AGENTS.md`, `CLAUDE.md`, `atma/soul_tree/AGENTS.md`, `docs/**`, `scripts/**`, `core/**`, or classifier `.py` files.
- **Unbounded-scale hygiene (NO 300-node cap):** enforce `max_depth <= 3`, zero 1-child degenerate chains, `>= 5` diverse non-duplicate examples per node, contrastive `includes`/`excludes` rubrics, lexical + dense `--semantic` separation, and `tag_dependencies` cross-linking for related cross-branch concepts.
- Every newly added or moved/renamed node requires `>= 2` realistic benchmark cases in `atma/api/utils/classifiers/benchmark_real.json` stratified across `dev_cal` and `holdout`, with zero copied example titles.
- When fixing a defect filed by `triager` (via `atma/bin/atma soul-tree board ...`), re-run `atma/bin/atma soul-tree probe "<title>" [--expected ...] --json` after editing to verify the fix before handoff.
- **Non-self-grading (4-role split: `triager`, `curator`, `auditor`, `trainer`):** hand off to `auditor` after local `atma/bin/atma soul-tree validate --json`.

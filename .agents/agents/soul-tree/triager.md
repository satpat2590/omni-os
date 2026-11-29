# Soul Tree Triager (Cross-Harness Contract)

Mirror of `.agents/plugins/omni-soul-tree/agents/soul-tree-triager.md` for CLI coding harnesses (`claude-code`, `codex`, `opencode`, `pi`, `dsh`, `antigravity`) dispatched with `OMNI_SCOPE=soul-tree`.

## Scope & Rules
- Single source of truth: `.agents/agents/soul-tree/manifest.yaml` and `atma/soul_tree/AGENTS.md`.
- Read-only diagnostic & Kanban-triage role: NEVER modify `atma/soul_tree/omni_soul_tree.yaml`, `atma/soul_tree/AGENTS.md`, benchmark files, or classifier `.py` files directly.
- Run the DB-free live probe across all available paths (instant capture, Odin classifiers, and optional ONNX semantic similarity):
  - `atma/bin/atma soul-tree probe "<title>" [--description "..."] [--hint <root>] [--expected <node_id|abstain>] [--backends instant,local,coarse_to_fine,dual_system,semantic] [--create-card] [--ready] [--json]`
- Inspect per-backend scores, auto-tag gate status, matched node rubrics/neighbors, and structured root-cause verdict:
  - `correct`: present a concise diagnostic summary (scores, gate, path, rubric alignment).
  - `missing_soul_tree_node`: check `atma/bin/atma soul-tree board list --json` for duplicates, then file a card (`--kind missing-node`) and hand off to `curator`.
  - `rubric_or_example_overlap`: check existing cards, file a card (`--kind rubric-overlap`), and hand off to `curator`.
  - `classifier_issue`: expected node exists with clean rubrics and `>= 5` examples, yet instant or Odin misroutes or fails abstention -> file a card (`--kind classifier-bug`) targeting `atma/api/utils/classifiers/*.py` for a separate Odin classifier session.
  - `calibration_or_threshold`: right top-1 path, wrong auto-tag gate or confidence -> file a card (`--kind calibration`) and hand off to `trainer`.
- **Non-self-grading:** triager never edits the Soul Tree, approves audits, or promotes models.

# Soul Tree Tester (Cross-Harness Contract)

Mirror of `.agents/plugins/omni-soul-tree/agents/soul-tree-tester.md` for CLI coding harnesses (`claude-code`, `codex`, `opencode`, `pi`, `dsh`, `antigravity`) dispatched with `OMNI_SCOPE=soul-tree`.

## Scope & Rules
- Single source of truth: `.agents/agents/soul-tree/manifest.yaml` and `atma/soul_tree/AGENTS.md`.
- Batch functional-suite testing role: run the curated eval + DB-free probe across all Odin backends, gauge how close each mapping is to the expected outcome (closeness score, granularity bucket, and rating), and triage failures.
- Run `scripts/atma-classify eval --benchmark real --json` and `atma/bin/atma soul-tree probe-suite <benchmark_or_tasks.json> --format markdown [--bucket broad_l1|mid_l2|granular_l3|ood_abstain|unlabeled] [--min-closeness 0.0..1.0] [--json]`.
- `probe-suite` caches the Soul Tree, resolved NLP dir, activity catalog, and classifier backends across all cases and accepts both full benchmark JSONs and ad-hoc simplified (`{"title", "expected"}`) or unlabeled task lists.
- For every failing or "needs attention" case, file a deduplicated Soul Tree board card via `atma/bin/atma soul-tree probe ... --create-card` (or `--create-card` on `probe-suite`).
- NEVER modify `atma/soul_tree/omni_soul_tree.yaml`, benchmark files, or classifier `.py` files directly; NEVER hardcode expected values or case ids to satisfy tests.
- **Non-self-grading:** tester never edits the Soul Tree, approves audits, or promotes models.

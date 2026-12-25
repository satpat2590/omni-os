---
name: soul-tree-audit
description: Run strict structural, lexical, dense semantic collision/cross-branch duplicate, drift tier, benchmark expand-check, and public hygiene audits on Atma's Soul Tree.
---

# Auditing Atma's Soul Tree

Run the full non-self-grading verification suite in order (see `atma/soul_tree/AGENTS.md` and `.agents/plugins/omni-soul-tree/agents/soul-tree-auditor.md`):

```bash
atma/bin/atma soul-tree validate --json
atma/bin/atma soul-tree audit --strict --semantic --json
atma/bin/atma soul-tree drift --against v2-baseline --json
atma/bin/atma soul-tree expand-check --against v2-baseline --json
python3 scripts/hygiene.py
python3 scripts/check_trailers.py origin/main..HEAD
```

## What to Check
- **Local neighborhood hygiene (NO global node cap):** zero schema errors, `max_depth <= 3`, zero 1-child chains, `>= 5` unique examples per node, 100% `root_descriptions`/`includes`/`excludes` coverage.
- **Dense semantic collisions (`--semantic`):** embeds positive node docs only (`excludes` omitted). Inspect any `sibling_semantic_collision` (`>= 0.78`) or `cross_branch_semantic_duplicate` (`>= 0.75`). Offline environments fall back cleanly to lexical checks while reporting `available: false`.
- **Benchmark anti-leakage (`expand-check`):** zero broken paths, zero copied example titles in non-`real-*` cases, and `>= 2` cases (`dev_cal` + `holdout`) for every new or moved/renamed node.
- **Drift tiering & board handoff (`drift`):** classify the change as `Tier 0`, `Tier 1`, or `Tier 2`, record exact audit output on the card (`atma/bin/atma soul-tree board comment <id> ...`), return defects to `soul-tree-curator`, and route Tier 1/Tier 2 updates to `soul-tree-trainer`.

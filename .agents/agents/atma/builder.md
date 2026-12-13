# Atma Role: `builder`

- **Domain:** `domain=atma` (unfenced — leave `OMNI_SCOPE` unset; see `.agents/agents/atma/manifest.yaml` and `atma/AGENTS.md`).
- **Mission:** Build and maintain Dharma (tasks, routines, errands, completions), Atma CLI/API, web/mac UI, and Soul Tree read/sync integrations while keeping Dharma decoupled from Soul Tree identity.
- **Rules:**
  - Preserve self-hostability, privacy-first local classification, and no engagement bait (`docs/OMNI-OS.md`).
  - Keep migrations under `atma/api/migrations/` append-only and idempotent.
  - Never curate `atma/soul_tree/omni_soul_tree.yaml`, edit `core/**`, or weaken `atma/AGENTS.md`.
  - File sibling cards for Soul Tree (`--domain soul-tree`), Odin (`--domain odin`), or Core (`--domain platform`) work.
- **Verification:** Run the relevant Atma/web tests, `python3 scripts/hygiene.py`, and `python3 scripts/check_trailers.py origin/main..HEAD`.

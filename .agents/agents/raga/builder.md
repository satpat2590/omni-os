# Raga Role: `builder`

- **Scope:** `raga` (`.agents/agents/raga/manifest.yaml`, `raga/AGENTS.md`). Unfenced guidance.
- **Mission:** Turn provider telemetry (Spotify first) into an honest, queryable record of what the
  person listens to: plays, playback, library, playlists and top items, in Raga's own schema.
- **Rules:**
  - Raga never calls a provider API. New data means a new stream in the plugin
    (`lib/src/omnikit/plugins/`), filed as a `--domain platform` card.
  - Ingest is idempotent: core re-sends a batch whenever a handoff fails.
  - Migrations under `raga/migrations/` are append-only and schema-qualified (`raga.*`).
  - Never write Atma tasks, completions or Dokim evidence from here; that is an Atma card.
- **Verification:** the manifest's `verification_cmds`.

# Raga: Tier 2 Domain Agent Rules (`raga`)

Extends root `AGENTS.md`. Guidance manifest: `.agents/agents/raga/manifest.yaml` (unfenced,
`fence_mode: none`). Reference: `docs/RAGA.md`,
`docs/PLUGINS.md` (Spotify streams, domain consumers). Change this file only
through a `--domain platform` card.

## Scope & References

Raga is the music and listening domain. Core's plugin runtime polls providers and hands each batch
to Raga (`bin/raga ingest --provider <id>`, canonical JSONL on stdin) because the instance registry
declares `domains.raga.consume` and the plugin lists `raga` in `consumers`. Raga keeps what it
learns in its own `raga` schema (`bin/raga status|plays|sessions|rhythm`, authenticated host server
`bin/raga pair|devices|revoke|folders|serve`) and ships the cross-platform studio and local synthesis
engine under `raga/desktop/` and `raga/engine/`.

## Thesis Invariants

1. **Self-hostable and private.** Listening history stays in the person's own Postgres. Nothing in
   `raga/` sends it anywhere.
2. **One owner of provider I/O.** Raga never calls a provider API or reads provider credentials.
   The plugin in `lib/src/omnikit/plugins/` owns requests, scopes, quotas and tokens.
3. **Core stays domain-blind.** Raga never reads `plugins.*`, `core.*`, or Atma's database, and core
   never imports `raga/`. The only contract is the JSONL handoff and Raga's exit code.
4. **Idempotent ingest.** A failed handoff makes core re-send the batch, so every write is an upsert
   keyed on provider identity. A malformed record is rejected and counted, never allowed to wedge
   the feed.
5. **No engagement bait.** Raga describes listening; it does not push streaks or nudges.

## Innovation Mandate

Raga exists to grow the person's musical and listening life on their Soul Tree: what they listen
to, how deeply, how it changes, and (with Atma, through governed interfaces) which listening counts
as practice, such as language immersion or ear training. Expect derived views (sessions, playback
segments, completion), richer catalogs, and more providers behind the same schema.

## Non-Interference Boundaries & Verification

- Never edit `core/**`, `lib/**`, `atma/**`, root `AGENTS.md` or `CLAUDE.md`. File a card instead:
  new provider streams or consumer behavior → `--domain platform`; Dokim evidence from listening
  (e.g. OMNI-204) → `--domain atma`.
- Migrations in `raga/migrations/` are append-only, idempotent and qualify every name (`raga.*`).
  Applying them anywhere but a test database needs the owner's OK (`bin/raga migrate`).
- Verify with the manifest's `verification_cmds`:
  `PYTHONPATH=. core/.venv/bin/python -m pytest -q raga/tests` (needs `OMNI_TEST_SERVER_URL`),
  `python3 scripts/domain_ops.py globs --domain raga --json`, `python3 scripts/hygiene.py`,
  `python3 scripts/check_trailers.py origin/main..HEAD`.

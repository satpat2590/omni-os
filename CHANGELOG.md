# Changelog

Omni OS releases. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

**Rule:** every Atma UAT rebuild ships a release: bump `VERSION`, add a section here, tag the deployed commit `vX.Y.Z`. See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#releases).

## v0.0.10 — 2026-12-15

Covers everything merged since v0.0.9 (`48a9916`).

### Agents and board tooling
- `omni-board`, `omni-job` and `omni-dispatch` run on a plain checkout again: launchers add this checkout's `lib/src`, and board, dispatch, ledger and readiness fall back to it when `omnikit` is not installed; CI checks the board CLI in a venv without `omnikit` (#138, fixes #125)

### Plugins and Spotify
- Plugin sync skips plugins with no credentials as `not_configured` instead of `failed`, and exits 0 when every configured plugin succeeded; a pull that errors with credentials present still fails (#140, fixes #135)

## v0.0.9 — 2026-12-14

Covers everything merged since v0.0.8 (`a5d5418`).

### Atma tasks and classification
- Manual accepts and tag choices store the tree path and Soul Tree node id; migration 025 backfills empty paths (#118)
- Daily re-linking is recorded in classification history (#117)

### Soul Tree
- CFA and institutional finance expansion: accounting and corporate finance subtree, investment ethics, derivatives, portfolio management, study craft and exam prep; `tag_dependencies` schema field (#121)
- Review gate counts Soul Tree package releases as expansion diffs (#116)

### Gardener (Pi)
- Standalone Gardener launcher and Pi extension for Soul Tree curation (#122)
- Gardener scope may edit related Odin code; gated "sync Odin" release PRs with independent read-only review (#123)
- Pi 1.10.0 harness, OpenRouter provider config, Soul Tree/Odin fence (#120)

### Plugins and Spotify
- Plugins honor a provider cooldown and flag stale syncs; core migration 005 (#114)

### Platform and security
- Database connect errors redacted in board, dispatch, readiness and Atma migrate (#119)

### Agents and board tooling
- Board tools for remote agents over the Atma bridge: list, show, add, comment (#115)

## v0.0.8 — 2026-12-13

First versioned UAT build. Covers everything merged since `36492517`.

### Atma tasks and reclassification
- Reclassify completed (archived) tasks: endpoint, CLI and History panel; points follow the node, every change logged (#106)

### Soul Tree
- Typed SoulNode governance contract, Japanese Dokim/Dharma metadata (#104)
- Pluggable community Soul Trees: package format and registry (#107)
- Soul Tree v3 coverage blueprint, 996 nodes (#112)
- Probe suite: caching and granularity ratings (#98)

### Odin classifier
- Real-benchmark gate scores trained nodes only during expansion (#111)

### Dokim and language learning
- Japanese practice and Dokim mastery progression spec (#99)

### Raga and Spotify
- Raga: music and listening domain on Spotify telemetry (#102)
- Spotify plugin: saved shows, audiobooks, playlist items, queue, devices (#101)
- Core hands plugin records to registry domain consumers (#100)

### Platform and security
- Ledger and plugins never echo a malformed `OMNI_DATABASE_URL` (#109)
- Release number: `VERSION` file; `/.well-known/atma` reports `release`, MCP `serverInfo.version` and `web/dist/build.json` carry it (#113)

### Agents and board tooling
- omni-board: multi-tier coordination status, blocker-owner visibility (#96)
- Three-tier agentic configs, manifests, dispatch profiles (#97)
- Unfenced domains discover `folder_rules` from the manifest (#110)
- Docs: unfenced domains never set `OMNI_SCOPE` (#105); `domain=atma` role scope (#108)

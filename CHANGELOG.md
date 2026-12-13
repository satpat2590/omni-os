# Changelog

Omni OS releases. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

**Rule:** every Atma UAT rebuild ships a release: bump `VERSION`, add a section here, tag the deployed commit `vX.Y.Z`. See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#releases).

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

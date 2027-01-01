# Bhasa: the language and linguistics learning domain

Bhasa is the language and linguistics learning domain on Omni OS. It is a deterministic,
self-hostable, zero-AI learning studio where a person practices scripts, morphology, vocabulary,
graded reading, and shadowing—while **Atma Dokim Exams** remain the sole stage gate and
verified-credit authority for Soul Tree language progression. Agent rules: `bhasa/AGENTS.md`.
Mastery and exam rules: [Dokim mastery](DOKIM-MASTERY.md) and
[Level exams](../atma/exams/README.md).

## Thesis invariants

1. **Self-hostable and private.** Practice history, FSRS scheduling state, mined sentences, and
   error diagnostics live in the person's own Postgres (`bhasa` schema). Nothing in `bhasa/` sends
   learner data to an external service.
2. **Zero runtime AI.** All interactive drills (stroke evaluation, morphology generation, FSRS
   scheduling, graded reading lookup, and local pitch-contour comparison) are deterministic and
   run offline with sub-50ms feedback and zero token cost.
3. **No engagement bait.** No streak loss penalties, hearts/lives, leaderboards, or guilt loops.
   Sessions have clear stopping points and learners practice on their own schedule.
4. **Honest progression.** Bhasa does not claim to issue official external certifications (such
   as JLPT, DELF, or TOPIK). It prepares learners for real fluency and unseen Atma Level Exams.
5. **Clear separation from Atma Dokim.** Dharma holds language tasks and routines; Bhasa is where
   the learner practices them; Atma Dokim Exams decide verified stage progression and points.

## How the pieces fit together

```text
Dharma tasks/routines ──► Bhasa Studio (practice, FSRS, strokes, reader, shadowing)
                                │
                                ├─► bhasa.* Postgres schema (packs, items, fsrs_state,
                                │     sessions, attempts, focus_pins, mined_sentences)
                                │
                                ├─► Study evidence (governed Atma API / Dokim mastery)
                                │     └─► Unseen Atma Level Exams = sole verified stage gate
                                │
                                └─► Diagnostic Error Profile (bhasa diagnostics)
                                      └─► Atma Guiding Agent (atma-guide) via scoped MCP
```

- **Dharma** tracks what the learner intends to do (for example, "Learn N5 Kanji" or "Practice
  Devanagari").
- **Bhasa** enacts that practice deterministically and records granular attempt telemetry:
  error tags, confused character/word pairs, modality gaps, and hint usage.
- **Atma Dokim Exams** remain the sole verified gate for moving past language stages. Bhasa
  never mutates Atma's database directly or bypasses Dokim verification rules.
- **The Atma Guiding Agent (`atma-guide`)** reads Bhasa's compact Diagnostic Error Profile via
  scoped MCP to tutor specific confusion pairs, run `i+1` conversation or writing practice, pin
  targeted focus drills back to Bhasa, and offer Atma exams when the learner is ready.

## Four-stage deterministic progression model

To move learners past beginner translation exercises into real reading, writing, and listening
competence without runtime AI, Bhasa organizes practice into four reusable engines:

1. **Orthography & Phonetics:** SVG vector stroke-order and curve-distance evaluation (e.g.,
   against KanjiVG or custom script vectors, avoiding OS IME autocomplete shortcuts) plus local
   microphone pitch-contour shadowing without cloud ASR or LLMs.
2. **Core Lexicon & Algorithmic Morphology:** FSRS spaced-repetition scheduling combined with
   declarative grammar state machines that generate conjugation, declension, agglutination, and
   minimal-contrast cloze drills from compact rule tables.
3. **Comprehensible Input Studio:** Graded readers with pre-tokenized hover lookup, glosses or
   furigana that auto-hide as items stabilize, 1-click sentence mining into FSRS, and optional
   synergy with Raga audio immersion.
4. **Exam Readiness & Atma Dokim Stage Handoff:** Diagnostic readiness summaries across skills
   and modalities leading into unseen Atma Level Exams (`atma/exams/`).

## Content and scaling strategy

Hand-authoring monolithic courses for dozens of languages does not scale. Bhasa separates
reusable deterministic engines in code from **declarative, static YAML language packs** compiled
and audited offline from open-licensed datasets (KanjiVG, JMdict, Kaikki/Wiktionary, Tatoeba,
and Universal Dependencies).

Proof-of-engine language roadmaps (`bhasa/packs/<lang>/pack.yaml`, declaring human `language`
display metadata and ordered `roadmap` stages and units; new languages added under `bhasa/packs/`
automatically render their own step-by-step roadmap in the app):

- **Japanese (`ja`)** — kana/kanji writing, pitch/listening, verb/adjective morphology, graded
  passages; aligns with existing Soul Tree nodes (`mental/languages/japanese/*`) and
  `atma/curricula/japanese.yaml`.
- **Hindi (`hi`)** — Devanagari abugida script/matra drills, core lexicon, morphology, graded
  passages; proves the engine does not hardcode Japanese assumptions.

**Teaching order.** The roadmap is the order a learner meets things: nothing may use a character
before a script item has taught it. List `items` in the same order, since the offline engine
introduces new cards in file order. `bhasa/tests/test_curriculum_order.py` checks every pack.

## UI delivery

Bhasa ships its own standalone, mobile-first React + Vite PWA in `bhasa/app/`, 100% isolated from
`web/`, following Omni's `<domain>/app/` + `/domains/<slug>/` bridge-mount pattern:

- **Single Vite build (`base: "./"`):** `bhasa/app/dist/` uses relative asset and manifest paths
  (`manifest.webmanifest`, `sw.js`, `icon.svg`) and hash routing (`#/languages`, `#/languages/:id`,
  with `#/packs` and `#/packs/:packId` kept as compatible aliases, plus `#/connect` and `#/about`)
  so the exact same bundle works when:
  1. **Mounted on Omni's host bridge at `/domains/bhasa/`** (`atma/mcp/local_server.py` serves
     `bhasa/app/dist/` via `AppFiles`), automatically detecting and reusing Omni's same-origin
     host session while keeping `web/` thin (`BhasaDomain.tsx` launcher card).
  2. **Started directly** as a standalone installable PWA on phone, tablet, or desktop.
  3. **Wrapped by Tauri 2** (`bhasa/app/src-tauri/`, identifier `org.omnios.bhasa`, product name
     `Bhasa`) for desktop macOS (`Bhasa.app`), Windows (`Bhasa.exe`), and Linux (`bhasa`), matching
     Omni Desktop's allowlisted launcher contract (`web/src-tauri/src/launcher.rs` passes
     `OMNI_HOST_URL`). Desktop builds validate bridge origins (`https://` or loopback `http://`)
     and store credentials exclusively in the OS keychain (`org.omnios.bhasa`).

Installing, host addresses and release files: [BHASA-DESKTOP.md](BHASA-DESKTOP.md). The desktop
app calls the host through a native client (`src-tauri/src/http.rs`), not the webview's `fetch`.

### Desktop build commands (`bhasa/app/`)

```bash
# macOS (produces Bhasa.app / .dmg under bhasa/app/src-tauri/target/release/bundle/)
cd bhasa/app && npm ci && npm run tauri build -- --bundles app,dmg

# Windows (produces Bhasa.exe / NSIS & MSI installers)
cd bhasa/app && npm ci && npm run tauri build -- --bundles nsis,msi

# Rust shell unit tests
cd bhasa/app/src-tauri && cargo test
```

## Data model (`bhasa/migrations/001_bhasa.sql`)

| Table / view | Purpose |
|---|---|
| `bhasa.schema_migrations` | Applied migration versions |
| `bhasa.packs` | Installed versioned language packs (`pack_id`, `locale`, `version`, `content_hash`, `manifest`) |
| `bhasa.items` | Pack items (`script`, `radical`, `vocab`, `morphology`, `cloze`, `passage`, `audio`) with optional `soul_tree_node` |
| `bhasa.fsrs_state` | Per-owner, per-item, per-modality FSRS scheduling state (`stability`, `difficulty`, `reps`, `lapses`, `state`, `due_at`) |
| `bhasa.sessions` | Practice sessions with optional `dharma_task_id` link and item/correct counts |
| `bhasa.attempts` | Individual graded attempts with `error_tags`, `confused_with`, `hint_used`, `rating` (1–4), and `latency_ms` |
| `bhasa.focus_pins` | Active focus targets pinned by the `owner`, `guide`, or `system` |
| `bhasa.mined_sentences` | Sentences saved from graded readers for review |
| view `bhasa.error_diagnostics` | Aggregated attempt counts, hint counts, and accuracy by `(owner_id, pack_id, modality)` |

## CLI (`bhasa/bin/bhasa`)

Every command supports `--json`. The database is `BHASA_DATABASE_URL`, falling back to
`OMNI_DATABASE_URL`. `BHASA_PYTHON` (or `OMNI_PYTHON`) overrides the discovered Python
interpreter (`core/.venv/bin/python` or `.omni-local/base/bin/python`).

```bash
bhasa/bin/bhasa migrate [--dry-run] [--json]
bhasa/bin/bhasa status [--json]
bhasa/bin/bhasa packs [list|sync|validate|forms] [--packs-dir DIR] [--pack PACK] [--json]
bhasa/bin/bhasa drill --pack PACK [--modality M] [--level L] [--limit N] [--max-new N] [--owner O] [--json]
bhasa/bin/bhasa sessions [--limit N] [--owner OWNER] [--json]
bhasa/bin/bhasa diagnose [--pack PACK] [--owner O] [--limit N] [--json]
bhasa/bin/bhasa diagnostics [--pack PACK] [--owner OWNER] [--limit N] [--json]
```

`bhasa packs validate` runs completely offline with no database connection required.

The unpaired app grades grammar forms from `bhasa/packs/<pack>/forms.json`, which
`bhasa packs forms` generates from `morphology.py` (also offline). Run it after changing a grammar
item or a morphology rule; a test fails while the file is stale.

## Deterministic engines (`bhasa/engine/`)

| Module | Role |
|---|---|
| `packs.py` | YAML pack discovery, validation (including SVG stroke & morphology dry-run checks), canonical SHA-256 hashing, and idempotent DB sync |
| `fsrs.py` | Pure FSRS-5 spaced-repetition scheduler (`schedule`, `retrievability`, `next_interval`) and bounded micro-goal queue selector (`select_due_queue`) |
| `strokes.py` | SVG path / polyline parser (`M/m/L/l/H/h/V/v/Q/q/C/c/Z/z`), shared-box glyph normalization, discrete Fréchet distance, direction cosine, and swapped-order / reversed-stroke / stroke-count diagnostics |
| `morphology.py` | Declarative rule-driven inflection generator (with irregular overrides and cross-script reading rules), NFKC answer normalization, and distractor confusion grading |
| `diagnostics.py` | Diagnostic Error Profile aggregator (`weak_items`, `known_item_ids`, `due_count`, `exam_readiness_hint`), graded reader auto-hiding gloss annotator, and DB-backed drill queue builder |

## Roadmap

1. **Phase 1 — Domain onboarding (`OMNI-413`, `platform`, done):** Docs, domain rules, manifest,
   initial `bhasa` schema, CLI, tests, and CI/layout wiring.
2. **Phase 2 — Deterministic engines & `ja`/`hi` starter packs (`OMNI-414`, `bhasa`, done):**
   Pack loader/validator, FSRS-5 scheduler, SVG stroke evaluator, morphology drill generator,
   diagnostic aggregator, starter packs (`bhasa/packs/ja/`, `bhasa/packs/hi/`), CLI commands, and
   tests.
3. **Phase 3 — Bridge, Dharma linkage & guide MCP (`OMNI-415`, `atma`, done):** Domain metadata,
   `/api/bhasa/*` REST endpoints, governed `study_session` evidence emission to Atma Dokim, and
   `bhasa_error_profile` / `bhasa_pin_focus` tools for `atma-guide`.
4. **Phase 4 — Standalone Bhasa PWA, study features & Tauri (`OMNI-416` + `OMNI-433`–`OMNI-447`):**
   Standalone `bhasa/app/` PWA mounted at `/domains/bhasa/`, cross-device session retries,
   study materials & sentence mining, `ja`/`hi` beta lessons, interactive stroke/drill/reader/audio
   studios, and Tauri 2 desktop packaging (`org.omnios.bhasa`).
5. **Phase 5 — Offline open-dataset compiler (`OMNI-417`, `bhasa`):** Reproducible pack
   compilation and validation tools (`bhasa/tools/`) consuming open-licensed datasets.

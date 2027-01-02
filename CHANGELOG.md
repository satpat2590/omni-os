# Changelog

Omni OS releases. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

**Rule:** every Atma UAT rebuild ships a release: bump `VERSION` (then `python3 scripts/version_sync.py --write`), add a section here, tag the deployed commit `vX.Y.Z`. See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#releases).

## v0.0.26 — 2027-01-02

### Bhasa Journey, Curriculum & Dharma Sync

- **Illustrated roadmap & UI polish:** Turned the Bhasa roadmap into an illustrated journey with aligned unit/checkpoint markers, top-bar language switching and practice access, and offline stories with narration and guided reading (`#352`, `#353`, `#354`, `#358`).
- **Curriculum & offline grammar forms:** Rebuilt Japanese and Hindi progression so nothing is read before it is taught, and added offline grammar-form quizzing and grading (`#360`, `#361`).
- **Mastery, exam & Dharma sync:** Fixed Soul Tree mastery 0..100 display, Atma exam result parsing, and kana exam level filtering (`#366`); added explicit Sync to Dharma and node-targeted task creation on Bhasa leg completion (`#368`).
- **Docs:** Documented Bhasa MCP tools in the Atma guide skill and README (`#365`).

### Soul Tree, Atma & Gardener

- **Autonomous Gardener & two-home nodes:** Allowed the Gardener to grow the Soul Tree on its own (`#348`), linked and displayed two-home Soul Tree nodes across REST, CLI, and UI (`#357`, `#359`), and shared category points when a task belongs to two categories (`#351`).
- **Proficiency bands:** Added coarse proficiency-band granularity for Atma language subtrees and Dokim groups (`#367`).

### CI & Release Automation

- **Three-tier CI gate:** Introduced path-targeted PR suites, batched main runs, and tag release verification (`#364`).
- **Runner & test hardening:** Bootstrapped rustup for `raga-desktop` on self-hosted macOS runners (`#344`), isolated e2e bridge ports (`#345`), updated the Hindi Firefox exam e2e (`#355`), stabilized Soul Tree search timing (`#356`), and hardened browser fixture checks and uv cache handling (`#362`, `#363`).

## v0.0.25 — 2027-01-01

### Bhasa Roadmap UX, Standalone Mode & Soul Tree Skill Tests

- **Visual roadmap & guided units:** Replaced the five-tab language page with a stepping-stone roadmap and a distraction-free guided unit session (Lesson, Handwriting, Listening, Story, Complete) (`#349`).
- **Standalone local mode:** Bhasa opens straight into bundled Japanese and Hindi roadmaps with no login wall, saves progress and spaced-repetition state on the device, and syncs local sessions to Omni once connected (`#349`).
- **Atma Soul Tree skill tests:** Shows live Soul Tree mastery ranks and runs Atma skill checks and stage exams inside Bhasa when connected; local checkpoints when standalone (`#349`).
- **Drill fixes:** Live per-stroke handwriting validation with a recall mode (`#340`), teach-first study cards with phonetic hints (`#341`), instant per-card feedback with a segmented progress bar (`#343`), blind listen-first practice (`#342`), and no more `Expected: null` in story comprehension (`#339`).

### Atma

- **Hindi curriculum & exams:** Added the Hindi Soul Tree curriculum and level exams, and reject empty Bhasa answer keys with `422` instead of recording fake failures (`#338`).

## v0.0.24 — 2027-01-01

### Bhasa Language Roadmaps, Progression & Voice

- **Language Roadmaps:** Replaced pack-centric labels with guided per-language roadmaps for Japanese and Hindi, unit cards, and Dharma goal linking (`#332`).
- **Day-1 unit progression & advance:** Separated Day-1 learned FSRS items from 7-day Stage Exam Gate stability, isolated `modality=practice` drill queues from handwriting, replaced looping Unit 1 drills with smart next-unit advance CTAs, and added server-graded reading comprehension checks (`#333`, `#334`).
- **Dharma auto-discovery & linking:** Loaded active `/api/tasks` on session startup, fixed cross-language task leakage, and auto-linked per-language / unit-matched Dharma goals with persistent opt-out (`#335`).
- **Spoken audio & pitch shadowing:** Replaced synthesized sine-tone `.wav` files with offline Kokoro-82M spoken Japanese and Hindi recordings, calibrated microphone pitch detection, added a visual SVG pitch-contour overlay, and saved completed listening sessions (`#336`).

### Atma, Dokim, Odin & Gardener

- **Mastery & classifier fixes:** Validated placement exam kinds before allocating mastery (`#324`), replayed mastery in assessment insertion order (`#325`), pruned stale vector cache files (`#327`), skipped the local Odin router in `api` mode (`#328`), aligned REST/MCP `reclassify` `request_id` handling (`#329`), clarified Pi `--approve` docs (`#330`), and removed Gardener's implicit `~/omni-main` defaults (`#331`).

## v0.0.23 — 2026-12-31

### Bhasa desktop

- **Installers & native sign-in:** Packaged macOS universal (`.dmg`) and Windows (`.exe` / `.msi`) Bhasa desktop installers with `SHA256SUMS` and a native Rust HTTP client for `/api/*` sign-in (`#300`).
- **Release automation:** Tagging a release now builds and attaches both Omni and Bhasa desktop installers without mixing updater manifests (`#300`).

### Atma & Dokim mastery

- **Mastery correctness:** Fixed Dokim `learned_score`, coverage, and routes (`#306`), stopped `GET /api/mastery` from writing assessment history (`#307`), preserved shared-node mastery across sibling objectives (`#314`), and accepted typed `yes`/`no` answers in Japanese quizzes (`#321`).
- **Concurrency & durability:** Converged simultaneous writes of the same evidence record (`#310`), locked multi-objective replays in a consistent order (`#315`), kept exam closes intact if a mastery write fails (`#316`), shared one open session across concurrent quiz starts (`#317`), and prevented older mastery replays from overwriting newer ones (`#318`).
- **Performance:** Added the newest-first task completions index (`037_completions_recent_index.sql`, `#301`), reused web build status for 10 seconds (`#302`), cached errand-detector vectors on disk (`#303`), and summed Soul Tree points in SQL (`#305`).

### Security & Gardener

- **Redirect hardening:** Blocked token forwarding on redirects in provider clients (`#308`), Jev, and classifier HTTP calls (`#311`, `#313`), and consolidated shared provider HTTP helpers while removing dead code (`#304`).
- **Gardener:** Restricted credentials inherited by Gardener's Pi reviewer (`#319`), read complete YAML descriptions (`#320`), and added offline tests for publication, sync, and review safeguards (`#322`).

### Tests

- **Reliability:** Ensured the Atma suite imports the current checkout's `lib/` (`#309`) and stopped a late web test fetch from flaking the filter test (`#312`).

## v0.0.22 — 2026-12-29

### Bhasa beta

- **Standalone app:** A Bhasa PWA mounted at `/domains/bhasa/`, with its own entry point in Omni (`#286`).
- **Lessons:** Japanese and Hindi beta lessons (`#284`), and short lessons with host grading and resumable saves (`#288`).
- **Study materials:** An API for study materials and mined sentences (`#287`), and graded passages with sentences saved for review (`#292`).
- **Practice:** Japanese and Devanagari handwriting tracing and grading (`#291`), and local pitch comparison for listening and shadowing (`#293`).
- **Atma links:** Lessons link to Dharma and show Atma exam readiness (`#290`); readiness links open the exam catalog (`#289`).
- **Offline and sync:** Offline practice persists and replays confirmed work (`#294`), and session retries and concurrent reviews are safe across devices (`#283`, `#295`).
- **Desktop shell:** A Tauri 2 Bhasa shell with host pairing and OS keychain storage (`#298`). No installers are published for it yet.
- **CI:** Pull requests test and build the Bhasa app (`#285`).

### Platform

- The Atma and Bhasa service workers each clear only their own old offline caches (`#296`, `#297`).
- `version_sync.py` now stamps the release number into the Bhasa app and its desktop shell.

## v0.0.21

### Atma Compass & Dharma Goals

- **Architecture & docs:** Defined **Atma Compass** (read-only 3-lens orientation + additive Goal Bridges, not a 5th keeper, never auto-creates Dharma tasks) and optional, tree-swap-safe **Dharma Goals** (`#269`, `docs/ATMA-COMPASS.md`, `docs/benchmarks/compass-baseline-2026-12-28.md`).
- **Curated Compass benchmark & graph links:** Added the 80-case `compass_benchmark.json` and enriched core `tag_dependencies` and `also_in` links across Soul Tree subtrees (`#272`).
- **Dharma Goals:** Added `public.goals` and `public.goal_nodes` (migration `036`), CRUD + anchor management, and `atma goals` CLI (`#270`).
- **Atma Compass engine & CLI:** Built the content-hashed `.npz` Tier-0 MiniLM + graph discovery engine (`search`, `similar`, `explore`, `bridge`, `eval`) with zero-shot custom tree support and `lexical_fallback` (`#271`, reaching `73/80` / `91.2%` on ONNX).
- **Bridge REST & MCP + Web UI:** Exposed `/api/compass/*`, `/api/goals*`, and `compass_*`/`goals_*` MCP tools (`#275`), and added the **Compass** workspace and local MiniLM Goals picker to the Omni web app (`#274`).
- **Atomic, tree-scoped goal writes:** Goal creation and anchor replacement commit in one transaction, validate every anchor first, and reject cross-tree overrides on replacement (`#277`).
- **Tree-scoped Compass UI:** Goal focus highlights, anchor navigation, and draft anchor `tree_id`s stay scoped to the active Soul Tree; anchors on other trees are labeled and not clickable (`#278`).
- **Actual search backend in the picker:** The Compass pickers drop the hardcoded MiniLM wording and show the backend Compass actually used, such as `ONNX MiniLM` or `Lexical fallback (no local model)` (`#279`).
- **Release checks & docs:** Added a custom-tree Compass end-to-end CLI test, `docs/ATMA-COMPASS.md`, and the eval baseline doc (`#276`); restored the ONNX 85% hit-rate gate hidden by a duplicate test (`#280`); corrected the docs on how to select `lexical_fallback` (`#281`).
- **macOS NumPy warnings:** Pinned `numpy==2.3.5` to stop false matmul `RuntimeWarning`s on Apple M4; eval results are unchanged (`#282`).

### Bhasa

- Onboarded the Tier 2 **Bhasa** language-learning domain with deterministic engines, `ja`/`hi` starter packs, bridge mount, launcher card, Dokim handoff, and guide MCP tools (`#266`, `#267`, `#268`).

## v0.0.20

### Atma

- [The architecture map](docs/ATMA-ARCHITECTURE.md) names Dharma, Odin, Gardener and Dokim, explains the shared Soul Tree and shows where the optional Guiding Agent fits. Find **Odin** in host settings and CLI help. Settings files, routes and job names stay compatible (#264).
- Gardener edits Soul Tree data only. Sharded tree edits validate through the index, and node hashes include facets and tag dependencies. Run `atma/bin/atma soul-tree drift --against trained` to see whether Odin needs a refresh. CI reports the same comparison for every author. A drift warning never activates a new model (#262).
- Odin abstains on unknown primary paths and ignores unknown secondary paths. The daily provider can only choose supplied targets. Legacy HTTP clients now use governed capture even if `ATMA_LEGACY_AUTOTAG` is set. Existing task history and manual tags are preserved (#263).

### Platform

- Removed the experimental Omni agent routing classifier and its example ontology. Explicit domain dispatch and Atma’s Odin backends remain available (#261).
- The web build records the release in `web/dist/build.json` (#259).

## v0.0.19 — 2026-12-26

Covers everything merged since v0.0.18 (`26cf812`).

### Cross-platform host, desktop, and boot services
- Host installer and user services for Linux (`systemctl --user`) and Windows (`.\install.ps1`, Task Scheduler), Linux desktop packages (`.AppImage`, `.deb`), and desktop due-routine notifications (#247, OMNI-50)
- Platform-agnostic Omni Studio and host routes across macOS, Linux, and Windows (#232, OMNI-354)
- Start Atma at boot by default on macOS via LaunchDaemons, with `./install.sh --no-autostart` and `./install.sh autostart on|off|status` (#244, OMNI-359)
- Desktop webview CSP tightened (#228, OMNI-299), desktop HTTP clients reused (#230, OMNI-298), and offline check-in flush waits for network reachability (#233, OMNI-221)

### Bridge, auth, and remote access
- OAuth 2.1 with PKCE and dynamic client registration on the MCP bridge; migration 030 (#245, OMNI-112)
- Device-bound WebAuthn passkeys and browser-only invites for remote access; migration 031 (#252, OMNI-195)
- Matching day's completion receipt returned when a routine check-in was already recorded (#226, OMNI-180), `PATCH` supported on archived tasks (#241, OMNI-166), native reclassification of closed tasks (#231, OMNI-219), and owner-scoped CLI task mutations (#225, OMNI-341)

### Dokim, learning, and mastery
- Durable Dokim skill mastery, Japanese curriculum, timed local mastery quizzes, Japanese study/immersion evidence adapters, opt-out placement, and agent-asked fallback quizzes; migrations 032–033 (#249, #256, OMNI-176)
- Synthetic Japanese Dokim review model and review samples (#103, OMNI-210)
- WHOOP sleep and daily recovery ingestion for Dokim rules (#243, OMNI-144)
- Atma Guiding Agent documentation (#254, OMNI-394)
- Optional Atma Guiding Agent for Hermes, Pi, and custom hosts: a portable skill for lessons, practice, and progress reviews. Migration 034 drops the implicit verification author (#255, OMNI-395)

### Soul Tree, Odin, and Gardener
- Soul Tree sharded by L1 branch under `atma/soul_tree/tree/`, per-root depth budgets, and ANN semantic audit (#246, OMNI-193)
- Soul Tree Schema v3 typed facets and person-affinity prototype (#250, OMNI-90, OMNI-91)
- Odin route training labels, distillation, Tier 1 prototype refresh (#248, OMNI-35), expanded-node benchmark split (#235, OMNI-356), trailing capture intent handling (#236, OMNI-357), and tie-breaker backoff reliability (#237, OMNI-69)
- Gardener and Pi loops for Soul Tree curation (#240, OMNI-238)
- Soul Tree credit filter synced across web views (#234, OMNI-355) and `TreeCanvas` split into focused modules (#242, OMNI-358)
- Community Soul Trees: several trees side by side with `tree_id`-scoped tags and points, one active-tree resolver, per-tree Odin model binding, and tree-scoped Dokim rules. Migration 035 (#251, OMNI-214)

### Core, plugins, and Raga
- Core reserves monthly job spend before starting a run; core migration 006 (#238, OMNI-169)
- `core.runs` finalized cleanly when a plugin hook fails (#223, OMNI-340), and ineffective registry plugin fields rejected (#229, OMNI-209)
- Raga Music subtree rhythm sessions and opt-in hook candidates; Raga migration 003 (#239, OMNI-236)

### Docs
- Documentation refreshed across README, `docs/`, components, and skills to match `main` (#257, OMNI-396)

## v0.0.18 — 2026-12-25

Covers everything merged since v0.0.17 (`fb6e4be`).

### Atma learning and exams
- Music theory question pack: 108 original questions and three Dokim proof groups (#206, OMNI-332)
- Hindi is a full Soul Tree subtree with seven skill children (#208, OMNI-338)
- Hindi level exam: 414 questions and its Dokim proof groups (#209, OMNI-339)
- A learning guide can offer an exam, and write one where Atma has none. A pass on a guide-written exam is self-verified, never verified. Migration 029 adds `exam_packs` and `exam_offers` (#218, OMNI-350)

### Dharma
- Day and week calendars, with optional Google Calendar publication. Migration 028 adds the floating `tasks.scheduled_on` date (#207, OMNI-327)
- Subscribe to Dharma from any calendar app with a private link. The link opens only the feed, and the bridge access log hides the key (#215, OMNI-349)

### Atma web app
- Soul Tree foliage clouds, 2D rosette clusters, semantic zoom, and an Atma-only sidebar that drops the Domains/Raga rail (#220, OMNI-351)

### Bridge, MCP, and plugins
- Plugin sync lifecycle shared across Core and Atma (#210, OMNI-337)
- Dharma domain logic moved out of the legacy FastAPI app (#211, OMNI-333)
- CLI, desktop, and bridge read and archive tasks one way (#212, OMNI-335)
- Bridge tools, routes, and OpenAPI built from one registry (#213, OMNI-336)
- Remaining legacy HTTP operations moved onto the bridge (#214, OMNI-334)
- Atma MCP initialization fixed across stdio and HTTP clients (#216, OMNI-343)
- `/api/agent/*` mirrors and the legacy remote MCP server retired (#219, OMNI-344)
- One vocabulary and writer for `classifier.json` (#217, OMNI-345)

### Docs
- README copy rewritten in the owner voice (#221, OMNI-352)

## v0.0.17 — 2026-12-24

Covers everything merged since v0.0.16 (`462c4f8`).

### Atma learning and exams
- A check-in is verified only when the exam was passed: a skill needs the pack's pass mark with at least five answered questions, a failed exam doesn't use up the check-in's retries, and check-ins made before any exam wait for later verification (#200, OMNI-324)
- CFA Level I exam pack: 171 original questions over ten topics, a 60-question level exam and ten-question skill checks, with explanations shown after answering. Exam packs no longer have to be languages (`speech` optional, new `knowledge` strand) (#201, OMNI-325)
- CFA Level I bank grows to 320 questions (pack revision 2); equities, probability and statistics, economics, corporate valuation and alternative investments now name their CFA topic, so CFA study tasks file under the right skill (#202, OMNI-328)
- The Gardener now grows proof along with skills: it reports how each node is proved, may edit exam packs and their tests (the proof engine stays blocked), and its release step also runs the exam and Dokim group tests (#203, OMNI-330)

### Atma web app
- Soul Tree UI scales to 10,000+ nodes: subtree drill-down with breadcrumbs and sibling switcher, progressive canopy with `+N` cluster buds, quadtree culling and zoom-level detail on the canvas with a minimap, a virtualized canopy list, and a shared pre-indexed catalog for fast search. Also fixes the d3-zoom teardown jump and per-keystroke layout rebuilds (#204, OMNI-329)

## v0.0.16 — 2026-12-23

Covers everything merged since v0.0.15 (`e9d9d23`).

### Atma learning and exams
- Level exams, with Japanese as the first language: a placement test finds the level, a level exam passes or fails one, and a ten-question check covers one skill. Exam packs are data (`atma/exams`); sitting an exam needs the confirm permission. Migration 027 adds `exam_sessions` and `exam_answers` (#198, OMNI-320)
- Check-ins now earn 10 x path level x streak instead of flat points; a missed week costs one step, and a late task earns half instead of losing points. Existing completions are unchanged (#196, OMNI-319)

### Soul Tree and Odin
- 55 new nodes for everyday gaps (pets, driving, therapy, quitting habits, languages and more), for 1,052 nodes net; examples moved down from 38 parents to their children, and 31 cut-off rubrics rewritten (#190, OMNI-311)
- "Quit X" goals now reach a node about ending X; "never miss" and "don't forget" count as yes. Stored tasks are re-routed once by the daily pass (#191, OMNI-312)
- Removed Odin's unused routers (coarse_to_fine, dual_system, hybrid_sparse), bakeoff and the old daily word-similarity pass; an install set to a removed backend falls back to flat_fusion with a warning (#192, OMNI-313)
- Shared Dokim proofs per cluster of Soul Tree nodes: workouts can confirm physical-cluster check-ins when the sport fits (#194, OMNI-317)
- The preview daemon test waits up to 30s for a slow index build, fixing a flake on main (#194, OMNI-317)

### Raga
- Standalone Raga studio: voice takes become editable parts, on-device microphone analysis, portable projects, longer arrangements, and optional loopback or remote Omni setup (#193, OMNI-316)
- Studio keeps note edits on the intended notes and recovers broken drafts (#197, OMNI-321)

### CI
- Pull requests skip the macOS Raga desktop job unless they touch `raga/` (it still runs on main and nightly), with Rust caching; Omni desktop packages build only on `v*` tags and manual runs; Playwright browsers are cached and PRs run Chromium only, with one retry in CI (#195, OMNI-318)

## v0.0.15 — 2026-12-23

Covers everything merged since v0.0.14 (`e53cea8`).

### Plugins
- The app shows the real plugin status: a good sync records `ok`, a bridge health check without credentials no longer overwrites a working plugin, a sync older than 48 hours is an error, and Omni core reports the status of plugins it polls (e.g. Spotify) to Atma. The Plugins screen shows the last sync and locks settings of Omni-managed plugins (#185, OMNI-307)

### Soul Tree and Odin
- Soul Tree grows from 247 to 999 nodes, with 1,504 new benchmark cases; `atma soul-tree import` adds a batch of nodes and cases whole or not at all (#188, OMNI-308)
- Flat fusion is the default classifier backend (`ATMA_CLASSIFIER_BACKEND` overrides it): fewer automatic links, about half as many wrong links. Optional local decision model for close calls, off by default (#188, OMNI-308)
- Two homes: a node can name a second home in another root (`also_in`, set on 11 nodes), and its tasks are linked to both; stored routes are refreshed when second homes or the decision model change (#188, OMNI-308)
- The tree loads about 8x faster and is cached while unchanged; Atma API tests run in parallel in CI (#188, OMNI-308)
- Known gap: the 752 new nodes do not yet meet the release gate (66.8% linked, 9.7% wrong), and no trained pack or snapshot ships with them (#188, OMNI-308)

## v0.0.14 — 2026-12-22

Covers everything merged since v0.0.13 (`ade960c`).

### Atma web app, bridge and desktop
- Desktop `lan_fetch` and CA bootstrap responses are streamed with size caps (16 MiB and 64 KiB), so oversized responses are aborted instead of buffered in full (#162)
- Classifier API key and growth-context consent are cleared when the endpoint or provider changes; Studio gains write-only key rotation/removal and model ID, and accepts the legacy `local`/`hybrid` mode names (#161)
- Read-only Dharma classification audit (`atma soul-tree dharma-audit`) and stale Odin detection: classification snapshots record tree and model fingerprints, and automatic routes are revisited when they change (#164)

### Board
- `omni board sync` moves open cards linked to merged pull requests to `done`, with `--dry-run`, `--merged-pr` and `--force` (#163)

### Soul Tree and Odin
- Soul Tree v3 expansion, 167 -> 247 nodes across all four roots; stratified benchmark grows to 500 cases (#175)
- Odin Tier 2 retrain snapshot `pack-1.1.0` (holdout gate passed: 92.00% coverage, 3.60% wrong); candidate model artifacts stay local, no production activation (#175)

### Raga
- Ensemble Producer view: keyboard-first piano, synths and a drum machine, with song mode chaining up to eight bars for stereo WAV export (#180)

### Docs
- README rebuilt for end users, with a new logo and screenshots; agent role files consolidated and stale docs updated (#184)

## v0.0.13 — 2026-12-19

Covers everything merged since v0.0.12 (`35a6c97`). First release whose desktop apps update themselves; apps installed from earlier releases need one manual reinstall.

### Omni Desktop and web app
- Desktop app updates itself from signed GitHub releases: update banner, `latest.json` manifest, signing key in a tag-only `release` environment (#182)
- `VERSION` is stamped into every web and desktop package, and CI fails on drift; installers now carry the release number, and the desktop version check works (#181)
- Desktop sends every bridge request through the native client, so pairing works without CORS settings; clearer certificate hints when pairing fails (#179)
- Offline check-ins and saved reads are kept per host, so switching hosts on desktop never sends one host's check-ins to another (#178)

### Odin classifier and Soul Tree
- Hierarchical and lexical scaling fixes, and BM25+ scale invariance, for larger Soul Trees (#176)
- Tier 2: fix the train/eval mismatch and observer false abstains (#174), use a max-min safety margin in OOF logit-shift calibration (#173), fix `PyTorchEncoderTrainer` convergence and the Gardener ONNX gate (#172)

### Gardener (Pi)
- Interactive TUI startup menu, Atma target auto-detection and a custom green footer (#171)

### Raga
- Play, record and edit the Ensemble from the keyboard (#177)

## v0.0.12 — 2026-12-18

Covers everything merged since v0.0.11 (`eb8ea22`).

### Gardener (Pi)
- Fix Gardener TUI startup crash (`currentGitBranch` ReferenceError) and cache header info in `refreshStatus` so `render()` performs zero per-frame disk or git I/O (#168)

### Raga
- Raga Ensemble: play, edit and record a two-bar groove with a bundled CC0 sound bank and native WAV export (#169)

## v0.0.11 — 2026-12-17

Covers everything merged since v0.0.10 (`84ec894`).

### Atma web app and bridge
- Bridge web sign-in with scrypt passwords, revocable sessions, owner and viewer accounts, and a connections list; migration 026 (#143)
- `/api/skill-tree` gains node ids, recency, active-task counts and drill-down endpoints (#144)
- Legacy `static/mindmap.html` and `mindmap.py` retired in favor of the Atma web app at `/app/` (#150)
- Atma UI overhaul: Twilight Sanctuary design and living organic Soul Tree (#151)
- Unified Omni Host Gateway API under `/api/host/*` (#157)
- Omni Studio UI redesign: Raga-aligned design system, Domain Rail, Host Control and PlatformBridge (#158)
- Omni Desktop app: Tauri 2 shell for Mac and Windows (#159)

### Board
- Bridge, MCP board tools and core CLI use one repository board via `OMNI_BOARD_URL`, with compare-and-set card writes (#139, fixes #136)

### Gardener (Pi)
- Structured, secret-redacted telemetry and `gardener trace`; scope fence guardrails and retrain routing fixes (#142)
- Green Gardener Pi theme, ASCII header and read-only `dharma_tasks` tool (#165)

### Raga
- Desktop listening room and local audio engine (#145); desktop tests registered in CI (#146)
- Authenticated Raga host library, streaming and project revisions; migration 002 (#147)
- Scoped foreground Spotify Connect actions in the provider (#148)
- Glass Garden rendered with a deterministic sampler and synth (#149), editable in Sound Lab and Studio (#154)
- Five audio-reactive scenes with per-scene controls (#152)
- Launch Raga from Omni and package the three desktop targets (#153)
- One Raga installation kept across local Mac builds (#160)
- Two local decks, live rhythm coding and Mixxx crate export (#156)
- Pairing with private Raga hosts; Spotify links open externally (#155)
- Local DJ bridges for djay (MIDI) and VirtualDJ (loopback), partner app launchers, and Bloom glass keys in Perform (#166)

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

# Soul Tree v3 Coverage Blueprint (`OMNI-189`)

> **Historical blueprint (`OMNI-189`):** This file preserves the pre-expansion design skeleton (`v3-coverage.yaml`). The live Soul Tree has since expanded past 1,050+ nodes across 63 per-L1 shard files (`atma/soul_tree/omni_soul_tree.yaml` + `atma/soul_tree/tree/`), added Schema v3 facets and per-root `depth_budgets`, and made root-share balance report-only in `audit.py`.

This directory holds the breadth-first v3 coverage skeleton ([`v3-coverage.yaml`](./v3-coverage.yaml)) authored for scaling Atma's Soul Tree from **155** to **996** nodes prior to the Phase 1 body-authoring waves and L1 sharding (`OMNI-193`).

## Design Principles

- **Breadth-first, pure additions:** All **155** existing nodes are preserved verbatim (`status: existing`) with zero renames, moves, or removals. Structural moves/renames wait on `OMNI-167` (stable database tag identity).
- **Granular carve-outs via `status: split`:** Where an existing L2 bundles distinct skills (`swimming-and-rowing`, `team-and-racket-sports`, `martial-arts-and-climbing`, `fixed-income-and-real-estate`), specific L3 leaves are added *under* the existing L2 with `status: split` and `splits_from` pointing to that existing node—avoiding sibling collisions today while documenting future post-`OMNI-167` reparenting.
- **Taxonomy coverage checklists (original scopes):** Checked against ISCED-F 2013, the Wikipedia Outline of Academic Disciplines, ACM CCS 2012, O*NET work/career domains, and IOC Olympic / recognized sports lists.
- **Known gaps closed:** Arts & Creativity (`OMNI-93`: visual arts, photography & film, design, crafts, plus reading subgenres), expanded human languages (28 languages plus `linguistics-and-phonetics`, including Mandarin, Korean, German, Arabic, Hindi, Italian, Portuguese, Russian, Sanskrit, Sign Languages, etc.), physical granularity (`OMNI-85`), financial granularity (`OMNI-86`), social granularity (`OMNI-87`), plus culinary arts, horticulture/gardening, and strategy games/puzzles.
- **Strict hygiene invariants:** `max_depth <= 3` (`L1/L2/L3`), zero 1-child internal chains, unique canonical slug IDs (`<parent>/<slugify(name)>`), names `<= 50` chars, and routine errands strictly excluded per `atma/soul_tree/activity_catalog.yaml`.

## Summary by Root

| Root | Existing | Proposed (`new`) | Proposed (`split`) | Proposed Total | Blueprint Total | Root Share % | Existing Share % |
|---|---:|---:|---:|---:|---:|---:|---:|
| `physical` | 31 | 160 | 24 | 184 | **215** | 21.6% | 20.0% |
| `mental` | 92 | 448 | 0 | 448 | **540** | 54.2% | 59.4% |
| `financial` | 17 | 108 | 4 | 112 | **129** | 13.0% | 11.0% |
| `social` | 15 | 97 | 0 | 97 | **112** | 11.2% | 9.7% |
| **Total** | **155** | **813** | **28** | **841** | **996** | **100.0%** | **100.0%** |

**Depth distribution:** L1 = **59**, L2 = **584**, L3 = **353**, L4+ = **0** (total = **996**, `merge` = **0**).

## Summary by L1 Subtree

### `physical` (13 L1 subtrees, 215 nodes)

| L1 Node ID | Name | L1 Status | Existing | Proposed | L2 Count | L3 Count | Subtree Total |
|---|---|---|---:|---:|---:|---:|---:|
| `physical/culinary-arts` | Culinary Arts | `new` | 0 | 11 | 10 | 0 | **11** |
| `physical/endurance` | Endurance | `existing` | 4 | 17 | 9 | 11 | **21** |
| `physical/gymnastics-and-acrobatics` | Gymnastics and Acrobatics | `new` | 0 | 7 | 6 | 0 | **7** |
| `physical/movement` | Movement | `existing` | 7 | 22 | 11 | 17 | **29** |
| `physical/nutrition` | Nutrition | `existing` | 3 | 11 | 9 | 4 | **14** |
| `physical/outdoor-and-adventure` | Outdoor and Adventure | `new` | 0 | 9 | 8 | 0 | **9** |
| `physical/preventive-health` | Preventive Health | `existing` | 3 | 11 | 9 | 4 | **14** |
| `physical/sleep-and-recovery` | Sleep and Recovery | `existing` | 3 | 11 | 9 | 4 | **14** |
| `physical/sports-and-athletics` | Sports and Athletics | `existing` | 4 | 31 | 5 | 29 | **35** |
| `physical/strength-training` | Strength Training | `existing` | 7 | 22 | 15 | 13 | **29** |
| `physical/target-and-precision-sports` | Target and Precision Sports | `new` | 0 | 11 | 10 | 0 | **11** |
| `physical/water-and-paddle-sports` | Water and Paddle Sports | `new` | 0 | 11 | 10 | 0 | **11** |
| `physical/winter-and-snow-sports` | Winter and Snow Sports | `new` | 0 | 10 | 9 | 0 | **10** |
| **Subtotal (`physical`)** | | | **31** | **184** | **120** | **82** | **215** |

### `mental` (24 L1 subtrees, 540 nodes)

| L1 Node ID | Name | L1 Status | Existing | Proposed | L2 Count | L3 Count | Subtree Total |
|---|---|---|---:|---:|---:|---:|---:|
| `mental/arts-and-visual-craft` | Arts and Visual Craft | `new` | 0 | 17 | 10 | 6 | **17** |
| `mental/business-and-strategy` | Business and Strategy | `new` | 0 | 11 | 10 | 0 | **11** |
| `mental/chemistry` | Chemistry | `existing` | 5 | 10 | 10 | 4 | **15** |
| `mental/computer-science` | Computer Science | `existing` | 23 | 47 | 28 | 41 | **70** |
| `mental/crafts-and-making` | Crafts and Making | `new` | 0 | 14 | 13 | 0 | **14** |
| `mental/design` | Design | `new` | 0 | 12 | 11 | 0 | **12** |
| `mental/earth-and-astronomy` | Earth and Astronomy | `existing` | 4 | 13 | 10 | 6 | **17** |
| `mental/education-and-pedagogy` | Education and Pedagogy | `new` | 0 | 9 | 8 | 0 | **9** |
| `mental/engineering` | Engineering | `new` | 0 | 15 | 14 | 0 | **15** |
| `mental/games-and-puzzles` | Games and Puzzles | `new` | 0 | 16 | 11 | 4 | **16** |
| `mental/horticulture-and-agriculture` | Horticulture and Agriculture | `new` | 0 | 12 | 11 | 0 | **12** |
| `mental/humanities` | Humanities | `new` | 0 | 20 | 10 | 9 | **20** |
| `mental/languages` | Languages | `existing` | 13 | 60 | 29 | 43 | **73** |
| `mental/law-and-legal-studies` | Law and Legal Studies | `new` | 0 | 12 | 11 | 0 | **12** |
| `mental/learning` | Learning | `existing` | 1 | 8 | 8 | 0 | **9** |
| `mental/mathematics` | Mathematics | `existing` | 8 | 25 | 18 | 14 | **33** |
| `mental/medicine-and-health-sciences` | Medicine and Health Sciences | `new` | 0 | 13 | 12 | 0 | **13** |
| `mental/mindfulness-and-focus` | Mindfulness and Focus | `existing` | 3 | 12 | 9 | 5 | **15** |
| `mental/music` | Music | `existing` | 6 | 25 | 20 | 10 | **31** |
| `mental/photography-and-film` | Photography and Film | `new` | 0 | 14 | 13 | 0 | **14** |
| `mental/reading-and-research` | Reading and Research | `existing` | 9 | 29 | 12 | 25 | **38** |
| `mental/science` | Science | `existing` | 16 | 20 | 7 | 28 | **36** |
| `mental/social-sciences` | Social Sciences | `new` | 0 | 17 | 10 | 6 | **17** |
| `mental/writing` | Writing | `existing` | 4 | 17 | 11 | 9 | **21** |
| **Subtotal (`mental`)** | | | **92** | **448** | **306** | **210** | **540** |

### `financial` (12 L1 subtrees, 129 nodes)

| L1 Node ID | Name | L1 Status | Existing | Proposed | L2 Count | L3 Count | Subtree Total |
|---|---|---|---:|---:|---:|---:|---:|
| `financial/accounting-and-corporate-finance` | Accounting and Corporate Finance | `new` | 0 | 7 | 6 | 0 | **7** |
| `financial/bills-and-obligations` | Bills and Obligations | `existing` | 1 | 3 | 3 | 0 | **4** |
| `financial/budgeting-and-cashflow` | Budgeting and Cashflow | `existing` | 1 | 7 | 7 | 0 | **8** |
| `financial/debt-and-credit` | Debt and Credit | `existing` | 3 | 10 | 7 | 5 | **13** |
| `financial/entrepreneurship-and-business` | Entrepreneurship and Business | `new` | 0 | 11 | 10 | 0 | **11** |
| `financial/estate-planning` | Estate Planning | `existing` | 1 | 6 | 6 | 0 | **7** |
| `financial/income-and-career` | Income and Career | `existing` | 4 | 15 | 7 | 11 | **19** |
| `financial/insurance-and-risk` | Insurance and Risk | `new` | 0 | 9 | 8 | 0 | **9** |
| `financial/investing` | Investing | `existing` | 5 | 23 | 11 | 16 | **28** |
| `financial/real-estate-and-housing` | Real Estate and Housing | `new` | 0 | 8 | 7 | 0 | **8** |
| `financial/saving-and-emergency-fund` | Saving and Emergency Fund | `existing` | 1 | 6 | 6 | 0 | **7** |
| `financial/taxes-and-compliance` | Taxes and Compliance | `existing` | 1 | 7 | 7 | 0 | **8** |
| **Subtotal (`financial`)** | | | **17** | **112** | **85** | **32** | **129** |

### `social` (10 L1 subtrees, 112 nodes)

| L1 Node ID | Name | L1 Status | Existing | Proposed | L2 Count | L3 Count | Subtree Total |
|---|---|---|---:|---:|---:|---:|---:|
| `social/collaboration-and-facilitation` | Collaboration and Facilitation | `new` | 0 | 7 | 6 | 0 | **7** |
| `social/communication-and-mentorship` | Communication and Mentorship | `existing` | 4 | 17 | 8 | 12 | **21** |
| `social/community-and-volunteering` | Community and Volunteering | `existing` | 3 | 12 | 9 | 5 | **15** |
| `social/empathy-and-support` | Empathy and Support | `new` | 0 | 7 | 6 | 0 | **7** |
| `social/family` | Family | `existing` | 3 | 13 | 7 | 8 | **16** |
| `social/friendships` | Friendships | `existing` | 1 | 7 | 7 | 0 | **8** |
| `social/hospitality-and-etiquette` | Hospitality and Etiquette | `new` | 0 | 7 | 6 | 0 | **7** |
| `social/leadership-and-management` | Leadership and Management | `new` | 0 | 10 | 9 | 0 | **10** |
| `social/professional-network` | Professional Network | `existing` | 3 | 10 | 8 | 4 | **13** |
| `social/romantic-and-partner` | Romantic and Partner | `existing` | 1 | 7 | 7 | 0 | **8** |
| **Subtotal (`social`)** | | | **15** | **97** | **73** | **29** | **112** |

## Policy Calls for Owner Review (Before Phase 1 Waves)

Before Phase 1 expansion waves author full node bodies, contrastive rubrics, `>= 5` examples, and stratified benchmarks (`OMNI-193`), the owner should settle these five policy calls:

### 1. Root-Share Balance Policy (`audit.py` 8%–60% Cap)
- **Current state:** `atma/soul_tree/audit.py` enforces `DEFAULT_MIN_ROOT_SHARE_PCT = 8.0` and `DEFAULT_MAX_ROOT_SHARE_PCT = 60.0` under `--strict`. Today `mental` sits at `92/155 = 59.4%`, blocking mental-first waves unless other roots grow in lockstep.
- **Blueprint state:** This blueprint lands comfortably inside the existing band (`mental` 54.2%, `physical` 21.6%, `financial` 13.0%, `social` 11.2%).
- **Decision needed:** Should `audit --strict` (a) keep the 8%–60% hard cap and sequence Phase 1 waves across roots in parallel, (b) adopt explicit per-root target bands (e.g., `mental` 45–60%, `physical` 18–25%, `financial` 10–18%, `social` 10–18%), or (c) downgrade root-share checks to report-only `info` findings so parallel L1 waves (`OMNI-190`) never block on wave ordering?

### 2. Per-Root Depth Budgets (`OMNI-88`)
- **Current state:** Flat `max_depth = 3` (`root/L1/L2/L3`) across all roots. Every node in this blueprint strictly obeys `max_depth <= 3`.
- **Tension surfaced by blueprint:** Deep domains—especially `mental/languages/<lang>/<skill>`, `mental/computer-science/<subfield>/<topic>`, `mental/science/<discipline>/<subdiscipline>`, and `physical/sports-and-athletics/<group>/<sport>`—saturate depth 3 immediately, preventing a 4th level (e.g., `mental/science/physics/quantum-and-modern-physics/...` or splitting `team-and-racket-sports` cleanly without flattening).
- **Decision needed:** Keep flat `max_depth = 3` for the ~1,000-node v3 rollout (recommended for Phase 1 breadth-first stability), or unlock opt-in depth 4 for `mental` and `physical` via `OMNI-88` before Phase 1 waves start?

### 3. Whether a 5th Root Is Warranted (e.g., `creative` / `arts` or `career`)
- **Current state:** Four canonical roots (`physical`, `mental`, `financial`, `social`) are wired across Atma's UI, scoring, governance, and `schema.py` (`VALID_ROOTS`).
- **Trade-off:** Arts, design, crafts, music, photography/film, and creative writing together account for ~100+ nodes under `mental`; similarly, career & business strategy spans `financial` (income/money execution) and `mental/business-and-strategy` (analytical discipline).
- **Decision needed:** Confirm keeping the 4-root model (recommended: avoids schema/UI/classifier churn and keeps `mental` at ~54%), or evaluate a 5th root (`creative`) for a future v4 milestone.

### 4. Handling of `split` Carve-Outs, Renames, and Reparenting (`OMNI-167`)
- **Current state:** All 155 existing IDs stay untouched in Phase 1. Four coarse existing L2 nodes receive L3 `split` children (`physical/endurance/swimming-and-rowing`, `physical/sports-and-athletics/team-and-racket-sports`, `physical/sports-and-athletics/martial-arts-and-climbing`, and `financial/investing/fixed-income-and-real-estate`).
- **Post-`OMNI-167` candidates:** Once stable database tag identity lands, decide whether to (a) split `martial-arts-and-climbing` into separate `combat-sports` and `climbing` L2s, (b) split `swimming-and-rowing` into separate `swimming` and `rowing` L2s, (c) split `fixed-income-and-real-estate` into separate `fixed-income` and `real-estate-investing` L2s, and (d) elevate `science/physics` and `science/biology-and-neuroscience` to L1 siblings of `chemistry` and `earth-and-astronomy` for symmetric L1 depth.

### 5. Boundary Rubrics for Adjacent Cross-Branch Domains & Out-of-Scope Errands
- **General Reading vs. Structured Study:** Confirm preserving the existing `reading-and-research` vs. academic L1 boundary (e.g., `reading-and-research/history-and-biography` for leisure/general reading vs. `humanities/world-history` for structured study; `reading-and-research/philosophy-and-ethics` vs. `humanities/philosophy`; `reading-and-research/self-improvement-and-psychology` vs. `social-sciences/psychology`), enforced via explicit contrastive `excludes` in Phase 1.
- **Culinary / Gardening / Home Repair vs. Errands (`OMNI-93`):** Confirm that `physical/culinary-arts`, `mental/horticulture-and-agriculture`, and `mental/crafts-and-making/home-repair-and-restoration-craft` capture deliberate skill building while routine chores (dishes, laundry, lawn mowing, watering plants, grocery errands) remain OOD errands with zero points (`activity_catalog.yaml`).
- **Language Symmetry Depth:** This blueprint adds L3 skill nodes (`grammar`, `vocabulary`, `reading`, `listening`, `speaking`, script/writing) for 6 high-demand languages (`spanish`, `french`, `mandarin-chinese`, `korean`, `german`, `arabic`, matching existing `japanese`) while keeping 21 additional languages as L2 leaves until learner demand warrants L3 expansion.

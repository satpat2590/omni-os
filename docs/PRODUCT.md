# Omni OS and Atma: product requirements

This page specifies what the base does today. What Omni OS is, and how Atma and the domain subsystems fit together, is in [OMNI-OS.md](OMNI-OS.md).

Omni OS runs personal growth automations on hardware the user controls. Atma supplies the first domain and the first evidence that an automation matters to its owner. A successful first session starts with an activity the person wants to try and ends with a tree they can recognize and correct.

| User | Job | Acceptance |
|---|---|---|
| New local owner | Start from a clone and keep personal data local | One installer checks prerequisites, creates a private database cluster, migrates both databases and installs Atma.app and Omni.app. Restart preserves tasks. |
| Person trying an activity | Capture a task without inventing a taxonomy or assigning points | A title alone yields an owned task, a category and an attached tag. The stored decision identifies its source. Completion calculates points. |
| Person organizing their tree | Move a branch as their understanding changes | Reparenting preserves IDs, descendants and task links. A cycle or cross-category move is rejected. Refresh shows the revised ancestry. |
| Domain developer | Run a repeatable automation and change model providers | The owner adds a domain and registers an executable in Omni.app. A manual run writes a ledger row. A provider failure falls back to offline classification. |
| Operator | Test a common base before adopting it | Test Atma and core together under Omni Dev. Promote a reviewed public-base commit separately from private instance configuration. |

## Platform boundary

Core owns the job registry, runner and run ledger. Atma owns tasks, tags, evidence and points. They ship in one repository and version together. The runner invokes the domain's command and receives an exit status. Atma owns the interpretation of its data.

### Atma's three-pillar architecture

Atma is structured around three decoupled pillars so any person, organization, or group can swap its own taxonomy without coupling personal task history or governance rules to a single fixed tree:

1. **Dharma** — Personal task manager, routines, schedules, and completions (CLI: `atma dharma ...`, aliased with `atma task ...`). Decoupled from the Soul Tree so tasks, schedules, and completion history remain intact even when an organization or user swaps or reorganizes its Soul Tree.
2. **Soul Tree** — Unbounded hierarchical/graph taxonomy of subjects & skills, curation tooling (`atma tree` / `atma soul-tree`), and the classification & training pipeline (`atma-classify`, `atma-distill`, `atma-train`).
3. **Dokim** — Governance rules, verification, testing, and validated point awarding. Each completion records its channel, acting connection and credit state, and Dokim keeps evidence and an append-only ledger of verdicts (see the [data model](DATA-MODEL.md#completion-proof-dokim)). Opt-Out Exams are future work.

The installed registry starts with the Atma domain, a script harness and zero jobs. Atma.app owns task capture, history and the Soul Tree. Omni.app owns runtime state, startup preference, domain registration and automation controls. A user-authored Omni agent can be a registered command that calls a provider and uses the Atma API with an explicit token. The provider accepts messages and returns text. Atma validates suggestions before writing. Scripts that call paid APIs need their own usage accounting because the existing script adapter books zero cost. This sprint enables no paid jobs by default.

Existing optional Hermes, OpenCode and Pi adapters remain for earlier instances. External development tools work on branches using ordinary Git and tests. An external runtime can submit work through the same API contract under the owner's chosen scope. A managed fleet, credential distribution, automatic deployments and model training are future work.

## Task classification

At capture, Atma can immediately recognize a complete catalog activity when the title stands alone. “Practice Hiragana Alphabet” maps to Mental → Languages → Japanese → Hiragana and “Going to the Gym” maps to Physical → Movement. Extra wording or a description can change the goal. Free-form tasks enter the classification queue. An explicit category constrains both catalog and model decisions.

Omni.app owns classifier mode, optional growth context, the endpoint and the per-pass call budget. Atma owns the vocabulary and tag mutations. The default local NLP pass embeds the task and compares it with catalog activities and existing tree paths. A second model checks whether the proposed activity follows from what the person wrote. The classifier abstains when evidence is weak or competing branches score too closely. Optional current and ideal state have bounded influence among supported candidates. Local NLP records its method, models and entailment score in the task snapshot. That score measures agreement with a hypothesis, not observed user accuracy.

The static mode uses complete activities with no model inference. Hybrid mode escalates uncertain tasks. API mode sends queued free-form tasks directly to the selected provider. Each API request includes the title, description, catalog and up to 80 existing tag paths. Hybrid mode ranks existing tags by semantic similarity. Sharing growth context with an endpoint is opt-in. The provider can select an existing tag, propose a specific leaf or ask for context.

The per-user job runs at 03:00 local time while Omni is running and at login if due. It revisits old automatic catalog assignments, pending tasks and edited inputs. Manually linked tasks keep their associations. Provider errors leave the task eligible for retry. An explicit abstention shows **Needs context** in Atma and waits for an edit. Choose **Edit task** to clarify the title or describe the intended outcome. The next pass reconsiders the task. **Classify now** starts a pass immediately.

A move updates one parent ID after checking its ancestry. Postgres serializes governed moves and tag creation. Ancestor checks have cost proportional to tree depth. Descendants and completions retain their IDs. The next graph refresh rolls past points up the current ancestry. Historical reports by former ancestry would require a separate history model.

## Tasks, routines and errands

Dharma holds three kinds of entry. A **task** is growth done once: it links to the Soul Tree and earns points. A **routine** is growth on a schedule: it links to the tree and earns fixed points per check-in, so practice compounds. An **errand** keeps life running without growing the person ("wash the dishes", "return this outfit at the store"): Dharma tracks and completes it, but it never links to the tree and never earns points.

Kind has two independent axes. Growth or errand is about the activity, and Odin decides it at capture. One-off or routine is about the schedule: an explicit schedule, or one read from the title ("go to the gym 3 times a week", "meditate every morning", "lift on mondays and thursdays"). Words that name a due day or describe a thing ("call grandma on Sunday", "the nightly job") are not schedules. A recurring errand ("take the bins out every Tuesday") stays an errand.

There is one entry point. The owner types a task, Odin classifies it, and the owner can override with an explicit kind (`atma add-task --kind errand`, `--kind task`, `--schedule "3x a week"`). Odin files a task as an errand only when the Soul Tree classifier would not tag it with confidence, and the errand detector finds it much closer to errand prototypes than to the tree's own examples. Because the growth anchors come from the tree, adding a node for an activity pulls it back to growth. Vague, negated or question-like titles never become errands; they wait for context. A compound title is routed clause by clause, and growth wins: "get groceries and then cook dinner" is a cooking task. When the owner gives a root category or says it is a task, Odin never files it as an errand. Re-filing (`atma edit-task ID --kind errand`) teaches the detector immediately. `ATMA_ERRANDS=0` turns errand detection off.

## Routines and accountability

New tasks can include an outcome, an existing tag chosen by the owner and a structured schedule. A one-time activity uses the existing priority, quality and lateness formula. A structured routine earns a fixed 10 participation points per accepted check-in. Reporting an activity is a self-report.

Daily and every-N-day routines allow one completion within each calendar block anchored to the task's creation date. A flexible weekly routine allows one to seven distinct practice days in a Monday–Sunday week. The Mac captures the home time zone on creation and retains it on edit. Weekly targets apply as entered, including partial weeks. A schedule edit applies immediately; earlier check-ins in the new current period still count toward its quota. Historical entries keep their original schedule, point award, title and tag snapshot. Archiving stops future check-ins. Older free-text API schedules retain their legacy behavior until the owner explicitly converts them.

The Tasks view shows the active period's recorded days and target. History shows actual events, including events on active routines. The legacy 28-day SQL estimate does not model weekly quotas or revision history and should not be used for structured-routine adherence. See the [accountability architecture and mobile pilot](ATMA-ACCOUNTABILITY.md) for evidence, outcome measures and proposed integrations.

## First human test and release decision

In Omni Dev, create three activities in your own words, including an unfamiliar one. Record the expected branch before inspecting the result. Complete one activity, inspect the Soul Tree, move a tag through the domain interface and describe whether the result suggests another activity worth trying. Record time to first task, accepted classifications out of three, any surprise about points, and one next action. Capture observations and severity on the Omni development board (`omni board`, or `core/bin/omni-board`). Prioritize the backlog after the session.

Engineering acceptance uses a fresh macOS clone, isolated Postgres, API and renderer tests, and the local provider contract test. Human acceptance requires a recorded session. Provider quality, model costs, multi-user exposure, and installation on Linux remain unverified.

## Agent access in Omni

The optional [Atma Guiding Agent](../atma/guides/README.md) brings lesson planning, practice and exam offers to a user's chosen harness. It uses the same scoped Atma bridge as other agents, through MCP or the bundled REST client. The user keeps their agent's identity and preferences in their own profile. Atma also provides a deterministic Telegram adapter. A future Omni harness can assemble the user's selected domains, current goals and granted tools as context. An observer reads progress, a coach can also submit confirmed check-ins, and an organizer can manage tasks if granted that permission. The domain validates every command and computes the award.

Keep memory optional and scoped to the owner and purpose. A future memory adapter, potentially backed by Honcho, could recall preferences such as a preferred practice time. The owner should be able to inspect and erase those memories. A stored preference cannot grant permissions, confirm an activity or serve as evidence. The MCP and phone pilot run without a model or a memory service. See the [client setup and tool contract](../atma/mcp/README.md).

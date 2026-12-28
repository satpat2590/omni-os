# Omni OS and Atma: product requirements

This page specifies what the base does today. What Omni OS is, and how Atma and the domain subsystems fit together, is in [OMNI-OS.md](OMNI-OS.md).

Omni OS runs personal growth automations on hardware the user controls. Atma supplies the first domain and the first evidence that an automation matters to its owner. A successful first session starts with an activity the person wants to try and ends with a tree they can recognize and correct.

| User | Job | Acceptance |
|---|---|---|
| New local owner | Start from a clone and keep personal data local | One installer (`./install.sh` on macOS/Linux, `.\install.ps1` on Windows) checks prerequisites, creates a private database cluster, migrates both databases, starts the bridge (and builds Atma.app and Omni.app on macOS). Restart preserves tasks. |
| Person trying an activity | Capture a task without inventing a taxonomy or assigning points | A title alone yields an owned task. An uncertain match can stay pending without a tag. The stored decision identifies its source. Completion calculates points. |
| Person organizing their tree | Move a branch as their understanding changes | Reparenting preserves IDs, descendants and task links. A cycle or cross-category move is rejected. Refresh shows the revised ancestry. |
| Domain developer | Run a repeatable automation and change model providers | The owner adds a domain and registers an executable in Omni.app. A manual run writes a ledger row. A provider failure falls back to offline classification. |
| Operator | Test a common base before adopting it | Test Atma and core together under Omni Dev. Promote a reviewed public-base commit separately from private instance configuration. |

## Platform boundary

Core owns the job registry, runner and run ledger. Atma owns tasks, tags, evidence and points. They ship in one repository and version together. The runner invokes the domain's command and receives an exit status. Atma owns the interpretation of its data.

### Atma and the Soul Tree

[Atma has four keepers](ATMA-ARCHITECTURE.md). **Dharma** records tasks, routines,
errands and completions. **Odin** maps them to existing Soul Tree nodes or abstains.
**Gardener** reads Dharma for gaps and proposes reusable tree changes. **Dokim**
checks evidence and records verdicts. A [Guiding Agent](../atma/guides/README.md)
can teach and offer practice through a scoped connection.

The [three data pillars](DATA-MODEL.md) keep Dharma history and Dokim evidence
independent of the selected Soul Tree. Users can reorganize a tree without losing
their check-ins. Gardener's [release lane](GARDENER.md) tests Odin candidates
before a separate activation decision.

The installed registry starts with the Atma domain, a script harness and zero jobs. Atma.app owns task capture, history and the Soul Tree. Omni.app owns runtime state, startup preference, domain registration and automation controls. A user-authored Omni agent can be a registered command that calls a provider and uses the Atma API with an explicit token. The provider accepts messages and returns text. Atma validates suggestions before writing. Scripts that call paid APIs need their own usage accounting because the existing script adapter books zero cost. This sprint enables no paid jobs by default.

Existing optional Hermes, OpenCode and Pi adapters remain for earlier instances. External development tools work on branches using ordinary Git and tests. An external runtime can submit work through the same API contract under the owner's chosen scope. A managed fleet, credential distribution and automatic deployments are future work.

## How Odin classifies Dharma

At capture, Atma immediately recognizes a complete catalog activity when the title stands alone ("Practice Hiragana Alphabet" maps to Mental → Languages → Japanese → Hiragana; "Going to the Gym" maps to Physical → Movement). Free-form tasks run through Odin's configured router (`flat_fusion` by default): routes clearing the auto-tag confidence gate (`0.65`) link immediately, while lower-confidence or abstaining routes store up to three suggestions and enter the daily classification queue. An explicit root category constrains both catalog and router decisions.

In Omni Host, **Odin** settings control the classification mode, optional growth context, the endpoint and the per-pass call budget. Atma owns the vocabulary and tag mutations. The default `flat_fusion` scorer ranks every Soul Tree node in one flat pass combining local MiniLM ONNX embeddings (or hashed text features when ONNX is absent) with node descriptions, example similarity and keyword overlap, plus an optional loopback tie-breaker model for close calls. Odin abstains when evidence is weak or competing branches score too closely, recording its method, tree/model fingerprints and top candidate scores in `tasks.classification`.

`static` mode disables ONNX neural embeddings for the daily pass and uses catalog matching plus lexical/keyword scoring. `local` mode runs `flat_fusion` with local ONNX embeddings. `hybrid` (`Local NLP + API`) and `api` escalate unresolved free-form tasks to the configured OpenAI-compatible provider within the per-pass call budget, passing the title, description, catalog and up to 80 existing tag paths (plus growth context only when sharing is opted in). The provider can select a supplied catalog path or existing tag, or ask for context.

The per-user job runs at 03:00 local time while Omni is running and at login if due. It revisits old automatic catalog assignments, pending tasks and edited inputs. Manually linked tasks keep their associations. Provider errors leave the task eligible for retry. An explicit abstention shows **Needs context** in Atma and waits for an edit. Choose **Edit task** to clarify the title or describe the intended outcome. The next pass reconsiders the task. **Classify now** starts a pass immediately.

A move updates one parent ID after checking its ancestry. Postgres serializes governed moves and tag creation. Ancestor checks have cost proportional to tree depth. Descendants and completions retain their IDs. The next graph refresh rolls past points up the current ancestry. Historical reports by former ancestry would require a separate history model.

## Tasks, routines and errands

Dharma holds three kinds of entry. A **task** is growth done once: it links to the Soul Tree and earns points. A **routine** is growth on a schedule: it links to the tree and earns fixed points per check-in, so practice compounds. An **errand** keeps life running without growing the person ("wash the dishes", "return this outfit at the store"): Dharma tracks and completes it, but it never links to the tree and never earns points.

Kind has two independent axes. Growth or errand is about the activity, and the owner, catalog or Odin can determine it at capture. One-off or routine is about the schedule: an explicit schedule, or one read from the title ("go to the gym 3 times a week", "meditate every morning", "lift on mondays and thursdays"). Words that name a due day or describe a thing ("call grandma on Sunday", "the nightly job") are not schedules. A recurring errand ("take the bins out every Tuesday") stays an errand.

There is one entry point. The owner types a task, Odin classifies it, and the owner can override with an explicit kind (`atma add-task --kind errand`, `--kind task`, `--schedule "3x a week"`). Odin files a task as an errand only when its growth backend would not tag it with confidence, and the errand detector finds it much closer to errand prototypes than to the tree's own examples. Because the growth anchors come from the tree, adding a node for an activity pulls it back to growth. Vague, negated or question-like titles never become errands; they wait for context. A compound title is routed clause by clause, and growth wins: "get groceries and then cook dinner" is a cooking task. When the owner gives a root category or says it is a task, Odin never files it as an errand. Re-filing (`atma edit-task ID --kind errand`) teaches the detector immediately. `ATMA_ERRANDS=0` turns errand detection off.

## Routines and accountability

New tasks can include an outcome, an existing tag chosen by the owner and a structured schedule. Growth completions use `utils/points.py`: `10 × path level × routine streak` (path level scales up to `2.8×` with cumulative practice days on that L2 Soul Tree branch; routine streak adds `+10%` per kept week up to `2.0×` and steps back one step on a missed week; one-off tasks apply a `0.8×`–`1.2×` quality factor and earn `0.5×` when late; errands earn `0`). Reporting an activity is a self-report unless corroborated by Dokim.

Daily and every-N-day routines allow one completion within each calendar block anchored to the task's creation date. A flexible weekly routine allows one to seven distinct practice days in a Monday–Sunday week. The Mac captures the home time zone on creation and retains it on edit. Weekly targets apply as entered, including partial weeks. A schedule edit applies immediately; earlier check-ins in the new current period still count toward its quota. Historical entries keep their original schedule, point award, title and tag snapshot. Archiving stops future check-ins. Older free-text API schedules retain their legacy behavior until the owner explicitly converts them.

The Tasks view shows the active period's recorded days and target. History shows actual events, including events on active routines. The legacy 28-day SQL estimate does not model weekly quotas or revision history and should not be used for structured-routine adherence. See the [accountability architecture and mobile pilot](ATMA-ACCOUNTABILITY.md) for evidence, outcome measures and proposed integrations.

## First human test and release decision

In Omni Dev, create three activities in your own words, including an unfamiliar one. Record the expected branch before inspecting the result. Complete one activity, inspect the Soul Tree, move a tag through the domain interface and describe whether the result suggests another activity worth trying. Record time to first task, accepted classifications out of three, any surprise about points, and one next action. Capture observations and severity on the Omni development board (`omni board`, or `core/bin/omni-board`). Prioritize the backlog after the session.

Engineering acceptance uses a fresh clone, isolated Postgres, API, web and renderer tests, and the local provider contract test (Ubuntu runs in CI alongside cross-platform desktop packaging for macOS, Windows and Linux). Human acceptance requires a recorded session. Provider quality, model costs and multi-user exposure remain unverified.

## Atma Compass and optional goals

**Atma Compass** helps you explore what to learn or practice next without taking away your agency:

- **Zero-goal exploration is first-class.** Start from nodes you already have points in, or click any node in the tree, to see three plain-reason lanes: **Progression** (next steps unlocked from what you practice), **Subspace & Siblings** (adjacent skills in the same area), and **Cross-Domain Sparks** (similar ideas in other roots and branches).
- **Goals orient without caging.** You can optionally pin goals in Dharma and anchor them to tree nodes using the UI's **local MiniLM node-picker** or manual tree browsing. Goals add a **Toward Your Goals** bridge lane and subtle focus indicators, never hiding the rest of the tree.
- **No auto-created tasks.** Compass never writes to Dharma on its own. When you use an external [Guiding Agent](../atma/guides/README.md) on your own harness over MCP or REST, it reads your Compass orientation and Goals to suggest practice, which still requires your confirmation before entering Dharma.

## Agent access in Omni

The optional [Atma Guiding Agent](../atma/guides/README.md) brings lesson planning, practice and exam offers to a user's chosen harness. It uses the same scoped Atma bridge as other agents, through MCP or the bundled REST client. The user keeps their agent's identity and preferences in their own profile. Atma also provides a deterministic Telegram adapter. A future Omni harness can assemble the user's selected domains, current goals and granted tools as context. An observer reads progress, a coach can also submit confirmed check-ins, and an organizer can manage tasks if granted that permission. The domain validates every command and computes the award.

Keep memory optional and scoped to the owner and purpose. A future memory adapter, potentially backed by Honcho, could recall preferences such as a preferred practice time. The owner should be able to inspect and erase those memories. A stored preference cannot grant permissions, confirm an activity or serve as evidence. The MCP and phone pilot run without a model or a memory service. See the [client setup and tool contract](../atma/mcp/README.md).

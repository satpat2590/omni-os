# What Omni OS is

Omni OS is a self-hostable platform for personal growth. It combines **Atma**, which turns what a person does into growth they can see, with the subsystems that run **domains**: workspaces that automate parts of a person's life. A domain exists to grow part of the person's Soul Tree. This page explains how the pieces fit and what is still to build. [PRODUCT.md](PRODUCT.md) specifies what the base does today, and [DATA-MODEL.md](DATA-MODEL.md) gives its records.

## Atma: color your soul

Atma lets a person "color their soul" while living life as normal. They enter what they intend to do, and Atma maps each task onto their **Soul Tree**: a hierarchy of subjects and skills under four roots, Physical, Mental, Social and Financial. Completing a task earns points on the node it is tagged to, and those points roll up through the node's ancestors. Take "Play Für Elise on the piano", tagged Mental → Music → Piano. Completing it adds points to Piano, and those points count toward Music and Mental too.

Points make progress visible and make it rewarding to keep going. Over time the distribution of points across the tree shows what a person has worked on and how much: that is the **color of their soul**.

Atma has three pillars, and Odin is the name for its classifiers:

| Part | Role | Where |
|---|---|---|
| **Dharma** | Tasks, routines and errands, with their schedules and completions. Errands are tracked but never color the soul. | `atma/api` (`tasks`, `task_completions`), `atma/cli.py` |
| **Soul Tree** | The tree of subjects and skills, with the tools to curate it. It can be swapped without touching task history. | `atma/soul_tree/` |
| **Odin** | The classifiers that map a task onto the Soul Tree, from offline NLP to distilled decision models. Part of the Soul Tree pillar. | `atma/api/utils/classifiers/`, `scripts/atma-classify` |
| **Dokim** | Verification: evidence and verdicts that let points be trusted. | `atma/api/utils/governance.py`, `utils/dokim.py` |

Atma runs on its own, through its CLI, apps and MCP bridge. It is also the built-in domain of Omni OS.

## Domains: automate what grows you

A **domain** is a workspace a person creates to automate something that grows part of their Soul Tree. For example, someone who devotes their tree's growth to cellular automata research could have a domain that compiles their research material and pulls in relevant sources from the internet to support their own research and brainstorming.

The platform subsystems under `core/` run domains:

- The **registry** binds each domain's jobs to an agent harness or script.
- The **runner** executes the jobs.
- The **run ledger** records what every run did and what it cost.

Domains read and write the person's Atma through the same governed interfaces as everything else. External AI agents get scoped, revocable access to Atma through **MCP and API connectors** (`atma/mcp/`, `scripts/atma_agent.py grant`).

## Where it runs

Omni OS runs on hardware the person controls: their own computer, a spare machine that stays on, or a containerized compute pool in the cloud. Domains that automate continuously need always-on compute. Everything in this repository can be cloned and run without depending on an outside service.

## Built today and still to build

| Piece | On `main` | Still to build |
|---|---|---|
| Dharma | Tasks, routines and errands; the Mac app, `atma` CLI, and the MCP and REST bridge with scoped, revocable grants; an installable web app (`web/`) | Native desktop and mobile shells for the web app in `web/` (OMNI-117) |
| Soul Tree and Odin | A versioned YAML tree under four roots, synced into each installation's database; curation and audit tooling; local classifiers and an optional distilled decision model on the same machine | — |
| Dokim | Completion attribution, an evidence store and an append-only assessment ledger (migrations 009–011) | Evidence ingestion, graders, and credit derived from verdicts |
| Domains | The core registry, runner and run ledger; domains and automations in Omni.app; the development board | Containerized and cloud installs (Linux is unverified) |

## Principles for changes

1. **Everything stays self-hostable.** No feature may depend on a service outside the person's installation. Machine-specific values are configuration, as `AGENTS.md` requires.
2. **Keep Dharma separable from the Soul Tree and Odin.** Task history must survive a tree being swapped or reorganized, and classification must stay replaceable.
3. **Let people keep their tasks private.** Classification can always run locally. Sending task text to a remote model is the owner's opt-in.
4. **Make points trustworthy.** Dokim exists so that points can rest on evidence, not only on self-reports.
5. **Don't use the techniques Omni OS exists to counter.** No infinite feeds, engagement bait or pressure loops. Reminders and prompts are the person's choice, as the [accountability architecture](ATMA-ACCOUNTABILITY.md) already requires.

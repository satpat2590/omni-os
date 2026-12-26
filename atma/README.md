# Atma

Atma is the growth core of Omni OS. You live as usual and enter what you do. Atma maps each task onto your Soul Tree, and completed tasks earn points that roll up the tree, coloring your soul. It runs on its own and as the built-in domain of Omni OS (see [what Omni OS is](../docs/OMNI-OS.md)). It is organized around three decoupled pillars:

- **Dharma** — Personal task manager, routines, schedules, and completions (`atma dharma ...` / `atma task ...`), decoupled from the Soul Tree so any person, organization, or group can swap its own taxonomy without losing task history.
- **Soul Tree** — Unbounded hierarchical/graph taxonomy of subjects & skills (`atma/soul_tree/omni_soul_tree.yaml` indexing per-L1 shards under `atma/soul_tree/tree/`), curation tooling (`atma tree` / `atma soul-tree`), and the swappable classification & training pipeline (`api/utils/classifiers/`, `scripts/atma-classify`, `scripts/atma-distill`, `scripts/atma-train`, `scripts/atma-prototype-refresh`).
- **Dokim** — Governance rules, verification, testing, and validated point awarding. It stores versioned evidence for completions and an append-only ledger of verdicts on them (see [the data model](../docs/DATA-MODEL.md#completion-proof-dokim) and [Dokim architecture](../docs/DOKIM-ARCHITECTURE.md)). [Level exams](exams/README.md) test how good you are at a language or subject (such as Japanese, Hindi, CFA Level I, or Music Theory) and confirm study, while [Dokim mastery](../docs/DOKIM-MASTERY.md) tracks durable item recall, timed mastery quizzes, and opt-out placement.

It ships with a **CLI-first backend** (`atma/bin/atma`), an MCP and REST bridge (`mcp/`), an installable web PWA and cross-platform Omni Desktop app (`../web/` for macOS, Windows, and Linux), and a local macOS application (`../mac/`).

## CLI quickstart

```bash
atma/bin/atma install-cli          # install `atma` onto ~/.local/bin
atma migrate                       # apply pending Atma SQL migrations
atma dharma list                   # list Dharma tasks (alias for `atma task list`)
atma dharma add "Practice piano"   # create a Dharma task (or `atma add-task` for interactive menu)
atma complete-task                 # interactive picker (or `atma dharma complete <id>`)
atma tree show                     # inspect the Soul Tree (alias: `atma soul-tree`)
atma tree validate                 # validate Soul Tree YAML
atma tree sync                     # sync Soul Tree nodes into public.tags
scripts/atma-classify eval         # evaluate hierarchical root -> leaf classification
scripts/atma-classify eval --benchmark real   # the same on real task phrasing
```

## Atma Guiding Agent

An agent you already use, set up to teach from your Atma record and offer exams. It works with any harness, under whatever name you give it. See [Atma Guiding Agent](guides/README.md).

## Classification

No model is required: see [tagging tasks with or without a model](../docs/ATMA-CLASSIFIERS.md) for every option, from Dharma only to a fine-tuned model.

A new task is tagged in this order: the activity catalog, then the Soul Tree classifier. The
catalog (`atma/soul_tree/activity_catalog.yaml`, shipped with the Soul Tree, or a Soul Tree Pack's
`catalog_file`) pre-tags everyday activities ("leg day", "run 5k", "read 20 pages", "meditate 10
min") onto tree nodes. A bare title that equals an entry or one of its aliases, or has the same
content words once filler and numbers are dropped, is tagged with confidence 1.0 and
`source: catalog`, with no model; a catalog errand ("do the dishes") is filed as an errand.
Questions, negations and titles with a description go to the classifier. `atma soul-tree validate`
fails when a catalog entry points at a node the tree doesn't have. A
route at or above the auto-tag confidence links its tags, and a task can carry tags in two roots
(a skill and a venture, say). A weaker route is stored on the task as a `suggestion` and the task
stays `pending` for the daily pass (03:00, or **Classify now**), which also picks up tasks captured
without any classification. A category you choose is a constraint: a route into another root is
only a suggestion. Choosing a tag yourself, or changing the category, records a row in
`classification_feedback`, the labels the classifier is evaluated and distilled on.

| Setting | Default | Meaning |
|---|---|---|
| `ATMA_CLASSIFIER` | `hierarchical` | `catalog` turns Soul Tree routing off: only activity catalog hits are tagged, with no model loaded. |
| `ATMA_ACTIVITY_CATALOG` | unset | Catalog file to use; `""` turns the catalog off. Unset: the pack's catalog, else `activity_catalog.yaml` beside the Soul Tree YAML. |
| `ATMA_DOKIM_GROUPS` | unset | Dokim groups file to use; `""` turns them off. Unset: the pack's `dokim_file`, else `dokim_groups.yaml` beside the Soul Tree YAML. |
| `ATMA_CLASSIFIER_BACKEND` | `flat_fusion` | `flat_fusion`, `onnx_flat`, `modern_discriminative`, or `local` (offline), `decision`, `llm`, `hosted`, or `module:Class`. Remote backends fall back to `local`. |
| `ATMA_CLASSIFIER_NLP_DIR` | unset | ONNX encoder directory for the offline backends. Without it they match words only. |
| `ATMA_DECIDER_URL` / `ATMA_DECIDER_MODEL` | unset | Optional loopback OpenAI-compatible tie-breaker server and model for `flat_fusion` close calls. |
| `ATMA_ERRANDS` | `1` | `0` disables automatic errand detection at capture and in the daily pass. |
| `ATMA_AUTOTAG_MIN_CONFIDENCE` | `0.65` | Link tags at or above this confidence; below it, keep a suggestion. Unset, a calibration's fitted gate applies. |
| `ATMA_CLASSIFIER_CALIBRATION` | unset | Calibration JSON from `atma-classify calibrate`. Remaps the backend's confidence to how often it is right on real tasks. |
| `ATMA_CLASSIFIER_MULTI_ROOT` | `1` | `0` limits a task to one tag. |
| `ATMA_LEGACY_AUTOTAG` | unset | `1` restores the background LLM tagger for category-only API captures. It can invent tags. |

### Distilling a local decision model

The `decision` backend asks one bounded-choice question per tree level. A small model can be
trained to answer those questions from three sources: your corrections (`atma task feedback
--json`), reviewed cases in the benchmark format, and cases a strong teacher model writes for each
node (`scripts/atma-distill teacher-prompts`). `scripts/atma-distill build` turns them into one
row per level, `{state, questions, gold}`, by walking the real classifier with the gold answers,
so training requests are identical to inference requests. Pass `--exclude` with the evaluation
benchmark so it keeps measuring unseen phrasing.

Serve the trained model on this machine and point the backend at it:

| Setting | Meaning |
|---|---|
| `ATMA_JEV_LOCAL_URL` | Loopback URL of a Jev-compatible decision server, e.g. `http://127.0.0.1:8426`. When set, it is the only provider: task text is never sent elsewhere. |
| `ATMA_JEV_LOCAL_MODEL` | Model name to request (default `laya-atma`). |

Promote it only when `scripts/atma-classify eval --benchmark real --backend decision` beats the
`local` backend on exact path and wrong-answer rate.

A model distilled from teacher-written tasks is overconfident on how you actually phrase tasks, so
calibrate it on real labeled cases before trusting the auto-tag gate:

    scripts/atma-classify calibrate --backend decision --multi-root --model laya-atma --out calibration.json

The fit is a monotone two-parameter (Platt) map, so it never changes which tag wins. It applies
only to results the model itself produced; a fallback to `local`, or a catalog match, keeps its own
confidence. The report is cross-validated, each case remapped by a fit that never saw it, and the
file records the lowest gate whose held-out precision reaches `--target-precision` (default 0.93)
on at least a tenth of the answered cases, or none if no gate does.
Set `ATMA_CLASSIFIER_CALIBRATION` to the file and leave `ATMA_AUTOTAG_MIN_CONFIDENCE` unset to use
that gate. Refit after every retrain: a calibration belongs to one model.

## Native app & routines

Choose **New task** to set the activity, outcome, tag and schedule together. Automatic tagging considers the activity and outcome. Choosing a tree path yourself takes precedence over classification. In **Edit task**, keep the current tags, select a replacement or switch back to automatic classification.

For a daily gym goal choose **Daily**. For gym every third day choose three. For three flexible gym days choose **Days per week** and three. The task list shows the current count and target. See [Points](#points) for what a check-in earns. Once today's check-in or the period target is recorded, the check-in control is disabled. **History** retains each recorded completion and optional note after edits or archival. **Soul Tree** uses the current tree for rollups.

## Points

A check-in earns **10 × path level × streak**, rounded, and at least 1.

| Part | How it grows |
|---|---|
| Path level | A path is a skill: the second level of the Soul Tree, such as Languages → Japanese, with everything under it. Level 2 takes 5 days of practice, level 3 takes 15, level 4 takes 30, up to level 10 at 225. Each level adds 20%. Levels never drop. A task on a broad area only, such as Movement, stays at level 1. |
| Streak | Each week you keep a routine adds 10%, up to double. A missed week takes one step back. A weekly routine is kept by meeting its target, a daily one by checking in on 6 of 7 days. |
| Quality | One-off tasks only: 4 or 5 adds 20%; 1 or 2 takes 20% off. A routine pays for showing up. |
| Late | A task finished after its due date earns half. |

Errands earn nothing. The award and its parts are stored with the check-in (`check_in.award`) and never
recalculated. Whether the points are verified is Dokim's decision. The numbers live in
`api/utils/points.py`.

## Structure

* `soul_tree/` — version-controlled Soul Tree index YAML (`omni_soul_tree.yaml`), per-L1 branch shards (`tree/<root>/<l1>.yaml`), and pure schema/validation/diff/sync/affinity operations (`schema.py`, `affinity.py`), kept separate from user tasks so Soul Trees are swappable and PR-editable (see `.agents/skills/atma-soul-tree/SKILL.md`).
* `cli.py` & `bin/atma` — CLI-first Dharma, Dokim, mastery, plugin, migration, and Soul Tree interface (interactive terminal menus for humans, `--json` for agents and dashboards).
* `api/` — domain logic, append-only SQL migrations (`000`–`033`; see `api/migrations/README.md`), governed classification, swappable Odin classifiers (`api/utils/classifiers/`), Dokim rules/exams/mastery, routines, and legacy FastAPI adapter.
* `mcp/` — scoped local MCP and REST bridge (including OAuth 2.1, WebAuthn passkeys, exams/mastery routes, and `/api/host/*` gateway) and Telegram phone pilot. See [Atma MCP setup](mcp/README.md) and [Omni's data model](../docs/DATA-MODEL.md).

## Dharma calendar

Open **Dharma → Day** or **Week**. Select the plus beside a date to plan an item. A date
without a time stays on that day in every time zone. A due time represents a local deadline.
The List view retains unscheduled items. Errands can repeat and still earn no points.

For seven gym visits, select Routine, choose **Every day or every few days**, leave the interval
at 1 and set Monday through Sunday as the inclusive start and end. For three visits at any
point during the week, choose **Weekly target** and enter 3. The calendar shows one flexible
goal with that week's progress. Seven days per week appears on every day. Check-ins use the
existing Dharma completion flow. A calendar event cannot award points.

The bridge exposes `GET /api/calendar?start=2027-01-04&days=7&timezone=UTC` (MCP:
`atma_calendar`) to connections with read access. The range starts on the requested date and covers 1–42 days. Timed deadlines
use the requested IANA zone. Routines stay on their home dates. Weekly goals have
`weekly=true` and use Monday as the week key. The schedule uses current rules, including
inclusive `starts_on` and `ends_on`, and completion records. Use History for past activity
after changing or archiving a routine. Legacy recurrence without a structured rule shows
its stored next deadline. The task bridge accepts `scheduled_on` for a date or `due_date`
for a timestamp with offset. To switch between them, clear the old field with null.

### Subscribe from Apple Calendar, Google, Outlook or another app

In **Settings → Your Dharma in other calendars**, name the app and create a link. Subscribe to that
link in the app. The bridge shows the link once. It opens only this feed, never the rest of the API
or MCP. Revoke it under Connected Guides & Devices.

The feed covers six whole weeks from last Monday, with the same titles and progress as the calendar.
Untimed items are all-day events, and a flexible weekly goal spans its week. Each app decides when
to refresh: Apple Calendar lets you choose, and Google can take several hours. Google and Outlook on
the web fetch the link from their own servers, so they need a bridge with a public HTTPS address.

`GET /api/calendar.ics?key=…` serves the feed and `POST /api/calendar/feeds` (owner-only) creates one.
The bridge's own access log hides the key. A reverse proxy in front of it may log the full link.

### Optional Google Calendar publication

Use this instead of a feed when Google should update within minutes.


The host can publish the same dated items to one or more writable calendars. No connection is
required for Dharma itself. Use a dedicated private calendar. Anyone who can read the target
can see titles, dates, times and completion marks. Task notes, evidence and tags stay
local. Untimed items are all-day events marked free. A flexible weekly goal is one all-day event
across its week, titled with progress such as `(1/3 this week)`. Timed deadlines appear
as 15-minute markers marked free.

Enable the Calendar API in a Google Cloud project. Use Google's
[OAuth authorization flow with offline access](https://developers.google.com/identity/protocols/oauth2/web-server#offline)
to obtain a refresh token with the `https://www.googleapis.com/auth/calendar.events` scope.
Set the following in the host's private `~/.config/omni/*.env` file, loaded through `omni-svc`.

| Variable | Value |
| --- | --- |
| `ATMA_CALENDAR_SOURCE` | A stable unique identifier for this installation and owner, such as a fresh UUID. Keep it unchanged. |
| `ATMA_CALENDAR_TIMEZONE` | IANA calendar zone, for example `UTC` |
| `ATMA_GOOGLE_CALENDARS` | Comma-separated writable calendar IDs for the authorized account |
| `ATMA_GOOGLE_CLIENT_ID`, `ATMA_GOOGLE_CLIENT_SECRET`, `ATMA_GOOGLE_REFRESH_TOKEN` | OAuth client and grant from that project |

With the usual Atma database settings, run from the repository root using the Atma interpreter.

```sh
core/bin/omni-svc atma/api/.venv/bin/python atma/api/scripts/calendar_sync.py --watch
```

Omit `--watch` for one pass. Run a single publisher per source. It refreshes every five minutes,
including after a failed pass. Each pass reconciles six whole weeks, starting last Monday. It lists only events carrying this source's private property, matches each by task
and local date, updates changed entries and removes obsolete managed entries in the window.
Edits made downstream can be overwritten. Stopping the process or removing a destination leaves
existing events in place. To add another writable provider, implement the `Calendar.reconcile`
interface in `api/utils/calendar_sync.py` and pass it to `publish`. Keep credentials on the host.

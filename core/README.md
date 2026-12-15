# Omni core

The part of Omni that stays the same whichever agent harness is in fashion: a registry of jobs, a
runner that dispatches each job to its harness, and a ledger of what every run did and cost.

```
launchd / you  ──▶  omni run JOB  ──▶  registry  ──▶  adapter  ──▶  script | Hermes | OpenCode | Pi
                                          │                                │
                                     budget check                    ledger (Postgres)
```

## Commands

Install with `uv venv --python 3.12 && uv pip install -e ".[dev]"`, then run `.venv/bin/omni`
through `bin/omni-svc`, so it has `OMNI_DATABASE_URL` and the job's secrets.

| Command | What it does |
|---|---|
| `omni list` | Every job with its harness, model and monthly cap. |
| `omni check` | Validates the registry, harness binaries, workdirs, launchd plists, global rules and the ledger; exits 1 on any problem. |
| `omni status` | Every service (launchd state and port) and how each job is fired; exits 1 if a service is down. |
| `omni plan [NAME]` | Each plan's stages and what every job in them last did. |
| `omni run JOB [--dry-run]` | Runs one job; the exit code is the job's own (64 refused, 124 timeout, 75 ledger down). |
| `omni spend --days N` | Runs, failures, unknown-cost runs and spend per job. |
| `omni launchd diff\|apply [JOB...]` | Shows or writes the launchd plists the registry implies (`apply` uses `sudo`). |
| `omni diagram [--write]` | Mermaid for the system and every plan. |
| `omni migrate` | Creates or updates the ledger tables. |
| `omni deploy [--force]` | Rebuilds `web/dist` when `web/` sources or the lockfile changed. Same as `./install.sh update`. Exits non-zero if the build fails and leaves the previous bundle in place. |
| `omni board ...` | The one development board for this repository: `list`, `show`, `add`, `claim`, `move`, `release`, `comment`, `link`, `edit`, `depend`, `graph`, `next`, `doctor`, and the owner's `migrate`, `grant`, `revoke`. Writes need `OMNI_AGENT`. The connection is `OMNI_BOARD_URL` only. The owner's commands use `OMNI_BOARD_OWNER_URL` when that role is different. `bin/omni-board` loads the settings. |

## One board for this repository

Every checkout, worktree, and instance talks to the same board or it stops. There is no fallback to `OMNI_DATABASE_URL` or to an instance database.

- `config/board.yaml` is committed. It names this repository (`repo`) and the board (`board_id`). It does not contain a connection string.
- `OMNI_BOARD_URL` is the connection string. It stays in the environment (`core/bin/omni-svc` loads it). Prod and UAT set the same URL, the shared board's database.
- `OMNI_BOARD_OWNER_URL`, when set, is the owner role's connection to that same database. It is how `migrate`, `grant`, and `revoke` change the schema. It is not a second board.
- On connect, the client reads `board.identity`. The row must match `config/board.yaml`. A missing row is `board not configured`. A different repo or board id is `board identity mismatch` and the command refuses. `omni board migrate`, run once by the owner against the shared database, inserts the row from the committed file. Do not run migrate against an instance database: that would stamp a second database with this repository's identity.
- Claims, moves, releases, edits, links, and dispatch delegation update a card only when its `version` (and the expected status or holder) still match. A concurrent writer gets `board conflict: OMNI-<id> changed; retry`, reads the card again, and retries. Comments are append-only. Card ids come from the `board.cards` sequence, so parallel creates do not share an id.

The run ledger (`OMNI_DATABASE_URL`) and readiness probes are not the board. They do not resolve a board URL.

## The registry

`registry.yaml` is this machine's registry. Without one, core uses `registry.example.yaml`, the
base: the platform and Atma. Each job has a `domain`, a `harness`, and either a `command` (script
jobs) or a `prompt`/`prompt_file` (agent jobs). Optional fields are `model`, `profile`, `agent`,
`tools`, `timeout_s`, `monthly_usd`, `enabled`, `rules`, `schedule`, `launchd`, `log` and `workdir`.
Unknown keys are errors.

`services` lists the long-running processes launchd keeps alive; `omni status` watches them, and
the runner never starts them. `plans` group jobs into stages for `omni plan` and the system page.

## What the runner guarantees

- Every run, and every refusal, leaves a row in the ledger.
- A job is refused, with the reason recorded, when it is disabled, its harness isn't installed, its
  workdir is missing, or its `monthly_usd` cap is reached. A cap also refuses a job when earlier
  runs this month have unknown cost, so an unpriced harness can't spend without limit.
- Agent prompts are prefixed with `rules/GLOBAL.md`, or `rules/GLOBAL.example.md` in base: the
  rules every agent on the machine follows.
- `bin/omni-job` is what launchd runs. If Omni itself cannot start, it runs a script job's own
  command directly, so a broken platform never stops a feed. Agent jobs have no such fallback.
- `omni launchd apply` never rewrites a plist that runs as another user. On a machine with two
  Omni installs (the production forgery and the owner's personal test instance), give each
  registry its own labels.

## Tests

```bash
.venv/bin/python -m pytest -q
```

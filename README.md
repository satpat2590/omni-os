# Omni OS

Omni OS is a self-hostable platform for personal growth. It combines two things:

- **Atma**, which lets you "color your soul". Enter what you do, and Atma maps each task onto a Soul Tree of subjects and skills, so completed tasks earn points that roll up the tree.
- The subsystems that run **domains**: workspaces that automate parts of your life to help that tree grow.

[docs/OMNI-OS.md](docs/OMNI-OS.md) explains how the pieces fit and what is still to build.

Today Omni OS installs on a Mac. A fresh installation has one domain, Atma, and an empty automation registry. Your tasks, tags, completions and settings belong to your local installation.

## Install on macOS

Use a regular Mac account with Xcode Command Line Tools, uv and PostgreSQL 16 or later. Keep the checkout where you install it. Run `./install.sh check` for prerequisites and `./install.sh` to install. The installer builds two native applications in your user Applications folder and provisions a private PostgreSQL cluster inside the checkout's ignored `.omni-local` directory. The apps use that installation's code and data. After moving a checkout, rerun the installer from its new location.

### Build a release, or uninstall

`./install.sh build` packages the committed tree into `dist/omni-os-<version>.tar.gz` and `.zip`, with the Atma app in `web/` prebuilt and stamped with that commit's git SHA (Node 22+ is needed for that step only; `--skip-web` leaves it out) and a `SHA256SUMS` file beside them. Each bundle lists every file's checksum in its `MANIFEST.json`, and two builds of one commit are identical. Unpack a bundle where it will stay and run `./install.sh` inside it.

After `git pull` on an existing checkout, rebuild the app the bridge serves:

```bash
./install.sh update
```

`omni deploy` does the same rebuild. It runs when `web/` sources or `web/package-lock.json` changed since the SHA in `web/dist/index.html`, and it exits non-zero if the build fails instead of leaving a stale bundle as the result of a finished update. First-time `./install.sh` does not build the app.

`./install.sh uninstall` removes what this checkout installed: the daily schedule, the apps built from it, the `atma` command when it points here, and the runtimes and models in `.omni-local`. It stops the database but keeps it and your settings, so installing again picks them up. `--purge` also deletes them, after backing up each database (`pg_dump`) and the settings to a new folder in your home folder (`--backup-dir` to choose). `--dry-run` lists the steps without doing them. The checkout itself is never deleted.

Open **Atma** and choose **New task**. Enter the activity and optionally describe your intended outcome. Leave tagging automatic or select an existing tree path. Choose a one-time task, an interval in days (1 means daily), or a target number of days per week. **Check in** records a routine completion and an optional note. **History** includes check-ins for active routines. **Soul Tree** shows the current tag hierarchy.

Open **Omni** to start or stop the platform, choose whether opening Atma starts it, and configure domains and automations. An automation runs an executable you choose under your own account. Use **Run** to start it on demand. Its status comes from the Omni run ledger. Closing a window leaves the platform available. **Stop Omni** shuts down this installation's database.

## Atma classification

Open **Omni → Atma classification** to choose how the daily pass handles free-form tasks. Recognized whole activity titles still work immediately in every mode.

| Mode | What happens | API cost |
|---|---|---|
| Static activities | Recognizes complete catalog activities and leaves other tasks pending. Runs without a model. | None |
| Local NLP (default) | Retrieves similar activities and checks whether the task supports a proposed tag. Uncertain tasks wait for context. | None |
| Local NLP + API | Sends unresolved tasks to the selected model after the local check. | Up to the configured calls per pass |
| API for all free-form tasks | Sends each queued free-form task to the selected model, subject to the same limit. | Depends on provider and model |

The installer downloads about 120 MB of checksum-verified English NLP model files once. Local inference then works offline. For a model-free installation use `./install.sh install --static-only`. You can download the models later in Omni.

Optional **Current situation** and **What do you want to work toward?** settings help rank close matches. These fields stay on the Mac unless you enable sharing with your chosen endpoint. Changing the endpoint clears that permission and the previous API key. Enter an OpenAI-compatible base URL, model ID and optional API key for the API modes. The key is stored in the installing account’s private, mode-600 settings file.

Choose **Classify now** for an immediate pass. The scheduled pass runs at 3 AM local time and checks at login. In Atma, **Needs context** means the classifier abstained. Choose **Edit task**, clarify the intended outcome, then run another pass.

As you type a new task, Atma suggests Soul Tree tags with their confidence. A suggestion below the automatic-tagging threshold is shown, not applied: pick it to confirm it, choose any tag with **Choose…**, or leave **Automatic** for the daily pass. A pending task in the list shows its suggestion with **Accept**. Confirmed suggestions are recorded as classification feedback.

## CLI-first Atma & Soul Tree

Atma's backend is runnable directly from the CLI (for both humans and agents) alongside the native Mac apps. Install the `atma` command onto your `PATH` from any checkout:

```bash
atma/bin/atma install-cli          # symlinks ~/.local/bin/atma -> atma/bin/atma
atma migrate                       # apply pending Atma database migrations
atma add-task                      # opens an interactive menu (title, outcome, category, priority)
atma add-task "Practice katakana" --priority 2 --json
atma list-tasks
atma complete-task                 # interactive picker, or pass a task ID
```

Atma's tag hierarchy is the **Soul Tree**, maintained declaratively in [`atma/soul_tree/omni_soul_tree.yaml`](atma/soul_tree/omni_soul_tree.yaml) separately from your tasks so trees and classifiers can be swapped without touching task history:

```bash
atma tree show                     # view the Soul Tree hierarchy
atma tree validate                 # verify schema, roots, slugs, and acyclicity
atma tree sync                     # idempotently sync Soul Tree nodes into public.tags
scripts/atma-classify eval         # benchmark the swappable hierarchical classifier
scripts/atma-classify classify --title "Draft a short essay on measurement error" --json
```

## Development

- Atma API: `atma/api`. Soul Tree: `atma/soul_tree`. CLI: `atma/cli.py` (`atma/bin/atma`). Classifier: `atma/api/utils/classifiers`.
- SwiftUI apps: `mac/`, through `scripts/desktop.py`. Routine Mac use needs no HTTP listener.
- Core: script runner, run ledger, board graph (`core/omni_core/board_graph.py`), dispatch (`core/omni_core/dispatch.py`).
- Hooks and review gate: `scripts/install_hooks.py`, `scripts/review_gate.py`, `omni-sdlc/`.
- An instance owner can add registries, harnesses, and other domains. Those stay off base `main`.
- Roles and the card loop: [`AGENTS.md`](AGENTS.md). Checkout and test sketch: [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).
- What Omni OS is, product and data model: [`docs/OMNI-OS.md`](docs/OMNI-OS.md), [`docs/PRODUCT.md`](docs/PRODUCT.md), [`docs/DATA-MODEL.md`](docs/DATA-MODEL.md).
- After install, `./install.sh test`. Rebuild the app after Swift changes. Locally compiled macOS alpha. A distribution license is not selected yet.

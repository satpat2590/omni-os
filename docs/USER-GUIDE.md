# Omni user guide

Installing, using, updating and removing Omni. Host setup for each OS is in [INSTALL.md](../INSTALL.md). For what Omni is, see the [project README](../README.md).

## Install

Use a regular user account with uv and PostgreSQL 16 or later. Keep the checkout where you install it. Run `./install.sh check` (Windows: `.\install.ps1 check`) and then the installer. It provisions a private PostgreSQL cluster in `.omni-local`, starts the Atma bridge as a user service, and on macOS builds Atma.app and Omni.app. After moving a checkout, rerun the installer from its new location.

A fresh installation has one domain, Atma, and an empty automation registry. Your tasks, tags, completions and settings belong to your local installation.

## Start at boot

On macOS, Atma starts when the Mac boots, without anyone logging in. This is on by default. To change it:

```bash
./install.sh --no-autostart       # install without it
./install.sh autostart off        # turn it off later
./install.sh autostart on         # turn it back on, or retry
./install.sh autostart status
```

The setting is `autostart` in `.omni-local/install.json`; setting it to `false` and rerunning `./install.sh` also turns it off. Rerunning without a flag keeps your choice. An install made before this setting existed counts as on, so its next `./install.sh` adds the boot services.

If `sudo` is refused or unavailable, the install still completes, then says that start at boot is not on and exits with an error. Atma stays usable by hand. Retry with `./install.sh autostart on`, or run `./install.sh autostart off` to keep it that way. If a service of your own already runs this install's database, the installer leaves it alone and reports that the same way.

| | Autostart off | Autostart on (default) |
|---|---|---|
| Database | Start it from the Omni app | Boot service `dev.omni.atma-postgres` |
| Bridge | `python3 scripts/atma_agent.py serve --transport streamable-http` | Boot service `dev.omni.atma-bridge` |
| Odin daily pass | Your account's login timer; it does nothing while the database is stopped | Boot service `dev.omni.atma-classifier` |

The boot services are LaunchDaemons in `/Library/LaunchDaemons` that run as your account, not as root. Writing them needs `sudo`, so run these commands in a terminal from an administrator account; the installer asks for your password at that step. Turning autostart off stops the bridge and leaves a running database running until the next restart.

The bridge service starts with a bare environment. Set its settings (`ATMA_BIND_HOST`, `ATMA_PORT`, `ATMA_TLS_CERT`, `ATMA_TLS_KEY`, `ATMA_TLS_CA`, `ATMA_PUBLIC_URL`, `ATMA_CORS_ORIGINS`, `ATMA_APP_DIR`, `ATMA_OWNER_ID`) in the shell that runs `autostart on`; they are saved in `.omni-local/bridge.json`. To change them, run it again with the full new set. Stop any bridge you started by hand first, or the service can't take its port.

Logs are `postgres.log`, `bridge.log` and `classifier.log` in `.omni-local`. A service you stop yourself stays stopped until the next boot; one that crashes is restarted. After updating the code, restart the Mac or run `sudo launchctl kickstart -k system/dev.omni.atma-bridge`.

Limits: with FileVault on, nothing runs after a restart until someone unlocks the disk. macOS can block boot services from reading a checkout in Desktop, Documents or Downloads, so keep it elsewhere. One installation per Mac can start at boot. Tunnels and your own sync jobs are not part of this setting.

## Use Atma and Omni

Open **Atma** and choose **New task**. Enter the activity and optionally describe your intended outcome. Leave tagging automatic or select an existing tree path. Choose a one-time task, an interval in days (1 means daily), or a target number of days per week. **Check in** records a routine completion and an optional note. **History** includes check-ins for active routines. **Soul Tree** shows the current tag hierarchy.

Open **Omni** to start or stop the platform, choose whether opening Atma starts it, and configure domains and automations. An automation runs an executable you choose under your own account. Use **Run** to start it on demand. Its status comes from the Omni run ledger. Closing a window leaves the platform available. **Stop Omni** shuts down this installation's database.

## Connect a browser, phone or desktop app

[The web app guide](../web/README.md#use-it) shows how to build the app and pair a device with your host. [Omni Desktop](OMNI-DESKTOP.md) covers host profiles and private certificates.

## Odin settings

Open **Omni Host → Odin** in the web or desktop app, or **Odin** in Omni.app, to choose how the daily pass handles free-form tasks. Recognized whole activity titles still work immediately in every mode.

| Mode | What happens | API cost |
|---|---|---|
| Static activities | Runs catalog matching plus lexical/keyword flat-fusion scoring without ONNX neural models. Uncertain tasks stay pending. | None |
| Local NLP (default) | Scores Soul Tree nodes locally using the ONNX MiniLM encoder, node examples/rubrics, and keyword overlap. Uncertain tasks keep up to three suggestions and wait for confirmation or context. | None |
| Local NLP + API | Sends unresolved tasks to the selected model after the local check. | Up to the configured calls per pass |
| API for all free-form tasks | Escalates unresolved free-form tasks to the selected model, subject to the same per-pass call limit. | Depends on provider and model |

The installer downloads about 110 MB of checksum-verified English NLP model files once. Local inference then works offline. For a model-free installation use `./install.sh install --static-only`. You can download the models later in Omni.

Optional **Current situation** and **What do you want to work toward?** settings stay stored locally on the host unless you enable sharing with your chosen endpoint (where they are included in API prompts to help resolve close matches). Changing the endpoint clears that permission and the previous API key. Enter an OpenAI-compatible base URL, model ID and optional API key for the API modes. The key is stored in the installing account’s private, mode-600 settings file.

Choose **Classify now** for an immediate pass. The scheduled pass runs at 3 AM local time and checks at login. In Atma, **Needs context** means Odin abstained. Choose **Edit task**, clarify the intended outcome, then run another pass.

As you type a new task, Atma suggests Soul Tree tags with their confidence. A suggestion below the automatic-tagging threshold is shown, not applied: pick it to confirm it, choose any tag with **Choose…**, or leave **Automatic** for the daily pass. A pending task in the list shows its suggestion with **Accept**. Confirmed suggestions are recorded as classification feedback.

## Command line

Atma's backend is runnable directly from the CLI (for both humans and agents) alongside the native Mac apps. Install the `atma` command onto your `PATH` from any checkout:

```bash
atma/bin/atma install-cli          # symlinks ~/.local/bin/atma -> atma/bin/atma
atma migrate                       # apply pending Atma database migrations
atma add-task                      # opens an interactive menu (title, outcome, category, priority)
atma add-task "Practice katakana" --priority 2 --json
atma list-tasks
atma complete-task                 # interactive picker, or pass a task ID
```

Atma's tag hierarchy is the **Soul Tree**, indexed in [`atma/soul_tree/omni_soul_tree.yaml`](../atma/soul_tree/omni_soul_tree.yaml) with per-branch shards under `atma/soul_tree/tree/`, separately from your tasks so trees and classifiers can be swapped without touching task history:

```bash
atma tree show                     # view the Soul Tree hierarchy
atma tree validate                 # verify schema, roots, slugs, and acyclicity
atma tree sync                     # idempotently sync Soul Tree nodes into public.tags
scripts/atma-classify eval         # benchmark the swappable Odin classifier
scripts/atma-classify classify --title "Draft a short essay on measurement error" --json
```

## Update

After `git pull` on an existing checkout, rebuild the app the bridge serves:

```bash
./install.sh update
```

`omni deploy` does the same rebuild. It runs when `web/` sources or `web/package-lock.json` changed since the SHA in `web/dist/index.html`, and it exits non-zero if the build fails instead of leaving a stale bundle as the result of a finished update. First-time `./install.sh` does not build the app.

## Uninstall

`./install.sh uninstall` removes what this checkout installed: the boot services if autostart is on (needs `sudo`), the daily schedule, the apps built from it, the `atma` command when it points here, and the runtimes and models in `.omni-local`. It stops the database but keeps it and your settings, so installing again picks them up. `--purge` also deletes them, after backing up each database (`pg_dump`) and the settings to a new folder in your home folder (`--backup-dir` to choose). `--dry-run` lists the steps without doing them. The checkout itself is never deleted.

## Build a release bundle

`./install.sh build` packages the committed tree into `dist/omni-os-<version>.tar.gz` and `.zip`, with the Atma app in `web/` prebuilt and stamped with that commit's git SHA (Node 22+ is needed for that step only; `--skip-web` leaves it out) and a `SHA256SUMS` file beside them. Each bundle lists every file's checksum in its `MANIFEST.json`, and two builds of one commit are identical. Unpack a bundle where it will stay and run `./install.sh` inside it.

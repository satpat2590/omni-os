# Raga desktop

Raga opens in Producer and works offline without an Omni server, account or database service. Use the keyboard, piano roll and drum pads, or choose **Voice to notes** for local microphone transcription. The microphone opens only when you start a take. See [composing and performing](../../docs/RAGA-PERFORM.md#producer).

## Windows

Download the Windows artifact from [Raga desktop packages](../../docs/RAGA-DESKTOP.md), unzip it and run the NSIS setup executable. Open Raga directly from Windows. To build locally with the prerequisites below, run `npm ci` then `npm run tauri build -- --bundles nsis` on Windows. The installer appears in `src-tauri/target/release/bundle/nsis/`. For voice input, select a default recording device and allow desktop apps to access the microphone in Windows privacy settings.

## Build

Install a stable Rust toolchain, Node 22.12+ and the [Tauri platform prerequisites](https://v2.tauri.app/start/prerequisites/). On Linux include ALSA and D-Bus development headers, pkg-config and an unlocked Secret Service. From this directory run `npm ci` and `npm run tauri dev`, or `npm run tauri build` for the host platform. On macOS use `npm run update:mac` for the installed app. The standard local `npm run tauri build` and `npm run tauri build -- --bundles app` commands follow the same update path.

## One Mac installation

The first build installs into Applications. If a user-local Applications copy is the only existing install, updates reuse it. The updater verifies the bundle identifier and signature, exchanges the Contents directories atomically, and removes the worktree bundle. Save your session and reopen Raga to load the new build. The updater does not quit the app or change its music or data. The installer records the source revision and available Studio, Perform and Host modules on the installed Contents directory. It rejects older or divergent revisions and missing modules on later builds. Only set `RAGA_ALLOW_DOWNGRADE=1` for an intentional replacement.

For an isolated install, set `RAGA_APPLICATIONS_DIR` to a writable directory. For a compile check use `npm run tauri build -- --no-bundle`. CI keeps its normal package outputs. Invoking the raw Tauri CLI bypasses the updater. Run `npm test` on macOS to check rollback, cleanup and app identity.

Start with the three synthesized Room Studies or choose **Add folders**. Raga indexes supported files recursively, caches metadata and generated WAVs under the platform's application data directory and leaves your recordings untouched. The native picker grants access to selected folders only. Removal forgets the playlist but cached metadata can persist. Playback and artwork resolve by catalog ID. Raga watches roots for changes and rescans every minute for disconnected drives. Press **?** for shortcuts.

## Finding music for local decks

- For free downloads, start with the [Incompetech catalog](https://incompetech.com/music/royalty-free/music.html). Check the specific track license. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) permits adaptation with credit, a license link and a note describing changes. Keep credits with each playlist.
- For [Bandcamp purchases](https://get.bandcamp.help/en/articles/15263234-in-which-formats-can-i-download-my-purchases), choose FLAC, WAV or MP3 and extract the files into an added folder. A download alone does not grant remix distribution or public performance rights.
## Optional host

See [host setup](../../docs/RAGA-HOST.md). In **Omni**, choose **Use this computer** for an existing local Raga service, or **Another computer** for an HTTPS origin on a different machine. Enter a one-time invitation from that host. The system credential store holds one pairing. Reconnect uses that saved pairing. Disconnect stops playback and Forget removes the local credential. Revoke the device on the host separately. Refresh reloads shared folders and project revisions. Omni streams are available only on this page.

Project notes and explicitly uploaded WAVs are shared with other devices that have the projects grant. A conflict preserves the draft so it can be saved as a new project. Unsaved notes survive page navigation in this window until you discard them or close it. Waves download to a new file after checksum verification. Studio sessions remain local. Move editable Producer projects manually with **Save project as…** and **Open project**. Host uploads are limited to 32 MiB per WAV.

## Verification

- `npm run build` typechecks and bundles the frontend. `npm test` runs the library tests.
- For the IPC fixture smoke, run `npx playwright install chromium`, start `npm run dev`, then run `node smoke.mjs` from another shell.
- In `src-tauri`, run `cargo test`, `cargo fmt --check` and `cargo clippy --all-targets -- -D warnings`. Use `cargo test -- --include-ignored` on a machine with an output device to include the muted playback test.
- Verify native folder selection, seek, shuffle, repeat, queue, artwork and fullscreen manually. The Chromium fixture covers UI behavior without access to a real music collection.

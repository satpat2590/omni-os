# Raga desktop

The standalone listening room belongs to the Raga domain. This first build works offline and does not need a database server, Spotify account, microphone or system audio capture. Spotify opens official track links in an external player. No Spotify audio enters Raga.

Install a stable Rust toolchain, Node 22.12+ and the [Tauri platform prerequisites](https://v2.tauri.app/start/prerequisites/). On Linux include ALSA and D-Bus development headers, pkg-config and an unlocked Secret Service. From this directory run `npm ci` and `npm run tauri dev`, or `npm run tauri build` for the host platform. On macOS use `npm run tauri build -- --bundles app` for a local app bundle.

Start with the three synthesized Room Studies or choose **Add folders**. Raga indexes supported files recursively, caches metadata and generated WAVs under the platform's application data directory and leaves your recordings untouched. The native picker grants access to selected folders only. Removal forgets the playlist but cached metadata can persist. Playback and artwork resolve by catalog ID. Raga watches roots for changes and rescans every minute for disconnected drives. Press **?** for shortcuts.

## Optional host

See [host setup](../../docs/RAGA-HOST.md). In Host, enter your HTTPS origin and one-time invitation. The system credential store holds one pairing. Reconnect uses that saved pairing. Disconnect stops playback and Forget removes the local credential. Revoke the device on the host separately. Refresh reloads shared folders and project revisions. Host streams are available only on this page.

Project notes and explicitly uploaded WAVs are shared with other devices that have the projects grant. A conflict preserves the draft so it can be saved as a new project. Unsaved notes survive page navigation in this window until you discard them or close it. Waves download to a new file after checksum verification. Studio sessions remain local.

## Verification

- `npm run build` typechecks and bundles the frontend. `npm test` runs the library tests.
- For the IPC fixture smoke, run `npx playwright install chromium`, start `npm run dev`, then run `node smoke.mjs` from another shell.
- In `src-tauri`, run `cargo test`, `cargo fmt --check` and `cargo clippy --all-targets -- -D warnings`. Use `cargo test -- --include-ignored` on a machine with an output device to include the muted playback test.
- Verify native folder selection, seek, shuffle, repeat, queue, artwork and fullscreen manually. The Chromium fixture covers UI behavior without access to a real music collection.

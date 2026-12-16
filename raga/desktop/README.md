# Raga desktop

The standalone listening room belongs to the Raga domain. This first build works offline and does not need a database server, Spotify account, microphone or system audio capture. Lab, Studio, Perform and Spotify are labeled interaction previews.

Install a stable Rust toolchain, Node 22.12+ and the [Tauri platform prerequisites](https://v2.tauri.app/start/prerequisites/). On Linux include ALSA development headers. From this directory run `npm ci` and `npm run tauri dev`, or `npm run tauri build` for the host platform. On macOS use `npm run tauri build -- --bundles app` for a local app bundle.

Start with the three synthesized Room Studies or choose **Add folders**. Raga indexes supported files recursively, caches metadata and generated WAVs under the platform's application data directory and leaves your recordings untouched. The native picker grants access to selected folders only. Removal forgets the playlist but cached metadata can persist. Playback and artwork resolve by catalog ID. Raga watches roots for changes and rescans every minute for disconnected drives. Press **?** for shortcuts.

## Verification

- `npm run build` typechecks and bundles the frontend. `npm test` runs the library tests.
- For the IPC fixture smoke, run `npx playwright install chromium`, start `npm run dev`, then run `node smoke.mjs` from another shell.
- In `src-tauri`, run `cargo test`, `cargo fmt --check` and `cargo clippy --all-targets -- -D warnings`. Use `cargo test -- --include-ignored` on a machine with an output device to include the muted playback test.
- Verify native folder selection, seek, shuffle, repeat, queue, artwork and fullscreen manually. The Chromium fixture covers UI behavior without access to a real music collection.

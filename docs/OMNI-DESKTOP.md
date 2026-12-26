# Omni Desktop

Omni Desktop wraps the unified `web/` frontend in a Tauri 2 shell (`org.omnios.omni`) for macOS, Windows and Linux. Native commands provide OS keychain storage, multi-host profiles, pinned private-CA LAN HTTPS, due-routine notifications, and a verified domain app launcher.

## Prerequisites

- Stable Rust toolchain
- Node.js matching `web/.node-version`
- [Tauri 2 prerequisites](https://v2.tauri.app/start/prerequisites/) (Xcode CLT on macOS; WebView2 + MSVC on Windows; WebKitGTK 4.1 on Linux)

## Local builds

```bash
npm --prefix web ci
./scripts/omni-desktop dev
./scripts/omni-desktop build
./scripts/omni-desktop build --bundles app,dmg          # macOS
./scripts/omni-desktop build --bundles nsis,msi         # Windows
./scripts/omni-desktop build --bundles deb,appimage     # Linux
./scripts/omni-desktop check
```

Unsigned mobile scaffold (CI also runs this):

```bash
cd web
npx tauri android init
npx tauri ios init
```

Code signing and notarization stay an owner step. Local and PR builds are unsigned or ad-hoc signed.

## Keychain, profiles, private CA

- Profile metadata lives in `<app_config_dir>/profiles.json`. Secrets never go there.
- Bearer credentials live in the OS vault (`org.omnios.omni`): macOS Keychain, Windows Credential Manager, Linux Secret Service.
- Set a custom bridge URL on the pairing screen. For a private LAN CA, paste the host SHA-256 fingerprint. `lan_fetch` trusts only that CA.

## Due-routine notifications

When a routine still needs a check-in today, the desktop app posts one local notification per routine per day. Turn this off in Settings.

## CI

`.github/workflows/omni-desktop.yml` builds packages on path-filtered pull requests (`web/**`, `scripts/omni-desktop`, `scripts/updater_manifest.py`, this workflow, `VERSION`) so unrelated PRs do not take macOS runners. Tags publish macOS `.dmg`/`.app`, Windows `.msi`/`.exe`, and Linux `.AppImage`/`.deb`. Mobile jobs produce unsigned Android/iOS scaffolds.

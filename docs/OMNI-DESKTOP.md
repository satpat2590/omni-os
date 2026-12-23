# Omni Desktop

Omni Desktop wraps the unified `web/` frontend in a cross-platform Tauri 2 shell (`org.omnios.omni`) for macOS and Windows. Web and Desktop share the exact same React/Vite application; on Desktop, native Rust commands provide OS Keychain storage, multi-host profiles, pinned private-CA LAN HTTPS transport, and a verified native domain app launcher.

## Prerequisites

- Stable Rust toolchain (`rustup` / `cargo`)
- Node.js matching `web/.node-version`
- Platform prerequisites for [Tauri 2](https://v2.tauri.app/start/prerequisites/) (Xcode Command Line Tools on macOS; WebView2 + Visual Studio C++ Build Tools on Windows)

## Local development and builds

Use the helper script at `scripts/omni-desktop` (or `npx tauri` inside `web/`, after `npm ci`; the CLI is pinned in `web/package.json`):

```bash
# Install frontend dependencies once
npm --prefix web ci

# Development shell (starts Vite dev server + Tauri window)
./scripts/omni-desktop dev

# Production bundle for the host platform
./scripts/omni-desktop build

# Local macOS .app bundle
./scripts/omni-desktop build --bundles app

# Local Windows NSIS installer (.exe)
./scripts/omni-desktop build --bundles nsis
```

To run the Rust formatting, lint, and unit test suite:

```bash
npm --prefix web run build
./scripts/omni-desktop check
```

## Multi-host profiles and OS Keychain

- **Profile metadata** is stored atomically (temp-file write, `fsync`, rename) in `<app_config_dir>/profiles.json`. It stores non-secret host metadata only (`id`, `label`, `bridge`, `ca_fingerprint`, `username`, `display_name`, `role`, `connection_id`, `permissions`, `is_active`).
- **Bearer credentials** are never written to `profiles.json`, `localStorage`, or disk logs. They are stored exclusively in the OS vault under service `org.omnios.omni` (macOS Keychain / Windows Credential Manager) via `keychain_get_secret`, `keychain_set_secret`, and `keychain_delete_secret`.
- Deleting a host profile (`profiles_delete`) deletes its matching OS Keychain entry and promotes the next available profile if the deleted profile was active.
- Profile identifiers are strictly validated (`[A-Za-z0-9_-]{1,64}`).

## LAN private CA trust

When connecting to an Omni host on a LAN that uses a private CA, supply the host's SHA-256 fingerprint (`SHA256:AA:BB:...`) printed by the host's pairing flow:

1. `lan_fetch` rejects every URL scheme except `https://` and loopback-only `http://` (`localhost`, `127.0.0.1`, `::1`), rejects embedded URL credentials, and disables HTTP redirects so bearer tokens never leak across hosts.
2. When `ca_fingerprint` is set, Omni checks for a provided PEM or locally cached PEM under `<app_config_dir>/trusted_cas/<sha256>.pem` and verifies the certificate DER's SHA-256 digest in constant time.
3. If the CA is not yet cached, an isolated bootstrap `GET /.well-known/atma/ca.pem` (sending zero user headers, zero credentials, and zero redirects) downloads the candidate PEM and rejects it unless its SHA-256 matches the pinned fingerprint in constant time.
4. Verified PEMs are cached atomically (mode `0600` on Unix) and re-verified on every load. The API request client trusts **only** that verified CA (`tls_built_in_root_certs(false)`) and never disables TLS verification for API requests.

## Native domain app launcher

Omni Desktop can detect and open companion Omni domain applications (such as Raga, `org.omnios.raga`) via `check_domain_app` and `launch_domain_app`:

- **Allowlist**: Only bundle identifiers matching `org.omnios.*` (lowercase ASCII letters, digits, hyphens, and non-consecutive dots) are accepted. Arbitrary bundle IDs, paths, or shell commands are rejected.
- **macOS**: Checks `~/Applications/<App>.app`, `/Applications/<App>.app`, and Spotlight/LaunchServices metadata, verifying `CFBundleIdentifier` via `PlistBuddy` before launching with `/usr/bin/open`.
- **Windows**: Checks `%LOCALAPPDATA%\Programs\<App>\<App>.exe`, `%LOCALAPPDATA%\<App>\<App>.exe`, and `%ProgramFiles%\<App>\<App>.exe` (matching Tauri NSIS install locations).
- **Linux**: Checks `~/.local/bin/<slug>` and `$PATH`.

## CI and release packages

`.github/workflows/omni-desktop.yml` builds and checks Omni Desktop on `macos-latest` (`Omni-mac.zip`, ad-hoc signed and verified with `codesign --verify --deep --strict`) and `windows-latest` (NSIS `.exe` installer):

- Runs on pull requests touching `web/**`, `scripts/omni-desktop`, or the workflow file, and on manual `workflow_dispatch`, uploading artifacts for 7 days.
- Runs on pushed `v*` tags and attaches the packaged macOS ZIP and Windows NSIS installer to the corresponding GitHub Release.

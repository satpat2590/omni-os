# Bhasa desktop

The desktop app is the same Bhasa app as `/domains/bhasa/`, in a Tauri 2 window. It signs in to an
Omni host with a username and password or a pairing code, and keeps the credential in the macOS
Keychain or Windows Credential Manager.

## Downloads

| System | File | Supports |
|---|---|---|
| macOS | `Bhasa_<version>_universal.dmg` (or `_mac.zip`) | Apple silicon and Intel |
| Windows | `Bhasa_<version>_x64-setup.exe` (or `.msi`) | 64-bit x86 |

A release tag attaches them to its GitHub release, with `SHA256SUMS-Bhasa-*.txt`. Before a release,
take them from the `Bhasa desktop packages` workflow run (kept for seven days).

## The host address

Use `https://`. Plain `http://` works only for a host on the same computer. The certificate must be
one the computer already trusts: a public certificate, or your private CA added to the macOS
Keychain (set to *Always Trust*) or to Windows' *Trusted Root Certification Authorities*.

The app calls the host with its own HTTP client, so the host needs no `ATMA_CORS_ORIGINS` entry.

## Install

The builds are not signed with a paid developer identity, so both systems warn on first launch.

- **macOS:** drag Bhasa to Applications and open it once. Then choose *System Settings → Privacy &
  Security → Open Anyway*. Not notarized.
- **Windows:** in SmartScreen choose *More info → Run anyway*. The setup program installs for the
  current user into `%LOCALAPPDATA%\Bhasa`; the MSI installs for everyone into `Program Files`.
  Either downloads the WebView2 runtime if it is missing.

The microphone is asked for only when you choose to shadow a phrase.

## Upgrade, roll back, remove

There is no in-app updater. Quit Bhasa and install the newer file over the old one. Lessons, unsent
check-ins and the sign-in are stored outside the application, so they stay. macOS may ask once to
let the new build read its Keychain item, because each ad-hoc signature differs.

To roll back, install the older release's file the same way. On Windows, uninstall first.

To remove it, choose *Disconnect* in the app first (this deletes the stored credential), then delete
Bhasa from Applications, or uninstall it from Windows Settings.

## Building

```bash
cd bhasa/app && npm ci && npm run tauri build -- --bundles app,dmg
```

On Windows, use `--bundles nsis,msi`.

## Not yet verified

These need a person at a clean Mac and Windows profile (OMNI-444, OMNI-445, OMNI-447): installing
from a downloaded file, first-launch warnings, launch from Omni, pairing, microphone prompts,
upgrade keeping data, and uninstall.

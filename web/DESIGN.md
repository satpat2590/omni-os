# Omni Studio UI Design Contract

This document is the binding design specification for `web/`, shared across the browser PWA and Tauri 2 Omni Desktop shell via `PlatformBridge`.

## 1. Aesthetic Direction: Omni Studio (Raga-Aligned)

Omni Studio combines the sharp, hairline-ruled obsidian precision of Raga Studio with Atma's living, bioluminescent Soul Tree canvas.

### Anti-Slop Directives

- **NEVER** load external CDN fonts (Google Fonts, etc.). Bundle self-hosted `@fontsource-variable/space-grotesk` and `@fontsource/ibm-plex-mono` so Web PWA and Tauri 2 Desktop render identically 100% offline.
- **NEVER** use medieval serif display fonts (`Fraunces`) or generic SaaS purple-on-white gradients.
- **NEVER** render overlapping canvas text labels or clutter the viewport with debug metrics.
- **ALWAYS** separate structural chrome with crisp `1px solid var(--border-subtle)` hairlines (`#292c2b` in dark mode) and disciplined `10px` tracked uppercase `IBM Plex Mono` section caps (`.studio-cap`).

### Typography

- **Display & UI (`--font-display`, `--font-sans`)**: `"Space Grotesk Variable", -apple-system, BlinkMacSystemFont, sans-serif` with tight display tracking (`-0.04em`).
- **Data, Section Caps, Keycaps & Tables (`--font-mono`)**: `"IBM Plex Mono", ui-monospace, SFMono-Regular, monospace` with `font-variant-numeric: tabular-nums`.

## 2. Color Tokens

### Dark Mode (Default — Omni Obsidian Studio)

- `--bg-canvas`: `#101110` (matte obsidian, shared with Raga Studio)
- `--surface-1`: `#151716`
- `--surface-2`: `#191b1a`
- `--surface-active`: `#21271c`
- `--border-subtle`: `#292c2b` (`1px` studio hairlines)
- `--border-hover`: `#393c39`
- `--ink-primary`: `#f1f2eb`
- `--ink-secondary`: `#b7bcb9`
- `--ink-muted`: `#979c99`
- `--lime`: `#c8fa84` (electric lime for active rail highlights, underlines, focus rings, `kbd` badges, and primary studio CTAs)

### Light Mode (Optional Toggle — Omni Daylight Paper)

- `--bg-canvas`: `#f5f5f0`
- `--surface-1`: `#fbfbf8`
- `--surface-2`: `#ffffff`
- `--surface-active`: `#e6f2d8`
- `--border-subtle`: `#dadcd7`
- `--border-hover`: `#b8bdb5`
- `--ink-primary`: `#141614`
- `--ink-secondary`: `#4a504c`
- `--ink-muted`: `#6b726d`
- `--lime`: `#3f6d13`

### Atma Botanical Domain Palette

Each L1 Atma domain keeps its dedicated bioluminescent hue on the Soul Tree canvas and badges:

- `physical`: Emerald Jade `#34d399`
- `mental`: Bioluminescent Sapphire `#38bdf8`
- `social`: Warm Coral Amber `#fb923c`
- `financial`: Gilded Ochre `#facc15`

## 3. Studio Shell Architecture

- **70px Studio Header**: Omni geometric wordmark + active workspace breadcrumb + `⌘K` Command Palette trigger + Multi-Host Profile switcher (on Desktop) + compact live Atma Aura pill + `Today` drawer toggle & `+ Add` action when in Atma.
- **Left Omni Domain Rail** (`~220px` collapsible on desktop, drawer/bottom bar on mobile):
  - `ATMA`: **Soul Tree**, **Dharma**, **History**, **Exams**
  - `OMNI HOST`: **Host Overview**, **Jobs & Ledger**, **Plugins**, **Classifier**, **Settings & Access**
  - Standalone domain workspaces like **Raga** live in the dedicated Omni UI.
- **Living Organic Soul Tree Canvas**: Full-bleed upward-growing organic tree with tapered bark, luminous sap veins, pre-rendered glow sprites, Dokim inner stars, central iridescent Atma Aura, live check-in ripples, and crisp hairline HUD overlays integrated directly into `#101110`.
- **Command Palette (`⌘K` / `Ctrl+K`)**: Keyboard-first switcher to jump to any workspace, Soul Tree leaf, or studio action.
- **PlatformBridge (`web/src/platform/`)**: Single frontend codebase serving Browser PWA (IndexedDB + `fetch`) and Tauri 2 Desktop (OS Keychain, multi-host profiles, pinned LAN CA `lan_fetch`, and native domain app launching).

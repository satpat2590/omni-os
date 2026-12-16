# Atma UI Design Contract — Twilight Sanctuary

This document is the binding design specification for `web/`. Every screen, component, and canvas layer must conform to it.

## 1. Aesthetic Direction: Twilight Sanctuary

Atma is a living nocturnal conservatory where daily practice grows an illuminated botanical tree—nature meets an RPG skill tree.

### Anti-Slop Directives

- **NEVER** default to Inter, Roboto, Arial, or raw system-ui for headings or body.
- **NEVER** use generic SaaS purple-on-white or blue-purple gradients.
- **NEVER** wrap everything in heavy uniform white/gray boxes with thick borders. Use atmospheric depth, hairline borders (`rgba(214,232,224,0.09)`), frosted glass panels, and generous negative space.
- **NEVER** render overlapping canvas text labels or clutter the viewport with debug metrics.

### Typography

Loaded via Google Fonts in `index.html` with graceful local fallbacks so offline PWA mode stays refined:

- **Display / Headings (`--font-display`)**: `"Fraunces", "Iowan Old Style", Georgia, serif` — organic optical serif with subtle warmth for screen titles, Atma aura name, and inspector headings.
- **Body / UI (`--font-sans`)**: `"Plus Jakarta Sans", -apple-system, BlinkMacSystemFont, sans-serif` — clean geometric humanist sans for task lists, forms, and navigation.
- **Data / Points / Timestamps (`--font-mono`)**: `"JetBrains Mono", ui-monospace, SFMono-Regular, monospace` with `font-variant-numeric: tabular-nums`.

## 2. Color Tokens

### Dark Mode (Default — Twilight Sanctuary)

- `--bg-canvas`: `#080d0c` (deep obsidian forest)
- `--bg-radial`: `radial-gradient(ellipse 80% 70% at 50% 82%, rgba(20, 44, 36, 0.55) 0%, #080d0c 72%)`
- `--surface-glass`: `rgba(14, 23, 21, 0.82)` (`backdrop-filter: blur(18px)`)
- `--surface-1`: `#0f1917`
- `--surface-2`: `#152420`
- `--border-subtle`: `rgba(214, 232, 224, 0.09)`
- `--border-hover`: `rgba(214, 232, 224, 0.22)`
- `--ink-primary`: `#edf3ee`
- `--ink-secondary`: `#99aba2`
- `--ink-muted`: `#64786e`

### Light Mode (Optional Toggle — Sunlit Conservatory)

- `--bg-canvas`: `#f4f1e8`
- `--bg-radial`: `radial-gradient(ellipse 80% 70% at 50% 82%, rgba(214, 231, 218, 0.65) 0%, #f4f1e8 72%)`
- `--surface-glass`: `rgba(255, 253, 248, 0.86)` (`backdrop-filter: blur(16px)`)
- `--surface-1`: `#fbf9f3`
- `--surface-2`: `#ffffff`
- `--border-subtle`: `rgba(22, 36, 28, 0.10)`
- `--border-hover`: `rgba(22, 36, 28, 0.24)`
- `--ink-primary`: `#16201c`
- `--ink-secondary`: `#4c5e56`
- `--ink-muted`: `#74867d`

### Botanical Domain Palette & Atma Color Blending

Each L1 domain has a dedicated botanical hue (`base`, `core`, `deep`, `rgb`):

- `physical`: Emerald Jade — `#34d399` (core `#a7f3d0`, deep `#065f46`)
- `mental`: Bioluminescent Sapphire — `#38bdf8` (core `#bae6fd`, deep `#075985`)
- `social`: Warm Coral Amber — `#fb923c` (core `#fed7aa`, deep `#9a3412`)
- `financial`: Gilded Ochre — `#facc15` (core `#fef08a`, deep `#854d0e`)
- Overflow/future L1 domains (deterministic by domain slug):
  - Orchid `#c084fc`, Rose `#fb7185`, Moss Teal `#2dd4bf`, Dusk Indigo `#818cf8`
- `unclassified`: Silver Mist `#94a3b8`

**Atma Aura Color Calculation (Never Muddy):**
Never linearly RGB-average 4 opposing hues into brown. Instead:

1. Weight each domain $i$ by $w_i = \text{points}_i / \sum \text{points}$ (using the active credit filter).
2. Sort active domains descending by $w_i$.
3. Render the central **Atma Aura** (both at the base of the tree and in the header Aura Orb) as a luminous multi-stop iridescent gradient combining the top 1–3 domain hues weighted by their proportions, plus a poetic readable label (e.g., _"Emerald & Sapphire Aura"_ or _"Radiant Prism Aura"_ when 3+ domains each exceed 20%).
4. If the user has 0 points yet, display a quiet dormant moonlit seed (`#64786e` with soft mist halo) inviting their first check-in.

## 3. Living Organic Soul Tree Canvas (`d3-hierarchy` + `d3-zoom` + `d3-quadtree` + Canvas 2D)

### Botanical Geometry

- **Orientation**: Upward-growing ancient spirit tree. Root/Atma Heart sits near the bottom-center (`y = 0`), trunk rises smoothly to a crown fork, and L1 domain boughs fan organically across an arc (`-78°` to `+78°` from vertical), with deterministic micro-jitter per node ID so branches feel hand-grown yet completely stable across reloads.
- **Branches**: Cubic Bézier splines whose stroke width tapers smoothly from trunk (`~12px`) down to fine twigs (`~1.2px`), subtly thickened by `log1p(node.points)`. Active branches carry a faint luminous sap highlight in their domain color.
- **Glowing Leaves**: Drawn as pointed botanical leaves oriented along each branch's tangent:
  - **Size**: logarithmic scale of `points` (`minRadius` to `maxRadius`), dormant buds stay tiny (`3px`, low opacity).
  - **Performance**: Pre-render one offscreen radial glow sprite canvas per domain hue (size `64×64`) and stamp with `drawImage` + `globalCompositeOperation = "lighter"` (dark mode) / `"source-over"` (light mode). NEVER call `ctx.shadowBlur` per node inside the 1,000-node render loop!
  - **Recency Warmth**: Nodes with `last_completed_at` within 7 days gently breathe (`0.88–1.0` alpha oscillation via `requestAnimationFrame` only when visible/unpaused; respects `prefers-reduced-motion`). Within 30 days: steady glow. Older: serene muted glow.
  - **Dokim Verification Brilliance**: Nodes with `verified_points > 0` render a crisp bright inner diamond/star filament + subtle ring. Purely `unverified` leaves glow softly without the crisp core filament—clearly communicating verification status without punishing unverified users.
  - **Live Check-In Ripple**: Checking in a task from the dockable Dharma drawer fires an expanding luminous pulse ring + rising light motes along the branch path to that task's leaf.

### Scaling to 1,000+ Nodes

- **Mode Toggle**: Default to **"Living Tree"** (renders all lit nodes, their ancestors, active-task nodes, and immediate sibling buds so users see growth frontiers without hairball noise). Toggle to **"Full Canopy"** to reveal every dormant node in the entire catalog.
- **Semantic Zoom (`k`)**:
  - `k < 0.55` (Macro): Trunk, boughs, glowing canopy silhouette, Atma Aura, L1 domain labels only.
  - `0.55 ≤ k < 1.30` (Mid): Full branch hierarchy, glowing leaves, labels for top active L2 fields and hovered/selected lineage.
  - `k ≥ 1.30` (Micro): Individual leaf detail, verified stars, point counts, and collision-culled labels (greedy screen-space AABB rejection so zero labels ever overlap).
- **Hit-testing**: `d3-quadtree` rebuilt on layout change for O(log N) hover and click detection.
- **Mobile Fallback**: One-tap toggle between Canvas and a clean collapsible **Canopy List** view (accessible & keyboard-navigable everywhere).

## 4. Screen Architecture & Flows

1. **Sign-In Screen** (unauthenticated):
   - Atmospheric Twilight Sanctuary backdrop with a subtle glowing botanical emblem.
   - Standard **Username / Email + Password** form (`POST /api/auth/login`) when `password_login_enabled` is true.
   - Collapsible secondary link: _"Connect with a one-time pairing code"_ (preserves `POST /api/pair` for advanced/CLI workflows and fresh installs before a password is set).
2. **Soul Tree Sanctuary (Default Landing)**:
   - Full-viewport interactive tree canvas.
   - Floating glass top-left **Atma Aura** pill (orb, total points, domain mix bar, `All | Trusted | Verified` credit filter).
   - Floating glass top-right controls (Node search jump, `Living / Full Canopy`, `Tree / List`).
   - Clicking any leaf or domain bough opens the **Node Inspector Drawer** showing path breadcrumb, credit breakdown bar, recency, active tasks (with inline **Complete**), and recent completions (with guide attribution badges).
   - Wide desktop (`≥ 960px`): dockable right-side **Dharma Quick Drawer** so you can add/complete today's routines while watching the tree respond live.
3. **Dharma (`Today`)**:
   - Clean grouped sections (`Routines`, `Tasks`, `Errands`), quick-add bar at top, Soul Tree domain/branch badge on every task, due/routine progress pills, **Edit**, **Archive**, and **Complete** actions.
4. **History**:
   - Filter bar (search text, domain filter, credit state filter) + **"Load more"** pagination.
   - Subtle non-blocking **Dokim banner** ONLY when `needs_owner` check-ins await confirmation.
   - Check-in rows show credit pill, timestamp, points, notes, **external guide attribution** (`via grok-bot`, etc. when not self/web), inline **Confirm**, and **Soul Tree…** reclassification.
5. **Settings & Connections**:
   - Account & Appearance (theme Dark/Light toggle, Sign Out revoking server session).
   - **Connected Guides & Devices** (`GET /api/connections`, showing active MCP agents & web sessions with permissions + last used + Revoke for owner).
   - **Invited Viewers / Accounts** (owner-only: add/disable viewer logins via `/api/auth/users`).
   - **Plugins** (Whoop, Spotify, etc. — unified cleanly with health check & stream toggles).

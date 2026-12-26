# Domain Agent Template (Tier 2 Onboarding)

Use this 1-page template when onboarding a new Tier 2 domain into Omni OS (for example, `raga` or any future life/research domain). It keeps domains isolated, self-hostable, and compatible with `scripts/domain_ops.py`, `scripts/hooks/pre-commit`, and `core/omni_core/dispatch.py`.

## 1. Domain Identity & Board Slug

- Pick a short lowercase slug: `<domain>` (e.g., `raga`).
- Register all work on the shared Omni board with `--domain <domain>`:
  ```bash
  OMNI_AGENT=<agent> core/bin/omni-board add "<title>" --scope base --domain <domain> --ready
  ```
- `omni-dispatch` injects the matching manifest profile when a card carries `domain=<domain>`. It sets `OMNI_SCOPE` only for fenced domains (`soul-tree`, `odin`; `scripts/gardener` sets `gardener`); an unfenced domain never sets it, and the pre-commit hook rejects a stale or non-fenced `OMNI_SCOPE`.

## 2. Folder-Local `AGENTS.md` (`<domain>/AGENTS.md`)

Include these four sections:

1. **Scope & References:** Link `.agents/agents/<domain>/manifest.yaml`, relevant `docs/<DOMAIN>-*.md`, and state that `<domain>/AGENTS.md` is changed only through a `--domain platform` card.
2. **Thesis Invariants:** Non-negotiable rules that preserve self-hostability, privacy, and clean separation from Dharma/Core.
3. **Innovation Mandate:** What the domain owns and how it is expected to evolve to grow its part of the Soul Tree.
4. **Non-Interference Boundaries & Verification:** What paths the domain never edits, how cross-domain issues are routed to sibling cards, and exact test commands.

## 3. Domain Manifest (`.agents/agents/<domain>/manifest.yaml`)

Create `.agents/agents/<domain>/manifest.yaml` (auto-discovered by `scripts/domain_ops.py` and `core/omni_core/dispatch.py`):

```yaml
version: 1
name: <domain>
scope: <domain>
description: >-
  Short description of the <domain> Tier 2 agent scope.
folder_rules: <domain>/AGENTS.md
fence_mode: none

allowed_globs:
  - "<domain>/**"
  - "docs/<DOMAIN>-*.md"
  - ".agents/agents/<domain>/**"

denied_globs:
  - "atma/soul_tree/omni_soul_tree.yaml"
  - "atma/soul_tree/tree/**"
  - "atma/soul_tree/activity_catalog.yaml"
  - "atma/soul_tree/dokim_groups.yaml"
  - "core/**"
  - "AGENTS.md"
  - "CLAUDE.md"
  - "<domain>/AGENTS.md"
  - ".env"
  - "**/*.env"

forbidden_commands:
  - "launchctl"
  - "git commit on main or instance/*"
  - "reading or copying ~/.config/omni/*.env"
  - "touching live owner home or instance checkout"

verification_cmds:
  - "python3 scripts/hygiene.py"
  - "python3 scripts/check_trailers.py origin/main..HEAD"
```

*(Note: Keep top-level keys simple scalars and string lists so both PyYAML and the stdlib fallback parser in `scripts/domain_ops.py` read them identically.)*

## 4. Plugin & Core Integration

- **Plugins (`lib/src/omnikit/plugins/`):** Consume external/local telemetry via the shared Plugin SDK. Declare only env var *names* in plugin manifests and emit canonical UTC `PluginRecord` rows.
- **Registry (`core/registry.example.yaml` -> `core/registry.yaml`):** Register domain jobs and plugin consumers in the instance registry without hardcoding domain logic into `core/`.
- **Atma Integration:** Read/write tasks and completions through governed Atma APIs/MCP connectors; never bypass Dokim verification rules.

## 5. Non-Interference Checklist

- [ ] `<domain>/AGENTS.md` exists and is listed in `denied_globs`.
- [ ] `.agents/agents/<domain>/manifest.yaml` sets `fence_mode: none` and denies `core/**`, `atma/soul_tree/omni_soul_tree.yaml`, `atma/soul_tree/tree/**`, `atma/soul_tree/dokim_groups.yaml`, root `AGENTS.md`, `CLAUDE.md`, `.env`, and `**/*.env`.
- [ ] `python3 scripts/domain_ops.py globs --domain <domain> --json` resolves cleanly.
- [ ] `python3 scripts/hygiene.py` passes with zero personal names, emails, or machine paths.
- [ ] Cross-domain dependencies are filed as cards (`--domain platform|atma|soul-tree|odin`), never edited inline.

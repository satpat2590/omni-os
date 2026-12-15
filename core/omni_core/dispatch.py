"""Multi-harness card delegation and worktree dispatch for the Omni development board.

Supports delegating Kanban cards to a specific coding harness (``claude-code``, ``codex``,
``antigravity``, ``opencode``, ``pi``, ``dsh``, or ``human``), verifying dependencies are clear,
composing a structured engineering brief (never a vague one-liner), preparing/reusing an isolated
card worktree, and building or executing a secret-free harness launch.
"""
from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import psycopg2
import psycopg2.extras

from . import board
from .board import BoardError

logger = logging.getLogger(__name__)

TARGET_HARNESSES = ("claude-code", "codex", "antigravity", "opencode", "pi", "dsh", "human")
DISPATCH_HARNESSES = ("claude-code", "codex", "antigravity", "opencode", "pi", "dsh")
DISPATCH_PROFILES = ("default", "soul-tree")
FENCED_PROFILES = frozenset({"soul-tree", "odin"})
_UNFENCED_FOLDER_RULES = {
    "atma": "atma/AGENTS.md",
    "platform": "core/AGENTS.md",
}
DOMAIN_ALIASES: dict[str, str] = {
    "omni": "platform",
}
REVIEW_TIERS = ("auto", "human")

_SOUL_TREE_MANIFEST_REL = Path(".agents/agents/soul-tree/manifest.yaml")
_DEFAULT_SOUL_TREE_ALLOWED_GLOBS = (
    "atma/soul_tree/**",
    "atma/api/utils/classifiers/benchmark*.json",
    "atma/api/tests/test_soul_tree_*.py",
    ".agents/skills/atma-soul-tree/**",
    ".agents/agents/soul-tree/**",
    ".agents/plugins/omni-soul-tree/**",
)
_DEFAULT_SOUL_TREE_VERIFICATION_CMDS = (
    "atma/bin/atma soul-tree validate --json",
    "atma/bin/atma soul-tree audit --strict --semantic",
    "atma/bin/atma soul-tree drift --against v2-baseline --json",
    "atma/bin/atma soul-tree expand-check --against v2-baseline --json",
    "python3 scripts/hygiene.py",
    "python3 scripts/check_trailers.py origin/main..HEAD",
)

_SENSITIVE_ENV_KEYS = frozenset({
    "OMNI_BOARD_URL",
    "OMNI_DATABASE_URL",
    "ATMA_DATABASE_URL",
    "DATABASE_URL",
    "OMNI_ENV_DIR",
})
# Globs applied to the uppercased name. Plus the explicit set above.
_SENSITIVE_ENV_GLOBS = ("*_TOKEN", "*_KEY", "*_SECRET", "*PASSWORD*", "PG*")
# Wins over the globs, the explicit set, and keys named in ~/.config/omni/*.env.
# Libpq settings that are not secrets, and the scope-guard home list (not a secret).
_CHILD_ENV_ALLOW = frozenset({
    "PGHOST",
    "PGPORT",
    "PGUSER",
    "PGDATABASE",
    "OMNI_PROTECTED_HOMES",
})


class DispatchError(BoardError):
    """A delegation or dispatch request was refused or could not be prepared."""


@dataclass(frozen=True)
class HarnessSpec:
    name: str
    default_agent: str
    bin_names: tuple[str, ...]
    env_override: str
    mode: str = "cli"  # "cli" or "handoff"


HARNESSES: dict[str, HarnessSpec] = {
    "claude-code": HarnessSpec(
        name="claude-code",
        default_agent="claude-code",
        bin_names=("claude",),
        env_override="CLAUDE_BIN",
    ),
    "codex": HarnessSpec(
        name="codex",
        default_agent="codex",
        bin_names=("codex",),
        env_override="CODEX_BIN",
    ),
    "antigravity": HarnessSpec(
        name="antigravity",
        default_agent="antigravity",
        bin_names=("antigravity", "agy"),
        env_override="ANTIGRAVITY_BIN",
        mode="handoff",
    ),
    "opencode": HarnessSpec(
        name="opencode",
        default_agent="opencode/omni-dev",
        bin_names=("opencode",),
        env_override="OPENCODE_BIN",
    ),
    "pi": HarnessSpec(
        name="pi",
        default_agent="pi",
        bin_names=("pi",),
        env_override="PI_BIN",
    ),
    "dsh": HarnessSpec(
        name="dsh",
        default_agent="dsh",
        bin_names=("dsh",),
        env_override="DSH_BIN",
    ),
}


@dataclass(frozen=True)
class DispatchPlan:
    harness: str
    agent_id: str
    cwd: str
    argv: list[str]
    env: dict[str, str]
    prompt: str
    available: bool
    mode: str = "cli"
    binary: Optional[str] = None
    unavailable_reason: Optional[str] = None
    handoff: Optional[dict] = None
    card_id: Optional[int] = None
    card_key: Optional[str] = None
    branch: Optional[str] = None
    worktree: Optional[str] = None
    worktree_created: bool = False
    review_tier: Optional[str] = None
    dry_run: bool = True
    executed: bool = False
    exit_code: Optional[int] = None
    profile: str = "default"
    domain: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _default_repo_root_hint() -> Path:
    return Path(__file__).resolve().parents[2]


def _canonical_domain(domain: Optional[str]) -> Optional[str]:
    if domain is None:
        return None
    cleaned = str(domain).strip().lower()
    if not cleaned:
        return None
    return DOMAIN_ALIASES.get(cleaned, cleaned)


def discover_profiles(repo_root: Optional[Path] = None) -> tuple[str, ...]:
    """Discover available dispatch profiles dynamically from ``.agents/agents/*/manifest.yaml``."""
    found = {"default", "soul-tree", "odin"}
    root = Path(repo_root).expanduser() if repo_root is not None else _default_repo_root_hint()
    agents_dir = root / ".agents" / "agents"
    if agents_dir.is_dir():
        for manifest in sorted(agents_dir.glob("*/manifest.yaml")):
            found.add(manifest.parent.name.strip().lower())
    ordered = ["default"]
    ordered.extend(sorted(found - {"default"}))
    return tuple(ordered)


def _normalize_profile(profile: Optional[str], repo_root: Optional[Path] = None) -> str:
    raw = (profile or "default").strip().lower() or "default"
    resolved = DOMAIN_ALIASES.get(raw, raw)
    available = discover_profiles(repo_root)
    if resolved not in available:
        raise DispatchError(
            f"unknown profile {profile!r}; expected one of {', '.join(available)}"
        )
    return resolved


def resolve_profile(
    card: Optional[dict] = None,
    profile: Optional[str] = None,
    *,
    repo_root: Optional[Path] = None,
) -> str:
    """Resolve dispatch profile: explicit override wins; else auto-select only fenced scopes (soul-tree, odin)."""
    if profile is not None:
        return _normalize_profile(profile, repo_root=repo_root)
    domain = _canonical_domain(card.get("domain")) if card else None
    if domain in FENCED_PROFILES:
        return domain
    return "default"


def default_branch_name(
    card: dict,
    *,
    agent_id: str,
    profile: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> str:
    """Return the card's existing branch or compute the default agent branch (adding soul-tree- slug when scoped)."""
    if card.get("branch"):
        return str(card["branch"])
    cid = card["id"]
    slug = slugify(card.get("title") or "")
    resolved_profile = resolve_profile(card, profile, repo_root=repo_root)
    if resolved_profile == "soul-tree":
        if slug == "soul-tree" or slug.startswith("soul-tree-"):
            return f"agent/{agent_id}/omni-{cid}-{slug}"
        return f"agent/{agent_id}/omni-{cid}-soul-tree-{slug}"
    return f"agent/{agent_id}/omni-{cid}-{slug}"


def _load_profile_manifest(profile: str, repo_root: Optional[Path]) -> dict:
    canonical = _canonical_domain(profile) or profile
    if canonical == "soul-tree":
        fallback = {
            "scope": "soul-tree",
            "folder_rules": "atma/soul_tree/AGENTS.md",
            "drift_policy": "atma/soul_tree/drift_policy.yaml",
            "allowed_globs": list(_DEFAULT_SOUL_TREE_ALLOWED_GLOBS),
            "denied_globs": ["AGENTS.md", "CLAUDE.md", "docs/**", "scripts/**", "core/**"],
            "verification_cmds": list(_DEFAULT_SOUL_TREE_VERIFICATION_CMDS),
        }
    else:
        fallback = {
            "scope": canonical,
            "folder_rules": None,
            "drift_policy": None,
            "allowed_globs": [],
            "denied_globs": [],
            "verification_cmds": [
                "python3 scripts/hygiene.py",
                "python3 scripts/check_trailers.py origin/main..HEAD",
            ],
        }
    if (
        repo_root is None
        or not canonical
        or "/" in canonical
        or "\\" in canonical
        or canonical in (".", "..")
    ):
        return fallback
    manifest_path = Path(repo_root).expanduser() / ".agents" / "agents" / canonical / "manifest.yaml"
    if not manifest_path.is_file():
        return fallback
    try:
        import yaml  # type: ignore[import-not-found]

        loaded = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return {**fallback, **loaded}
    except Exception:
        pass
    return fallback


def _load_soul_tree_manifest(repo_root: Optional[Path]) -> dict:
    return _load_profile_manifest("soul-tree", repo_root)


def _resolve_unfenced_folder_rules(domain: Optional[str], repo_root: Optional[Path]) -> Optional[str]:
    """Discover folder_rules for an unfenced domain from its manifest, falling back to _UNFENCED_FOLDER_RULES."""
    canon_dom = _canonical_domain(domain)
    if not canon_dom or canon_dom in FENCED_PROFILES:
        return None
    manifest = _load_profile_manifest(canon_dom, repo_root)
    manifest_rules = manifest.get("folder_rules")
    if isinstance(manifest_rules, str) and manifest_rules.strip():
        return manifest_rules.strip()
    return _UNFENCED_FOLDER_RULES.get(canon_dom)


def build_scoped_profile_section(profile: str, repo_root: Optional[Path] = None) -> str:
    """Build the scoped agent prompt block for any manifest-backed profile."""
    canonical = _canonical_domain(profile) or profile
    manifest = _load_profile_manifest(canonical, repo_root)
    allowed = manifest.get("allowed_globs") or []
    denied = manifest.get("denied_globs") or []
    verify_cmds = manifest.get("verification_cmds") or []
    folder_rules = manifest.get("folder_rules")
    manifest_rel = f".agents/agents/{canonical}/manifest.yaml"

    is_fenced = canonical in FENCED_PROFILES
    scope_tag = f" (`OMNI_SCOPE={canonical}`)" if is_fenced else " (unfenced guidance)"
    lines = [
        f"## Scoped Agent Profile: `{canonical}`{scope_tag}",
    ]
    if folder_rules:
        lines.append(f"- Folder-local governance rules: `{folder_rules}` (read before making changes).")
    lines.append(f"- Manifest (single source of truth): `{manifest_rel}`")

    if canonical == "soul-tree":
        drift_policy = manifest.get("drift_policy") or "atma/soul_tree/drift_policy.yaml"
        lines.extend([
            "- Role contracts: `.agents/agents/soul-tree/{triager,curator,auditor,trainer}.md` (mirror of `.agents/plugins/omni-soul-tree/`).",
            "- Live probe & Soul Tree board commands: `atma/bin/atma soul-tree probe \"<title>\" --json` (alias `triage`) and `atma/bin/atma soul-tree board <list|next|show|add|claim|comment|move|release>`.",
            "- **NO artificial global node count cap:** enforce local neighborhood hygiene (`max_depth <= 3`, zero 1-child chains, `>= 5` diverse examples/node, contrastive `includes`/`excludes`), lexical + dense `--semantic` collision/cross-branch duplicate checks (`>= 0.78` sibling / `>= 0.75` cross-branch), and `tag_dependencies` cross-linking.",
            f"- **3-Tier Drift Policy:** follow `{drift_policy}` (Tier 0 re-embed, Tier 1 prototype/Platt refresh, Tier 2 full retrain + holdout promotion gate).",
            "- **Benchmark Anti-Leakage:** every new or moved/renamed node requires `>= 2` cases in `benchmark_real.json` split across `dev_cal` and `holdout` with zero copied example titles.",
        ])

    if allowed and is_fenced:
        lines.append("- **Allowed file globs (reference; `fence_mode: deny_only` enforces mutual `soul-tree` <-> `odin` fence):**")
        lines.extend(f"  - `{glob}`" for glob in allowed)
    elif allowed:
        lines.append("- **Primary area globs (unfenced):**")
        lines.extend(f"  - `{glob}`" for glob in allowed)
    if denied:
        lines.append("- **Explicitly denied globs:** " + ", ".join(f"`{g}`" for g in denied))
    if verify_cmds:
        label = "Required Soul Tree verification commands:" if canonical == "soul-tree" else "Required verification commands:"
        lines.append(f"- **{label}**")
        lines.extend(f"  - `{cmd}`" for cmd in verify_cmds)
    return "\n".join(lines)


def build_soul_tree_profile_section(repo_root: Optional[Path] = None) -> str:
    """Backward-compatible wrapper for ``build_scoped_profile_section('soul-tree', repo_root)``."""
    return build_scoped_profile_section("soul-tree", repo_root)


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def resolve_harness_bin(
    harness: str,
    *,
    repo_root: Optional[Path] = None,
    env: Optional[dict] = None,
    home: Optional[Path] = None,
) -> Optional[str]:
    """Resolve the executable path for a harness, checking env override, local checkout, and PATH."""
    if harness not in HARNESSES:
        raise DispatchError(
            f"unknown harness {harness!r}; expected one of {', '.join(DISPATCH_HARNESSES)}"
        )
    spec = HARNESSES[harness]
    env_map = os.environ if env is None else env
    home_dir = Path(home).expanduser() if home is not None else Path.home()

    override = (env_map.get(spec.env_override) or "").strip()
    if override:
        cand = Path(override).expanduser()
        if os.sep in override:
            return str(cand) if _is_executable(cand) else None
        return shutil.which(override, path=env_map.get("PATH"))

    candidates: list[Path] = []
    if repo_root is not None and harness in ("pi", "dsh"):
        root = Path(repo_root).expanduser()
        candidates.append(root / "core" / "harnesses" / harness / "node_modules" / ".bin" / harness)

    for cand in candidates:
        if _is_executable(cand):
            return str(cand)

    path_str = env_map.get("PATH")
    for bin_name in spec.bin_names:
        found = shutil.which(bin_name, path=path_str)
        if found:
            return found

    if harness == "opencode":
        local_bin = home_dir / ".local" / "bin" / "opencode"
        if _is_executable(local_bin):
            return str(local_bin)
    elif harness == "claude-code":
        local_bin = home_dir / ".local" / "bin" / "claude"
        if _is_executable(local_bin):
            return str(local_bin)
    elif harness == "pi":
        managed_bin = home_dir / ".pi" / "agent" / "bin" / "pi"
        if _is_executable(managed_bin):
            return str(managed_bin)

    return None


def list_harnesses(
    *,
    repo_root: Optional[Path] = None,
    env: Optional[dict] = None,
    home: Optional[Path] = None,
) -> list[dict]:
    """Inspect availability and default identity of all dispatchable harnesses."""
    rows = []
    for name in DISPATCH_HARNESSES:
        spec = HARNESSES[name]
        binary = resolve_harness_bin(name, repo_root=repo_root, env=env, home=home)
        available = True if spec.mode == "handoff" else binary is not None
        rows.append({
            "harness": name,
            "default_agent": spec.default_agent,
            "mode": spec.mode,
            "binary": binary,
            "available": available,
        })
    return rows


def _git_output(cwd: Path, *args: str) -> Optional[str]:
    if not cwd.exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def check_not_live_instance(path: Path, *, home: Optional[Path] = None) -> None:
    """Refuse to dispatch in a live $HOME/omni checkout on an instance/* branch."""
    home_dir = (Path(home) if home is not None else Path.home()).expanduser().resolve()
    live_root = (home_dir / "omni").resolve()
    target = Path(path).expanduser().resolve()

    top = _git_output(target, "rev-parse", "--show-toplevel")
    resolved_top = Path(top).resolve() if top else target
    in_live_root = (
        resolved_top == live_root
        or target == live_root
        or live_root in target.parents
    )
    if not in_live_root:
        return

    branch = _git_output(live_root, "branch", "--show-current") or ""
    if branch.startswith("instance/"):
        raise DispatchError(
            f"refusing to dispatch in live instance checkout {live_root} "
            f"(branch {branch}); create and use a worktree instead"
        )


def slugify(text: str, *, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if not slug:
        return "card"
    return slug[:max_len].rstrip("-") or "card"


def unfinished_dependencies(cur, cid: int) -> list[int]:
    """Return sorted unfinished dependency card IDs, or [] if board.card_dependencies does not exist."""
    cur.execute("SELECT pg_catalog.to_regclass('board.card_dependencies') AS reg")
    row = cur.fetchone()
    reg = row["reg"] if isinstance(row, dict) else (row[0] if row else None)
    if not reg:
        return []
    cur.execute(
        """
        SELECT d.depends_on_id
        FROM board.card_dependencies d
        JOIN board.cards c ON c.id = d.depends_on_id
        WHERE d.card_id = %s
          AND c.status <> 'done'
        ORDER BY d.depends_on_id
        """,
        (cid,),
    )
    rows = cur.fetchall()
    return [int(r["depends_on_id"] if isinstance(r, dict) else r[0]) for r in rows]


def _connect(board_url: Optional[str]):
    """Open the shared board. The same resolver and identity check as ``omni board``."""
    try:
        return board.Board(board_url)._connect()
    except BoardError as exc:
        raise DispatchError(str(exc)) from None


def delegate(
    board_url: Optional[str],
    card_ref,
    harness: str,
    *,
    review_tier: Optional[str] = None,
    actor: Optional[str] = None,
) -> dict:
    """Assign a card's target_harness (and optional review_tier) and record a delegated event."""
    if harness not in TARGET_HARNESSES:
        raise DispatchError(
            f"invalid harness {harness!r}; must be one of {', '.join(TARGET_HARNESSES)}"
        )
    if review_tier is not None and review_tier not in REVIEW_TIERS:
        raise DispatchError(
            f"invalid review_tier {review_tier!r}; must be one of {', '.join(REVIEW_TIERS)}"
        )
    cid = board.card_id(card_ref)
    me = actor or board.agent()

    con = _connect(board_url)
    try:
        with con:
            with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM board.cards WHERE id = %s", (cid,))
                card = cur.fetchone()
                if not card:
                    raise DispatchError(f"no card OMNI-{cid}")
                if card["status"] in ("done", "dropped"):
                    raise DispatchError(f"OMNI-{cid} is {card['status']} and cannot be delegated")
                if card["assignee"] and card["assignee"] != me:
                    raise DispatchError(
                        f"OMNI-{cid} is claimed by {card['assignee']}; coordinate there before delegating"
                    )
                if review_tier is not None:
                    assignment = "target_harness = %s, review_tier = %s"
                    params = (harness, review_tier, cid, card["version"], me)
                else:
                    assignment = "target_harness = %s"
                    params = (harness, cid, card["version"], me)
                cur.execute(
                    f"UPDATE board.cards SET {assignment}, version = version + 1, updated_at = now() "
                    "WHERE id = %s AND version = %s "
                    "AND status NOT IN ('done', 'dropped') "
                    "AND (assignee IS NULL OR assignee = %s) RETURNING *",
                    params,
                )
                updated_row = cur.fetchone()
                if updated_row is None:
                    raise DispatchError(f"board conflict: OMNI-{cid} changed; retry")
                updated = dict(updated_row)
                event_data = {
                    "target_harness": harness,
                    "review_tier": updated.get("review_tier"),
                }
                if card.get("target_harness"):
                    event_data["previous_harness"] = card["target_harness"]
                cur.execute(
                    "INSERT INTO board.events (card_id, os_user, actor, kind, data) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (cid, getpass.getuser(), me, "delegated", json.dumps(event_data)),
                )
                return updated
    except psycopg2.errors.UndefinedTable:
        raise DispatchError(
            "the board has no tables yet: its owner runs `omni board migrate` (see `omni board doctor`)"
        ) from None
    except psycopg2.errors.UndefinedColumn:
        raise DispatchError(
            "the board's schema is missing the delegation columns (003_delegation): its owner runs "
            "`omni board migrate` with OMNI_BOARD_OWNER_URL (see `omni board doctor`)"
        ) from None
    finally:
        con.close()


def fetch_sibling_context(cur, cid: int, domain: Optional[str] = None) -> dict:
    """Query active sibling cards and upstream/downstream dependencies inside a savepoint."""
    context: dict[str, list[dict]] = {
        "siblings": [],
        "depends_on": [],
        "blocks": [],
    }
    savepoint = "omni_sibling_ctx"
    try:
        cur.execute(f"SAVEPOINT {savepoint}")
        if domain:
            cur.execute(
                """
                SELECT id, title, status, assignee
                FROM board.cards
                WHERE domain = %s
                  AND id <> %s
                  AND status IN ('in_progress', 'review')
                ORDER BY id
                LIMIT 10
                """,
                (domain, cid),
            )
            context["siblings"] = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT pg_catalog.to_regclass('board.card_dependencies') AS reg")
        row = cur.fetchone()
        reg = row["reg"] if isinstance(row, dict) else (row[0] if row else None)
        if reg:
            cur.execute(
                """
                SELECT c.id, c.title, c.status
                FROM board.card_dependencies d
                JOIN board.cards c ON c.id = d.depends_on_id
                WHERE d.card_id = %s
                ORDER BY c.id
                """,
                (cid,),
            )
            context["depends_on"] = [dict(r) for r in cur.fetchall()]
            cur.execute(
                """
                SELECT c.id, c.title, c.status
                FROM board.card_dependencies d
                JOIN board.cards c ON c.id = d.card_id
                WHERE d.depends_on_id = %s
                ORDER BY c.id
                """,
                (cid,),
            )
            context["blocks"] = [dict(r) for r in cur.fetchall()]
        cur.execute(f"RELEASE SAVEPOINT {savepoint}")
    except Exception as exc:
        logger.warning("fetch_sibling_context failed for OMNI-%s: %s", cid, exc)
        try:
            cur.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            cur.execute(f"RELEASE SAVEPOINT {savepoint}")
        except Exception as rb_exc:
            logger.warning("fetch_sibling_context savepoint rollback failed for OMNI-%s: %s", cid, rb_exc)
    return context


def _build_sibling_context_section(sibling_context: Optional[dict]) -> str:
    if not sibling_context:
        return ""
    siblings = sibling_context.get("siblings") or []
    depends_on = sibling_context.get("depends_on") or []
    blocks = sibling_context.get("blocks") or []
    if not (siblings or depends_on or blocks):
        return ""
    lines = ["## Active Sibling & Dependency Context"]
    if siblings:
        lines.append("- **Active sibling cards (same domain):**")
        for s in siblings:
            who = f" (@{s['assignee']})" if s.get("assignee") else ""
            lines.append(f"  - `OMNI-{s['id']}` [{s.get('status', '?')}]{who} — {s.get('title', '')}")
    if depends_on:
        lines.append("- **Depends on:**")
        for d in depends_on:
            lines.append(f"  - `OMNI-{d['id']}` [{d.get('status', '?')}] — {d.get('title', '')}")
    if blocks:
        lines.append("- **Blocks downstream:**")
        for b_card in blocks:
            lines.append(f"  - `OMNI-{b_card['id']}` [{b_card.get('status', '?')}] — {b_card.get('title', '')}")
    return "\n".join(lines)


def build_prompt(
    card: dict,
    *,
    worktree: Path,
    branch: str,
    repo_root: Path,
    agent_id: Optional[str] = None,
    profile: Optional[str] = None,
    sibling_context: Optional[dict] = None,
) -> str:
    """Compose a structured, concrete engineering brief from a board card (never a vague prompt)."""
    resolved_profile = resolve_profile(card, profile, repo_root=repo_root)
    cid = card["id"]
    card_key = f"OMNI-{cid}"
    title = (card.get("title") or "").strip()
    body = (card.get("body") or "").strip()
    scope = card.get("scope") or "base"
    domain = card.get("domain")
    labels = card.get("labels") or []
    metadata = card.get("metadata") or {}
    priority = card.get("priority", 3)
    review_tier = card.get("review_tier") or "auto"
    target_harness = card.get("target_harness") or "(explicit dispatch)"
    trailer_agent = agent_id or "<OMNI_AGENT>"

    criteria_block = body if body else (
        "No card body was recorded. Inspect the card history (`core/bin/omni-board show "
        f"{cid}`) and confirm exact scope and acceptance criteria before modifying files."
    )

    meta_lines = [
        f"- Card: {card_key}",
        f"- Title: {title}",
        f"- Scope: {scope}",
    ]
    if domain:
        meta_lines.append(f"- Domain: {domain}")
    if labels:
        meta_lines.append(f"- Labels: {', '.join(labels)}")
    if metadata:
        meta_lines.append(f"- Metadata: {json.dumps(metadata, ensure_ascii=False, sort_keys=True)}")
    meta_lines.extend([
        f"- Priority: p{priority}",
        f"- Review Tier: {review_tier}",
        f"- Target Harness: {target_harness}",
    ])

    lines = [
        f"# Engineering Brief: {card_key} — {title}",
        "",
        "## Card Metadata",
        *meta_lines,
        "",
        "## Workspace & Git Contract",
        f"- Repository Root: {repo_root}",
        f"- Isolated Worktree: {worktree}",
        f"- Target Branch: {branch}",
        "- Work ONLY inside the isolated worktree above. Never edit `$OMNI_ROOT` in place. Run `launchctl` only on the production forgery, and only for a deploy, migration, or restart the owner approved. Never read or write the owner's personal test instance.",
        "- Read `AGENTS.md` and `.agents/skills/omni-change/SKILL.md` before making changes.",
        "- Keep changes strictly within this card's scope.",
        "",
        "## Objective & Acceptance Criteria",
        criteria_block,
        "",
        "## Required Verification & Commit Trailers",
        "1. Run the relevant test suites for all touched components (for `core/`, run pytest with `PYTHONPATH=\"$PWD\"` inside `<worktree>/core` so imports resolve from this worktree).",
        "2. Verify base hygiene is clean: `python3 scripts/hygiene.py`",
        "3. End every commit message with required trailers:",
        "   ```",
        f"   Card: {card_key}",
        f"   Agent: {trailer_agent}",
        "   ```",
        "4. Verify commit trailers: `python3 scripts/check_trailers.py origin/main..HEAD`",
        f"5. Record exact test results on the card: `core/bin/omni-board comment {cid} \"<exact test output>\"`",
        f"6. Push `{branch}` and move the card to review: `core/bin/omni-board move {cid} review --note \"<summary>\"`",
    ]
    context_block = _build_sibling_context_section(sibling_context)
    if context_block:
        lines.extend(["", context_block])
    if resolved_profile != "default":
        lines.extend(["", build_scoped_profile_section(resolved_profile, repo_root)])
    else:
        canon_dom = _canonical_domain(domain)
        rules_path = _resolve_unfenced_folder_rules(canon_dom, repo_root)
        if rules_path:
            lines.extend([
                "",
                f"## Domain Guidance (`{canon_dom}`, unfenced)",
                f"- Read `{rules_path}` for domain invariants and boundaries (no `OMNI_SCOPE` fence applied).",
            ])
    return "\n".join(lines) + "\n"


def build_launch(
    harness: str,
    prompt: str,
    *,
    worktree: Path,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    repo_root: Optional[Path] = None,
    env: Optional[dict] = None,
    home: Optional[Path] = None,
    profile: Optional[str] = None,
    approve: bool = False,
) -> DispatchPlan:
    """Build a secret-free launch plan (argv, OMNI_AGENT/OMNI_SCOPE env, cwd, availability) for a harness."""
    if harness not in HARNESSES:
        raise DispatchError(
            f"unknown harness {harness!r}; expected one of {', '.join(DISPATCH_HARNESSES)}"
        )
    resolved_profile = _normalize_profile(profile, repo_root=repo_root)
    spec = HARNESSES[harness]
    wt = Path(worktree).expanduser()
    check_not_live_instance(wt, home=home)

    resolved_agent = agent_id or spec.default_agent
    binary = resolve_harness_bin(harness, repo_root=repo_root, env=env, home=home)
    launch_env = {"OMNI_AGENT": resolved_agent}
    if resolved_profile in FENCED_PROFILES:
        launch_env["OMNI_SCOPE"] = resolved_profile

    if harness == "antigravity":
        scope_note = f" and OMNI_SCOPE={resolved_profile}" if resolved_profile in FENCED_PROFILES else ""
        handoff = {
            "harness": "antigravity",
            "agent_id": resolved_agent,
            "profile": resolved_profile,
            "env": dict(launch_env),
            "worktree": str(wt),
            "binary": binary,
            "prompt": prompt,
            "instructions": (
                "Open or target the worktree in Antigravity IDE/CLI with "
                f"OMNI_AGENT={resolved_agent}{scope_note} and pass the structured prompt."
            ),
        }
        return DispatchPlan(
            harness=harness,
            agent_id=resolved_agent,
            cwd=str(wt),
            argv=[],
            env=launch_env,
            prompt=prompt,
            available=True,
            mode="handoff",
            binary=binary,
            handoff=handoff,
            profile=resolved_profile,
        )

    cmd = binary or spec.bin_names[0]
    if harness == "claude-code":
        argv = [cmd, "-p", prompt]
        if model:
            argv += ["--model", model]
    elif harness == "codex":
        argv = [cmd, "exec"]
        if model:
            argv += ["-m", model]
        argv.append(prompt)
    elif harness == "opencode":
        argv = [cmd, "run", "--agent", "omni-dev"]
        if model:
            argv += ["-m", model]
        argv.append(prompt)
    elif harness == "pi":
        # Auto-approve is opt-in, same as running the harness (`--execute --approve`).
        if provider and not model:
            raise DispatchError("--provider requires --model for pi")
        argv = [cmd, "-p"]
        if approve:
            argv.append("--approve")
        if provider and model:
            argv += ["--provider", provider]
        if model:
            argv += ["--model", model]
        argv.append(prompt)
    elif harness == "dsh":
        argv = [cmd, "-p", prompt]
        if model:
            argv += ["--model", model]
    else:  # pragma: no cover - guarded by HARNESSES membership above
        raise DispatchError(f"unsupported harness {harness!r}")

    available = binary is not None
    reason = None if available else (
        f"harness {harness!r} is not installed (checked {spec.env_override}, local harnesses, and PATH)"
    )
    return DispatchPlan(
        harness=harness,
        agent_id=resolved_agent,
        cwd=str(wt),
        argv=argv,
        env=launch_env,
        prompt=prompt,
        available=available,
        mode="cli",
        binary=binary,
        unavailable_reason=reason,
        profile=resolved_profile,
    )


def _env_file_secret_keys(env_map: dict, home: Optional[Path] = None) -> set[str]:
    """Read key names (never values) from $OMNI_ENV_DIR/*.env so they are stripped from child harnesses."""
    home_dir = Path(home).expanduser() if home is not None else Path.home()
    env_dir = Path(env_map.get("OMNI_ENV_DIR") or (home_dir / ".config" / "omni")).expanduser()
    keys: set[str] = set()
    if not env_dir.is_dir():
        return keys
    for path in sorted(env_dir.glob("*.env")):
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith("export "):
                    stripped = stripped[len("export "):].strip()
                if "=" in stripped:
                    key = stripped.split("=", 1)[0].strip()
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                        keys.add(key)
        except OSError:
            continue
    return keys


def _matches_sensitive_env_glob(key: str) -> bool:
    upper = key.upper()
    return any(fnmatch.fnmatchcase(upper, pattern) for pattern in _SENSITIVE_ENV_GLOBS)


def _sanitized_child_env(plan_env: dict[str, str], *, home: Optional[Path] = None) -> dict[str, str]:
    """Build a child process env free of Omni machine secrets, overlaying OMNI_AGENT only."""
    blocked = set(_SENSITIVE_ENV_KEYS) | _env_file_secret_keys(os.environ, home=home)
    blocked.update(key for key in os.environ if _matches_sensitive_env_glob(key))
    blocked -= _CHILD_ENV_ALLOW
    child = {k: v for k, v in os.environ.items() if k not in blocked}
    child.update(plan_env)
    return child


def _prepare_worktree(repo_root: Path, worktree: Path, branch: str, base_ref: str) -> bool:
    """Create or reuse an isolated worktree for a card. Returns True if newly created."""
    if worktree.exists():
        if not worktree.is_dir():
            raise DispatchError(f"worktree path exists and is not a directory: {worktree}")
        return False

    worktree.parent.mkdir(parents=True, exist_ok=True)
    branch_exists = subprocess.run(
        ["git", "-C", str(repo_root), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True,
        check=False,
    ).returncode == 0

    if branch_exists:
        cmd = ["git", "-C", str(repo_root), "worktree", "add", str(worktree), branch]
    else:
        resolved_base = base_ref
        has_base = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", base_ref],
            capture_output=True,
            check=False,
        ).returncode == 0
        if not has_base:
            resolved_base = "HEAD"
        cmd = ["git", "-C", str(repo_root), "worktree", "add", "-b", branch, str(worktree), resolved_base]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        msg = detail[0] if detail else f"git exited {proc.returncode}"
        raise DispatchError(f"could not create worktree {worktree}: {msg}")
    return True


def dispatch_card(
    card_ref,
    *,
    harness: Optional[str] = None,
    repo_root: Path,
    worktrees_dir: Path,
    board_url: Optional[str] = None,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    base_ref: str = "origin/main",
    dry_run: bool = True,
    execute: bool = False,
    home: Optional[Path] = None,
    profile: Optional[str] = None,
    approve: bool = False,
) -> DispatchPlan:
    """Verify card + dependencies, prepare/plan isolated worktree, and build/execute harness dispatch."""
    repo = Path(repo_root).expanduser()
    explicit_profile = _normalize_profile(profile, repo_root=repo) if profile is not None else None
    wt_root = Path(worktrees_dir).expanduser()
    check_not_live_instance(repo, home=home)

    cid = board.card_id(card_ref)
    sibling_context: dict = {}
    con = _connect(board_url)
    try:
        with con:
            with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM board.cards WHERE id = %s", (cid,))
                row = cur.fetchone()
                if not row:
                    raise DispatchError(f"no card OMNI-{cid}")
                card = dict(row)
                if card["status"] in ("done", "dropped"):
                    raise DispatchError(f"OMNI-{cid} is {card['status']} and cannot be dispatched")
                blocking = unfinished_dependencies(cur, cid)
                if blocking:
                    names = ", ".join(f"OMNI-{d}" for d in blocking)
                    raise DispatchError(f"OMNI-{cid} is blocked by unfinished dependencies: {names}")
                sibling_context = fetch_sibling_context(cur, cid, card.get("domain"))
    except psycopg2.errors.UndefinedTable:
        raise DispatchError("the board has no tables yet: run `omni board migrate`") from None
    finally:
        con.close()

    chosen = harness or card.get("target_harness")
    if not chosen:
        raise DispatchError(
            f"OMNI-{cid} has no target_harness; pass --harness or run "
            f"`omni dispatch delegate {cid} --harness <harness>`"
        )
    if chosen == "human":
        raise DispatchError(
            f"OMNI-{cid} is delegated to 'human' and cannot be dispatched to a coding harness"
        )
    if chosen not in HARNESSES:
        raise DispatchError(
            f"unknown harness {chosen!r}; expected one of {', '.join(DISPATCH_HARNESSES)}"
        )

    resolved_profile = resolve_profile(card, explicit_profile, repo_root=repo)
    resolved_agent = agent_id or HARNESSES[chosen].default_agent
    branch = default_branch_name(card, agent_id=resolved_agent, profile=resolved_profile, repo_root=repo)
    worktree = wt_root / f"omni-{cid}"
    check_not_live_instance(worktree, home=home)

    effective_dry_run = False if execute else dry_run
    worktree_created = False
    if not effective_dry_run:
        worktree_created = _prepare_worktree(repo, worktree, branch, base_ref)

    prompt = build_prompt(
        card,
        worktree=worktree,
        branch=branch,
        repo_root=repo,
        agent_id=resolved_agent,
        profile=resolved_profile,
        sibling_context=sibling_context,
    )
    base_plan = build_launch(
        chosen,
        prompt,
        worktree=worktree,
        agent_id=resolved_agent,
        model=model,
        provider=provider,
        repo_root=repo,
        home=home,
        profile=resolved_profile,
        approve=approve,
    )

    executed = False
    exit_code: Optional[int] = None
    if execute:
        if base_plan.mode != "handoff":
            if not base_plan.available:
                raise DispatchError(
                    base_plan.unavailable_reason or f"harness {chosen!r} is not installed"
                )
            child_env = _sanitized_child_env(base_plan.env, home=home)
            proc = subprocess.run(base_plan.argv, cwd=base_plan.cwd, env=child_env, check=False)
            executed = True
            exit_code = proc.returncode

    return DispatchPlan(
        harness=base_plan.harness,
        agent_id=base_plan.agent_id,
        cwd=base_plan.cwd,
        argv=base_plan.argv,
        env=base_plan.env,
        prompt=base_plan.prompt,
        available=base_plan.available,
        mode=base_plan.mode,
        binary=base_plan.binary,
        unavailable_reason=base_plan.unavailable_reason,
        handoff=base_plan.handoff,
        card_id=cid,
        card_key=f"OMNI-{cid}",
        branch=branch,
        worktree=str(worktree),
        worktree_created=worktree_created,
        review_tier=card.get("review_tier") or "auto",
        dry_run=effective_dry_run,
        executed=executed,
        exit_code=exit_code,
        profile=base_plan.profile,
        domain=card.get("domain"),
    )


# ---------------------------------------------------------------- command line (`omni dispatch ...`)

def _default_repo_root() -> Path:
    top = _git_output(Path.cwd(), "rev-parse", "--show-toplevel")
    if top:
        return Path(top)
    return Path(__file__).resolve().parents[2]


def _default_worktrees_dir(repo_root: Path) -> Path:
    override = (os.environ.get("OMNI_WORKTREES_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    return repo_root.parent / "omni-worktrees"


def add_arguments(p: argparse.ArgumentParser) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")
    sub = p.add_subparsers(dest="dispatch_cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *a, **k: _add(*a, parents=[common], **k)

    dl = sub.add_parser("delegate", help="assign target_harness and optional review_tier to a card")
    dl.add_argument("card")
    dl.add_argument("--harness", required=True, choices=TARGET_HARNESSES)
    dl.add_argument("--review-tier", choices=REVIEW_TIERS, default=None)

    hs = sub.add_parser("harnesses", help="list configured coding harnesses and availability")
    hs.add_argument("--repo-root", type=Path, default=None)

    for cmd_name, help_text in (
        ("plan", "preview structured worktree + command plan for a card (no side effects)"),
        ("run", "dispatch a card to its target harness (dry-run by default; pass --execute to run)"),
    ):
        sp = sub.add_parser(cmd_name, help=help_text)
        sp.add_argument("card")
        sp.add_argument("--harness", choices=DISPATCH_HARNESSES, default=None)
        sp.add_argument("--agent", default=None, help="override OMNI_AGENT identity")
        sp.add_argument("--model", default=None, help="optional model override")
        sp.add_argument("--provider", default=None, help="optional provider override (requires --model for pi)")
        sp.add_argument(
            "--profile",
            default=None,
            help="scoped agent profile (default: auto-select matching manifest scope for card domain, else default)",
        )
        sp.add_argument("--repo-root", type=Path, default=None)
        sp.add_argument("--worktrees-dir", type=Path, default=None)
        sp.add_argument("--base-ref", default="origin/main")
        if cmd_name == "run":
            sp.add_argument(
                "--execute",
                action="store_true",
                help="create/reuse worktree and invoke harness (defaults to safe dry-run)",
            )
            sp.add_argument(
                "--approve",
                action="store_true",
                help="opt in to harness auto-approve (pi adds --approve only when this is set)",
            )


def _print_plan(plan: DispatchPlan, as_json: bool) -> None:
    if as_json:
        print(json.dumps(plan.to_dict(), default=str, indent=2))
        return
    status = "available" if plan.available else f"UNAVAILABLE ({plan.unavailable_reason})"
    mode_tag = "DRY-RUN" if plan.dry_run else ("EXECUTED" if plan.executed else "PREPARED")
    print(f"[{mode_tag}] {plan.card_key} -> {plan.harness} ({status})")
    print(f"  agent:       OMNI_AGENT={plan.agent_id}")
    if plan.domain:
        print(f"  domain:      {plan.domain}")
    if plan.profile != "default":
        print(f"  profile:     {plan.profile} (OMNI_SCOPE={plan.env.get('OMNI_SCOPE', '-')})")
    print(f"  branch:      {plan.branch}")
    print(f"  worktree:    {plan.worktree}")
    print(f"  review_tier: {plan.review_tier}")
    if plan.mode == "handoff":
        print("  mode:        handoff (Antigravity IDE/CLI)")
        print("  prompt:\n" + plan.prompt)
    else:
        preview = " ".join(
            shlex.quote(a if len(a) < 80 else a[:77] + "...") for a in plan.argv
        )
        print(f"  argv:        {preview}")


def run(opts) -> int:
    try:
        cmd = opts.dispatch_cmd
        if cmd == "delegate":
            card = delegate(
                None,
                opts.card,
                opts.harness,
                review_tier=opts.review_tier,
            )
            if opts.json:
                print(json.dumps(card, default=str, indent=2))
            else:
                print(
                    f"OMNI-{card['id']} delegated to {card['target_harness']} "
                    f"(review_tier={card['review_tier']})"
                )
            return 0

        if cmd == "harnesses":
            repo = opts.repo_root or _default_repo_root()
            rows = list_harnesses(repo_root=repo)
            if opts.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    state = "ok" if row["available"] else "MISSING"
                    where = row["binary"] or (row["mode"] if row["mode"] == "handoff" else "-")
                    print(f"{row['harness']:<13} {state:<8} {row['default_agent']:<19} {where}")
            return 0

        if cmd in ("plan", "run"):
            repo = opts.repo_root or _default_repo_root()
            wt_dir = opts.worktrees_dir or _default_worktrees_dir(repo)
            do_execute = bool(getattr(opts, "execute", False)) if cmd == "run" else False
            do_approve = bool(getattr(opts, "approve", False)) if cmd == "run" else False
            plan = dispatch_card(
                opts.card,
                harness=opts.harness,
                repo_root=repo,
                worktrees_dir=wt_dir,
                agent_id=opts.agent,
                model=opts.model,
                provider=opts.provider,
                base_ref=opts.base_ref,
                dry_run=not do_execute,
                execute=do_execute,
                profile=getattr(opts, "profile", None),
                approve=do_approve,
            )
            _print_plan(plan, opts.json)
            if plan.executed and plan.exit_code is not None:
                return plan.exit_code
            return 0

        raise DispatchError(f"unknown dispatch command {cmd}")
    except (DispatchError, BoardError) as exc:
        print(f"omni dispatch: {exc}", file=sys.stderr)
        return 2

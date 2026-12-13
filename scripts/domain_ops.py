#!/usr/bin/env python3
"""Reusable path-to-domain resolver and scope-fence checker for Omni Dev.

Reads domain manifests from ``.agents/agents/<domain>/manifest.yaml`` (starting with
``soul-tree``) plus built-in path groups for ``odin-classifier``, ``atma-app``, and
``core-platform`` so path globs are defined once and shared across CI, review gates,
and local git hooks.

Stdlib-only (Python 3.9+ compatible; uses PyYAML when installed, with a deterministic
stdlib YAML parser fallback).

CLI usage:
    python3 scripts/domain_ops.py domains [--repo PATH] [--json] PATH ...
    python3 scripts/domain_ops.py fence --domain soul-tree [--repo PATH] [--json] PATH ...
    python3 scripts/domain_ops.py globs --domain soul-tree [--repo PATH] [--json]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping

try:
    import yaml as _yaml  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - stdlib fallback tested explicitly
    _yaml = None

# Fallback Soul Tree globs used only when `.agents/agents/soul-tree/manifest.yaml` is absent
# (for example, in minimal unit-test repositories).
DEFAULT_SOUL_TREE_ALLOWED_GLOBS: tuple[str, ...] = (
    "atma/soul_tree/**",
    "atma/api/utils/classifiers/benchmark*.json",
    "atma/api/tests/test_soul_tree_*.py",
    ".agents/skills/atma-soul-tree/**",
    ".agents/skills/soul-tree-*/**",
    ".agents/agents/soul-tree/**",
    ".agents/plugins/omni-soul-tree/**",
)

DEFAULT_SOUL_TREE_DENIED_GLOBS: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "atma/soul_tree/AGENTS.md",
    "docs/**",
    "scripts/**",
    "core/**",
    "atma/api/utils/classifiers/*.py",
    "atma/api/main.py",
    "atma/api/migrations/**",
    ".env",
    "**/*.env",
)

# Ordered built-in domain path groups (checked after manifest-backed domains).
BUILTIN_DOMAIN_GLOBS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "odin-classifier",
        (
            "atma/api/utils/classifiers/*.py",
            "atma/api/utils/classifiers/**/*.py",
            "classify/**",
            "scripts/atma-classify",
            "scripts/atma-train",
            "scripts/atma-distill",
            "scripts/atma-bakeoff",
            "scripts/classifier.py",
            "scripts/nlp_assets.py",
            "atma/api/tests/test_classifier*.py",
            "atma/api/tests/test_hierarchical_classifier*.py",
            "atma/api/tests/test_distill*.py",
            "atma/api/tests/test_odin*.py",
            "atma/api/tests/test_semantic*.py",
        ),
    ),
    (
        "atma-app",
        (
            "atma/**",
        ),
    ),
    (
        "core-platform",
        (
            "core/**",
            "lib/**",
            "scripts/**",
            "omni-sdlc/**",
            ".github/**",
            "tests/**",
            "docs/**",
            ".agents/**",
            "AGENTS.md",
            "CLAUDE.md",
            "install.sh",
        ),
    ),
)


def default_repo_root() -> Path:
    """Return the repository root containing this script."""
    return Path(__file__).resolve().parents[1]


def normalize_path(path: str) -> str:
    """Normalize a repository-relative path to forward slashes without leading ``./``."""
    normalized = str(path).replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def glob_match(rel_path: str, pattern: str) -> bool:
    """Match ``rel_path`` against a repo glob supporting ``**``, ``*``, and ``?``."""
    p = normalize_path(pattern)
    if not p:
        return False
    out = ["^"]
    i, n = 0, len(p)
    while i < n:
        if p[i : i + 3] == "**/":
            out.append("(?:.+/)?")
            i += 3
        elif p[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif p[i] == "*":
            out.append("[^/]*")
            i += 1
        elif p[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(p[i]))
            i += 1
    out.append("$")
    return bool(re.match("".join(out), normalize_path(rel_path)))


def _parse_manifest_stdlib(text: str) -> dict[str, Any]:
    """Parse top-level scalar and string-list fields from a domain manifest YAML without PyYAML."""
    result: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        is_top_level = not raw.startswith((" ", "\t"))
        if is_top_level and ":" in stripped:
            key, _, val = stripped.partition(":")
            key = key.strip()
            val = val.strip()
            if val == "" or val in (">", ">-", "|", "|-"):
                if key in ("allowed_globs", "denied_globs", "forbidden_commands", "verification_cmds"):
                    result[key] = []
                    current_list_key = key
                else:
                    current_list_key = None
            else:
                current_list_key = None
                result[key] = val.strip('"').strip("'")
            continue
        if current_list_key and stripped.startswith("-"):
            item = stripped[1:].strip().strip('"').strip("'")
            if item:
                result.setdefault(current_list_key, []).append(item)
    return result


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if _yaml is not None:
        parsed = _yaml.safe_load(text)
        if isinstance(parsed, Mapping):
            return dict(parsed)
    return _parse_manifest_stdlib(text)


# Domain aliases (e.g. legacy or shorthand names mapped to canonical manifest scopes).
DOMAIN_ALIASES: dict[str, str] = {
    "omni": "platform",
}

# Deterministic precedence rank for manifest-backed domains:
# soul-tree -> odin -> atma -> custom domains -> platform.
_DOMAIN_PRECEDENCE: dict[str, tuple[int, str]] = {
    "soul-tree": (0, "soul-tree"),
    "odin": (1, "odin"),
    "atma": (2, "atma"),
    "platform": (4, "platform"),
}


def resolve_domain_alias(domain: str) -> str:
    """Resolve known domain aliases (e.g. ``omni`` -> ``platform``)."""
    cleaned = str(domain or "").strip().lower()
    return DOMAIN_ALIASES.get(cleaned, cleaned)


def load_manifest_scope(repo_root: Path | None, domain: str) -> dict[str, Any] | None:
    """Load scope globs and metadata from ``.agents/agents/<domain>/manifest.yaml`` if present."""
    if repo_root is None:
        return None
    canonical = resolve_domain_alias(domain)
    manifest = Path(repo_root) / ".agents" / "agents" / canonical / "manifest.yaml"
    if not manifest.is_file():
        return None
    data = _load_yaml_mapping(manifest)
    allowed = [str(g).strip() for g in (data.get("allowed_globs") or []) if str(g).strip()]
    denied = [str(g).strip() for g in (data.get("denied_globs") or []) if str(g).strip()]
    return {
        "domain": str(data.get("scope") or data.get("name") or canonical).strip() or canonical,
        "manifest_path": str(manifest),
        "allowed_globs": allowed,
        "denied_globs": denied,
        "fence_mode": str(data.get("fence_mode") or "allow_and_deny").strip().lower(),
        "folder_rules": data.get("folder_rules"),
        "drift_policy": data.get("drift_policy"),
        "plugin_root": data.get("plugin_root"),
        "verification_cmds": [str(c).strip() for c in (data.get("verification_cmds") or []) if str(c).strip()],
    }


def discover_manifest_domains(repo_root: Path | None) -> dict[str, dict[str, Any]]:
    """Discover all domain scopes declared under ``.agents/agents/*/manifest.yaml``."""
    scopes: dict[str, dict[str, Any]] = {}
    if repo_root is None:
        return scopes
    agents_dir = Path(repo_root) / ".agents" / "agents"
    if not agents_dir.is_dir():
        return scopes
    for manifest in sorted(agents_dir.glob("*/manifest.yaml")):
        domain_dir = manifest.parent.name
        scope = load_manifest_scope(repo_root, domain_dir)
        if scope is not None:
            scopes[scope["domain"]] = scope
    return scopes


def get_domain_scope(domain: str, *, repo_root: Path | None = None) -> dict[str, Any]:
    """Return ``allowed_globs`` and ``denied_globs`` for ``domain`` (resolving aliases)."""
    canonical = resolve_domain_alias(domain)
    root = Path(repo_root) if repo_root is not None else default_repo_root()
    manifest_scope = load_manifest_scope(root, canonical)
    if manifest_scope is not None:
        return manifest_scope

    if canonical == "soul-tree":
        return {
            "domain": "soul-tree",
            "manifest_path": None,
            "allowed_globs": list(DEFAULT_SOUL_TREE_ALLOWED_GLOBS),
            "denied_globs": list(DEFAULT_SOUL_TREE_DENIED_GLOBS),
            "fence_mode": "allow_and_deny",
            "folder_rules": "atma/soul_tree/AGENTS.md",
            "drift_policy": "atma/soul_tree/drift_policy.yaml",
            "plugin_root": ".agents/plugins/omni-soul-tree",
            "verification_cmds": [],
        }

    for name, globs in BUILTIN_DOMAIN_GLOBS:
        if name == canonical:
            return {
                "domain": name,
                "manifest_path": None,
                "allowed_globs": list(globs),
                "denied_globs": [],
                "fence_mode": "allow_and_deny",
                "folder_rules": None,
                "drift_policy": None,
                "plugin_root": None,
                "verification_cmds": [],
            }

    raise KeyError(f"Unknown domain: {domain!r}")


def _ordered_domain_rules(repo_root: Path | None) -> list[tuple[str, tuple[str, ...]]]:
    """Build ordered (domain, globs) rules: soul-tree -> odin -> atma -> custom -> platform, then built-ins."""
    rules: list[tuple[str, tuple[str, ...]]] = []
    seen: set[str] = set()

    manifests = discover_manifest_domains(repo_root)
    manifest_order = sorted(
        manifests.keys(),
        key=lambda d: _DOMAIN_PRECEDENCE.get(d, (3, d)),
    )
    for name in manifest_order:
        allowed = tuple(manifests[name].get("allowed_globs") or ())
        if allowed:
            rules.append((name, allowed))
            seen.add(name)

    if "soul-tree" not in seen:
        rules.insert(0, ("soul-tree", DEFAULT_SOUL_TREE_ALLOWED_GLOBS))
        seen.add("soul-tree")

    for name, globs in BUILTIN_DOMAIN_GLOBS:
        if name not in seen:
            rules.append((name, globs))
            seen.add(name)

    return rules


def resolve_path_domain(path: str, *, repo_root: Path | None = None) -> str:
    """Resolve a single repository-relative path to its owning domain name."""
    norm = normalize_path(path)
    root = Path(repo_root) if repo_root is not None else default_repo_root()
    for domain, globs in _ordered_domain_rules(root):
        if any(glob_match(norm, pattern) for pattern in globs):
            return domain
    return "other"


def classify_paths_by_domain(
    paths: Iterable[str],
    *,
    repo_root: Path | None = None,
) -> dict[str, list[str]]:
    """Group paths by resolved domain name (sorted deterministically)."""
    grouped: dict[str, list[str]] = {}
    root = Path(repo_root) if repo_root is not None else default_repo_root()
    rules = _ordered_domain_rules(root)
    for raw in sorted({normalize_path(p) for p in paths if str(p).strip()}):
        matched = "other"
        for domain, globs in rules:
            if any(glob_match(raw, pattern) for pattern in globs):
                matched = domain
                break
        grouped.setdefault(matched, []).append(raw)
    return dict(sorted(grouped.items()))


def resolve_domains(paths: Iterable[str], *, repo_root: Path | None = None) -> list[str]:
    """Return the sorted unique list of domains touched by ``paths``."""
    return sorted(classify_paths_by_domain(paths, repo_root=repo_root).keys())


def check_scope_fence(
    paths: Iterable[str],
    *,
    domain: str = "soul-tree",
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Verify ``paths`` respect ``domain``'s manifest fence mode (``allow_and_deny``, ``deny_only``, or ``none``)."""
    scope = get_domain_scope(domain, repo_root=repo_root)
    allowed = scope["allowed_globs"]
    denied = scope["denied_globs"]
    fence_mode = str(scope.get("fence_mode") or "allow_and_deny").strip().lower()
    normalized = sorted({normalize_path(p) for p in paths if str(p).strip()})

    violations: list[str] = []
    if fence_mode == "none":
        violations = []
    elif fence_mode == "deny_only":
        for path in normalized:
            if any(glob_match(path, d) for d in denied):
                violations.append(path)
    else:
        for path in normalized:
            if any(glob_match(path, d) for d in denied) or not any(glob_match(path, a) for a in allowed):
                violations.append(path)

    return {
        "domain": scope["domain"],
        "manifest_path": scope.get("manifest_path"),
        "fence_mode": fence_mode,
        "allowed": len(violations) == 0,
        "violations": violations,
        "checked_files": normalized,
        "allowed_globs": allowed,
        "denied_globs": denied,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Domain path resolver and scope-fence checker.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dom = sub.add_parser("domains", help="Resolve paths to their owning domains.")
    p_dom.add_argument("paths", nargs="*", help="Repo-relative paths to classify.")
    p_dom.add_argument("--repo", type=Path, default=None, help="Repository root path.")
    p_dom.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    p_fence = sub.add_parser("fence", help="Verify paths stay inside a domain's manifest fence.")
    p_fence.add_argument("--domain", default="soul-tree", help="Domain name (default: soul-tree).")
    p_fence.add_argument("--repo", type=Path, default=None, help="Repository root path.")
    p_fence.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_fence.add_argument("paths", nargs="*", help="Repo-relative paths to check.")

    p_globs = sub.add_parser("globs", help="Print resolved allowed/denied globs for a domain.")
    p_globs.add_argument("--domain", default="soul-tree", help="Domain name (default: soul-tree).")
    p_globs.add_argument("--repo", type=Path, default=None, help="Repository root path.")
    p_globs.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    args = parser.parse_args(argv)
    repo_root = args.repo.resolve() if args.repo is not None else default_repo_root()

    if args.cmd == "domains":
        by_domain = classify_paths_by_domain(args.paths, repo_root=repo_root)
        payload = {"domains": sorted(by_domain.keys()), "by_domain": by_domain}
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            for dom, items in by_domain.items():
                print(f"{dom}: {', '.join(items)}")
        return 0

    if args.cmd == "globs":
        try:
            scope = get_domain_scope(args.domain, repo_root=repo_root)
        except KeyError as exc:
            print(f"domain_ops: {exc}", file=sys.stderr)
            return 2
        if args.as_json:
            print(json.dumps(scope, indent=2))
        else:
            for g in scope["allowed_globs"]:
                print(g)
        return 0

    if args.cmd == "fence":
        try:
            res = check_scope_fence(args.paths, domain=args.domain, repo_root=repo_root)
        except KeyError as exc:
            print(f"domain_ops: {exc}", file=sys.stderr)
            return 2
        if args.as_json:
            print(json.dumps(res, indent=2))
        elif not res["allowed"]:
            label = "Soul Tree" if res["domain"] == "soul-tree" else res["domain"]
            print(
                f"domain_ops: {label} scope fence rejected out-of-scope file(s):",
                file=sys.stderr,
            )
            for item in res["violations"]:
                print(f"  - {item}", file=sys.stderr)
            print("  Allowed globs: " + ", ".join(res["allowed_globs"]), file=sys.stderr)
        return 0 if res["allowed"] else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())

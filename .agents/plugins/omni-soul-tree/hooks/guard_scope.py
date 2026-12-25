#!/usr/bin/env python3
"""PreToolUse hard-isolation scope guard for the Omni Soul Tree Agent plugin.

Enforces:
- Write/edit allowlist loaded from .agents/agents/soul-tree/manifest.yaml
- Hard denial of homes listed in OMNI_PROTECTED_HOMES, ~/.config/omni/*.env, launchctl, and direct commits to main/instance/*
- Hard denial of shell write/mutation commands targeting out-of-scope paths
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any, Mapping, Optional, Sequence

DEFAULT_ALLOWED_GLOBS: tuple[str, ...] = (
    "atma/soul_tree/**",
    "atma/api/utils/classifiers/benchmark*.json",
    "atma/api/tests/test_soul_tree_*.py",
    ".agents/skills/atma-soul-tree/**",
    ".agents/skills/soul-tree-*/**",
    ".agents/agents/soul-tree/**",
    ".agents/plugins/omni-soul-tree/**",
)

DEFAULT_DENIED_GLOBS: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "atma/soul_tree/AGENTS.md",
    "docs/**",
    "scripts/**",
    "core/**",
    "atma/api/utils/classifiers/*.py",
    "atma/api/main.py",
    "atma/api/utils/dharma.py",
    "atma/api/utils/skill_tree.py",
    "atma/api/migrations/**",
    ".env",
    "**/*.env",
)

_PROTECTED_HOMES_UNSET = (
    "Soul Tree scope guard: OMNI_PROTECTED_HOMES is unset. "
    "Set it to a colon- or comma-separated list of protected home paths before this agent runs."
)
_OMNI_ENV_RE = re.compile(
    r"(?i)(?:\.config/omni(?:/[^\s'\"]*\.env|/|\b)|OMNI_ENV_DIR\b|\.env(?:\b|$))"
)
_LAUNCHCTL_RE = re.compile(r"(?:^|[;&|(\s])launchctl(?:\s|$)")
_DIRECT_MAIN_COMMIT_RE = re.compile(
    r"\bgit\b[^\n;&|]*\b(?:checkout|switch)\s+(?:-B\s+)?(?:main|instance/\S+)[^\n]*\bgit\b[^\n;&|]*\bcommit\b"
)
_PUSH_PROTECTED_RE = re.compile(
    r"\bgit\b[^\n;&|]*\bpush\b[^\n;&|]*(?:\bmain\b|\bmaster\b|\binstance/)"
)
_OVERRIDE_ENV_RE = re.compile(r"\b(?:OMNI_ALLOW_DIRECT_COMMIT|OMNI_ALLOW_OUT_OF_SCOPE)\s*=\s*1\b")
_SHELL_MUTATORS = frozenset({"rm", "mv", "cp", "touch", "truncate", "chmod", "chown"})


def _extract_shell_redir_targets(command: str) -> list[str]:
    """Extract output redirection targets (`>`, `>>`, `>|`) outside single/double quotes."""
    targets: list[str] = []
    i = 0
    n = len(command)
    in_single = False
    in_double = False

    while i < n:
        ch = command[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue

        if ch == ">":
            # Skip `>&fd` or `>&-` fd duplications; advance past `>>` or `>|`
            i += 1
            if i < n and command[i] in (">", "|"):
                i += 1
            elif i < n and command[i] == "&":
                i += 1
                continue

            while i < n and command[i] in (" ", "\t"):
                i += 1
            if i >= n:
                break

            buf: list[str] = []
            t_single = False
            t_double = False
            while i < n:
                c = command[i]
                if t_single:
                    if c == "'":
                        t_single = False
                    else:
                        buf.append(c)
                    i += 1
                elif t_double:
                    if c == "\\" and i + 1 < n:
                        buf.append(command[i + 1])
                        i += 2
                    elif c == '"':
                        t_double = False
                        i += 1
                    else:
                        buf.append(c)
                        i += 1
                else:
                    if c in (" ", "\t", "\n", ";", "&", "|", ")", "("):
                        break
                    if c == "\\" and i + 1 < n:
                        buf.append(command[i + 1])
                        i += 2
                    elif c == "'":
                        t_single = True
                        i += 1
                    elif c == '"':
                        t_double = True
                        i += 1
                    else:
                        buf.append(c)
                        i += 1
            token = "".join(buf).strip()
            if token:
                targets.append(token)
            continue

        i += 1

    return targets


def _split_shell_segments(command: str) -> list[str]:
    """Split shell pipeline/list segments on unquoted `&&`, `||`, `;`, `|`, or newline."""
    segments: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(command)
    in_single = False
    in_double = False
    while i < n:
        ch = command[i]
        if in_single:
            if ch == "'":
                in_single = False
            buf.append(ch)
            i += 1
        elif in_double:
            if ch == "\\" and i + 1 < n:
                buf.append(command[i : i + 2])
                i += 2
            else:
                if ch == '"':
                    in_double = False
                buf.append(ch)
                i += 1
        else:
            if ch == "\\" and i + 1 < n:
                buf.append(command[i : i + 2])
                i += 2
            elif ch == "'":
                in_single = True
                buf.append(ch)
                i += 1
            elif ch == '"':
                in_double = True
                buf.append(ch)
                i += 1
            elif command[i : i + 2] in ("&&", "||"):
                segments.append("".join(buf))
                buf = []
                i += 2
            elif ch in (";", "|", "\n"):
                segments.append("".join(buf))
                buf = []
                i += 1
            else:
                buf.append(ch)
                i += 1
    if buf:
        segments.append("".join(buf))
    return segments


def protected_homes() -> Optional[list[str]]:
    """Homes from ``OMNI_PROTECTED_HOMES`` (colon or comma separated).

    ``None`` means the variable is unset or empty. Callers fail closed.
    """
    raw = os.environ.get("OMNI_PROTECTED_HOMES")
    if raw is None or not raw.strip():
        return None
    homes: list[str] = []
    for part in re.split(r"[:,]", raw):
        item = part.strip().rstrip("/")
        if item:
            homes.append(item)
    return homes or None


def _protected_home_regex(homes: Sequence[str]) -> re.Pattern[str]:
    parts = [re.escape(home) + r"(?:/|$|\s|['\"])" for home in homes]
    return re.compile(r"(?i)(?:^|[\s'\"=:;,])(?:" + "|".join(parts) + r")")


def _is_owner_home_path(raw_path: str, homes: Sequence[str]) -> bool:
    if not raw_path or not homes:
        return False
    stripped = raw_path.strip()
    norm = os.path.normpath(stripped)
    norm_low = norm.lower()
    for home in homes:
        if home.startswith("~"):
            low = stripped.lower()
            hlow = home.lower()
            if low == hlow or low.startswith(hlow + "/"):
                return True
            continue
        prefix = os.path.normpath(home)
        prefix_low = prefix.lower()
        if norm == prefix or norm.startswith(prefix + os.sep):
            return True
        if norm_low == prefix_low or norm_low.startswith(prefix_low + os.sep):
            return True
    return False


def _is_secret_env_path(raw_path: str) -> bool:
    norm = raw_path.replace("\\", "/")
    if "/.config/omni/" in norm or norm.endswith("/.config/omni"):
        return True
    if norm.startswith("~/.config/omni"):
        return True
    base = Path(norm).name
    if base == ".env" or base.endswith(".env"):
        return True
    return False


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob with proper recursive ``**`` support."""
    p = pattern.strip().lstrip("./")
    out: list[str] = ["^"]
    i = 0
    n = len(p)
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
    return re.compile("".join(out))


def glob_match(rel_path: str, pattern: str) -> bool:
    clean = rel_path.replace("\\", "/").lstrip("./")
    return bool(_glob_to_regex(pattern).match(clean))


def _parse_manifest_globs(manifest_path: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Parse allowed_globs and denied_globs from manifest.yaml using stdlib only."""
    if not manifest_path.is_file():
        return DEFAULT_ALLOWED_GLOBS, DEFAULT_DENIED_GLOBS
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except OSError:
        return DEFAULT_ALLOWED_GLOBS, DEFAULT_DENIED_GLOBS

    allowed: list[str] = []
    denied: list[str] = []
    section: Optional[str] = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if not raw_line.startswith((" ", "\t")) and line.endswith(":"):
            key = line[:-1].strip()
            section = key if key in ("allowed_globs", "denied_globs") else None
            continue
        if section and line.startswith("-"):
            item = line[1:].strip().strip('"').strip("'")
            if item:
                if section == "allowed_globs":
                    allowed.append(item)
                else:
                    denied.append(item)
    return (
        tuple(allowed) if allowed else DEFAULT_ALLOWED_GLOBS,
        tuple(denied) if denied else DEFAULT_DENIED_GLOBS,
    )


def find_repo_root(payload: Mapping[str, Any]) -> Optional[Path]:
    candidates: list[Path] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(Path(cwd).expanduser())
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for item in ws_paths:
            if isinstance(item, str) and item.strip():
                candidates.append(Path(item).expanduser())
    plugin_root = os.environ.get("PLUGIN_ROOT")
    if plugin_root:
        candidates.append(Path(plugin_root).expanduser())
    candidates.append(Path(__file__).resolve().parents[4])

    for cand in candidates:
        cur = cand if cand.is_dir() else cand.parent
        for parent in (cur, *cur.parents):
            if (parent / ".agents" / "agents" / "soul-tree" / "manifest.yaml").is_file():
                return parent.resolve()
            if (parent / ".git").exists():
                return parent.resolve()
    return candidates[0].resolve() if candidates else None


_IMMUTABLE_GOVERNANCE_GLOBS: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "atma/soul_tree/AGENTS.md",
)


def load_scope_rules(repo_root: Optional[Path]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    allowed, denied = DEFAULT_ALLOWED_GLOBS, DEFAULT_DENIED_GLOBS
    if repo_root is not None:
        manifest = repo_root / ".agents" / "agents" / "soul-tree" / "manifest.yaml"
        if manifest.is_file():
            allowed, denied = _parse_manifest_globs(manifest)
    merged_denied = tuple(dict.fromkeys((*denied, *_IMMUTABLE_GOVERNANCE_GLOBS)))
    return allowed, merged_denied


def is_rel_path_allowed(
    rel_path: str,
    *,
    allowed_globs: Sequence[str] = DEFAULT_ALLOWED_GLOBS,
    denied_globs: Sequence[str] = DEFAULT_DENIED_GLOBS,
) -> bool:
    clean = rel_path.replace("\\", "/").lstrip("./")
    if not clean or clean.startswith("../") or clean == "..":
        return False
    for pattern in denied_globs:
        if glob_match(clean, pattern):
            return False
    return any(glob_match(clean, pattern) for pattern in allowed_globs)


def _current_git_branch(cwd: Optional[Path]) -> str:
    if cwd is None or not cwd.exists():
        return ""
    proc = subprocess.run(
        ["git", "-C", str(cwd), "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _deny(reason: str) -> dict[str, Any]:
    return {"decision": "deny", "reason": reason}


def _allow() -> dict[str, Any]:
    return {"decision": "allow"}


def _resolve_target_rel(raw_path: str, *, cwd: Path, repo_root: Path) -> Optional[str]:
    cand = Path(raw_path).expanduser()
    if not cand.is_absolute():
        cand = cwd / cand
    resolved = cand.resolve()
    root_resolved = repo_root.resolve()
    try:
        return resolved.relative_to(root_resolved).as_posix()
    except ValueError:
        return None


def _check_write_path(
    raw_path: str,
    *,
    cwd: Path,
    repo_root: Optional[Path],
    allowed_globs: Sequence[str],
    denied_globs: Sequence[str],
    homes: Sequence[str],
) -> Optional[dict[str, Any]]:
    if not raw_path or not raw_path.strip():
        return _deny("Soul Tree scope guard: missing target file path.")
    if _is_owner_home_path(raw_path, homes):
        return _deny("Soul Tree scope guard: touching a protected home directory is forbidden.")
    if _is_secret_env_path(raw_path):
        return _deny("Soul Tree scope guard: reading or modifying .env / ~/.config/omni/*.env files is forbidden.")
    if repo_root is None:
        return _deny("Soul Tree scope guard: could not determine isolated repository root.")

    rel = _resolve_target_rel(raw_path, cwd=cwd, repo_root=repo_root)
    if rel is None:
        return _deny(
            f"Soul Tree scope guard: path {raw_path!r} is outside the isolated worktree {repo_root}."
        )
    if not is_rel_path_allowed(rel, allowed_globs=allowed_globs, denied_globs=denied_globs):
        return _deny(
            f"Soul Tree scope guard: {rel!r} is outside the Soul Tree allowlist "
            f"({', '.join(allowed_globs)})."
        )
    return None


def _extract_tool_path(args: Mapping[str, Any]) -> str:
    for key in ("Path", "path", "file_path", "TargetFile", "target_file"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _check_shell_command(
    command: str,
    *,
    cwd: Path,
    repo_root: Optional[Path],
    allowed_globs: Sequence[str],
    denied_globs: Sequence[str],
    homes: Sequence[str],
) -> dict[str, Any]:
    if _protected_home_regex(homes).search(command):
        return _deny("Soul Tree scope guard: commands referencing a protected home directory are forbidden.")
    if _OMNI_ENV_RE.search(command):
        return _deny("Soul Tree scope guard: commands accessing ~/.config/omni/*.env or .env files are forbidden.")
    if _LAUNCHCTL_RE.search(command):
        return _deny("Soul Tree scope guard: launchctl is forbidden in Soul Tree agent sessions.")
    if _OVERRIDE_ENV_RE.search(command):
        return _deny("Soul Tree scope guard: bypassing commit or scope guardrails via OMNI_ALLOW_* is forbidden.")
    if _DIRECT_MAIN_COMMIT_RE.search(command):
        return _deny("Soul Tree scope guard: direct commits on main or instance/* branches are forbidden.")
    if _PUSH_PROTECTED_RE.search(command):
        return _deny("Soul Tree scope guard: pushing directly to main/master/instance/* is forbidden.")

    # Block `git commit` if currently on main or instance/*
    if re.search(r"(?:^|[;&|(\s])git\b[^\n;&|]*\bcommit\b", command):
        branch = _current_git_branch(cwd)
        if branch in ("main", "master") or branch.startswith("instance/"):
            return _deny(
                f"Soul Tree scope guard: direct git commit on protected branch {branch!r} is forbidden."
            )

    # Check unquoted output redirection targets (`>`, `>>`, `>|`) for writes outside allowlist
    for target in _extract_shell_redir_targets(command):
        if not target or target.startswith("&") or target == "/dev/null":
            continue
        denied = _check_write_path(
            target,
            cwd=cwd,
            repo_root=repo_root,
            allowed_globs=allowed_globs,
            denied_globs=denied_globs,
            homes=homes,
        )
        if denied is not None:
            return denied

    # Check `tee`, `sed -i`, and mutating file commands (`rm`, `mv`, `cp`, `touch`, etc.) per quote-aware segment
    for segment in _split_shell_segments(command):
        seg = segment.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        if not tokens:
            continue
        # Strip leading VAR=val assignments
        idx = 0
        while idx < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]):
            idx += 1
        if idx >= len(tokens):
            continue
        exe = Path(tokens[idx]).name
        rest = tokens[idx + 1 :]
        if exe == "tee":
            for p in rest:
                if p.startswith("-") or p == "/dev/null":
                    continue
                denied = _check_write_path(
                    p,
                    cwd=cwd,
                    repo_root=repo_root,
                    allowed_globs=allowed_globs,
                    denied_globs=denied_globs,
                    homes=homes,
                )
                if denied is not None:
                    return denied
        elif exe == "sed" and any(t == "-i" or t.startswith("-i") for t in rest):
            file_args = [t for t in rest if not t.startswith("-")]
            # First positional non-flag arg is the sed script unless -e was used
            paths = file_args if "-e" in rest else file_args[1:]
            for p in paths:
                denied = _check_write_path(
                    p,
                    cwd=cwd,
                    repo_root=repo_root,
                    allowed_globs=allowed_globs,
                    denied_globs=denied_globs,
                    homes=homes,
                )
                if denied is not None:
                    return denied
        elif exe in _SHELL_MUTATORS:
            file_args = [t for t in rest if not t.startswith("-")]
            targets = file_args[-1:] if exe in ("cp", "mv") and len(file_args) >= 2 else file_args
            for p in targets:
                denied = _check_write_path(
                    p,
                    cwd=cwd,
                    repo_root=repo_root,
                    allowed_globs=allowed_globs,
                    denied_globs=denied_globs,
                    homes=homes,
                )
                if denied is not None:
                    return denied

    return _allow()


def evaluate_pre_tool_use(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate a PreToolUse hook payload and return an Antigravity hook decision dict."""
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, Mapping):
        return _allow()
    tool_name = str(tool_call.get("name") or "").strip().lower()
    args = tool_call.get("args")
    if not isinstance(args, Mapping):
        args = {}

    homes = protected_homes()
    if homes is None:
        return _deny(_PROTECTED_HOMES_UNSET)

    repo_root = find_repo_root(payload)
    cwd_raw = payload.get("cwd")
    cwd = Path(cwd_raw).expanduser().resolve() if isinstance(cwd_raw, str) and cwd_raw.strip() else (repo_root or Path.cwd())
    allowed_globs, denied_globs = load_scope_rules(repo_root)

    if tool_name in ("write_file", "edit_file"):
        target = _extract_tool_path(args)
        denied = _check_write_path(
            target,
            cwd=cwd,
            repo_root=repo_root,
            allowed_globs=allowed_globs,
            denied_globs=denied_globs,
            homes=homes,
        )
        return denied if denied is not None else _allow()

    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        return _check_shell_command(
            cmd,
            cwd=cwd,
            repo_root=repo_root,
            allowed_globs=allowed_globs,
            denied_globs=denied_globs,
            homes=homes,
        )

    return _allow()


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        print(json.dumps(_allow()))
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps(_deny(f"Soul Tree scope guard: invalid hook JSON ({exc}).")))
        return 0
    decision = evaluate_pre_tool_use(payload if isinstance(payload, Mapping) else {})
    print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())

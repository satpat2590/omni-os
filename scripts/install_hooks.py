#!/usr/bin/env python3
"""Install, verify, or uninstall Omni's repo-managed git hooks.

    python3 scripts/install_hooks.py            # configure core.hooksPath = scripts/hooks
    python3 scripts/install_hooks.py --check    # verify hooksPath and executable hooks
    python3 scripts/install_hooks.py --uninstall
"""
from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path

HOOKS_REL = "scripts/hooks"
HOOK_NAMES = ("pre-commit", "commit-msg", "pre-push")


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _repo_root(start: Path) -> Path:
    res = _git(start, "rev-parse", "--show-toplevel")
    return Path(res.stdout.strip())


def install(repo_root: Path) -> int:
    hooks_dir = repo_root / HOOKS_REL
    if not hooks_dir.is_dir():
        print(f"install_hooks: hooks directory not found: {hooks_dir}", file=sys.stderr)
        return 1

    missing = [name for name in HOOK_NAMES if not (hooks_dir / name).is_file()]
    if missing:
        print(f"install_hooks: missing hook file(s) in {hooks_dir}: {', '.join(missing)}", file=sys.stderr)
        return 1

    for name in HOOK_NAMES:
        hook_path = hooks_dir / name
        mode = hook_path.stat().st_mode
        if not os.access(hook_path, os.X_OK):
            os.chmod(hook_path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    _git(repo_root, "config", "core.hooksPath", HOOKS_REL)
    print(f"install_hooks: configured core.hooksPath={HOOKS_REL} ({', '.join(HOOK_NAMES)})")
    return 0


def check(repo_root: Path) -> int:
    problems = []
    res = _git(repo_root, "config", "--get", "core.hooksPath", check=False)
    configured = res.stdout.strip() if res.returncode == 0 else ""

    hooks_dir = repo_root / HOOKS_REL
    expected_resolved = hooks_dir.resolve()
    configured_path = (repo_root / configured).resolve() if configured else None

    if configured != HOOKS_REL and configured_path != expected_resolved:
        problems.append(
            f"core.hooksPath is {configured!r} (expected {HOOKS_REL!r})"
        )

    for name in HOOK_NAMES:
        hook_path = hooks_dir / name
        if not hook_path.is_file():
            problems.append(f"missing hook: {HOOKS_REL}/{name}")
        elif not os.access(hook_path, os.X_OK):
            problems.append(f"hook is not executable: {HOOKS_REL}/{name}")

    if problems:
        for problem in problems:
            print(f"install_hooks: {problem}", file=sys.stderr)
        return 1

    print(f"install_hooks: ok (core.hooksPath={configured}, hooks executable: {', '.join(HOOK_NAMES)})")
    return 0


def uninstall(repo_root: Path) -> int:
    res = _git(repo_root, "config", "--unset", "core.hooksPath", check=False)
    if res.returncode not in (0, 5):
        print(res.stderr.strip() or "install_hooks: failed to unset core.hooksPath", file=sys.stderr)
        return 1
    print("install_hooks: unset core.hooksPath")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage Omni repo-local git hooks.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Verify hooks are installed and executable.")
    mode.add_argument("--uninstall", action="store_true", help="Unset core.hooksPath.")
    parser.add_argument("--repo", type=Path, default=None, help="Path inside target git repository.")
    args = parser.parse_args(argv)

    start = (args.repo or Path.cwd()).resolve()
    try:
        repo_root = _repo_root(start)
    except subprocess.CalledProcessError as exc:
        print(f"install_hooks: not a git repository: {start} ({exc.stderr.strip()})", file=sys.stderr)
        return 2

    if args.check:
        return check(repo_root)
    if args.uninstall:
        return uninstall(repo_root)
    return install(repo_root)


if __name__ == "__main__":
    sys.exit(main())

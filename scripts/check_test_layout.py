#!/usr/bin/env python3
"""Fail when a test file sits outside the suites CI collects.

    python3 scripts/check_test_layout.py
    python3 scripts/check_test_layout.py --root /path/to/tree

Collected today:

- core/tests — pytest in the core venv (Postgres service for the board)
- atma/api/tests — pytest in the Atma API venv (Postgres service)
- lib/tests, tests — pytest in the core venv
- raga/tests — pytest in the core venv (Postgres service)
- bhasa/tests — pytest in the core venv (Postgres service)
- omni-sdlc/tests/test_*.sh — bash
- raga/desktop/src/**/*.test.ts and *.test.tsx — vitest (desktop job)
- bhasa/app/src/**/*.test.ts and *.test.tsx — vitest (bhasa-app job)
- web/src/**/*.test.ts and *.test.tsx — vitest (see web/vite.config.ts)
- web/e2e/**/*.{spec,test}.{ts,js,mjs} — Playwright (see web/playwright.config.ts)
- Soul Tree validate, audit --strict, drift, and expand-check — .github/workflows/soul-tree-ci.yml

atma/mcp/test_mcp_client.py is a manual stdio smoke script. It defines no pytest
tests and needs a private grant (ATMA_CONNECTION_FILE), so CI does not run it.
"""
import argparse
import sys
from pathlib import Path

PY_DIRS = (
    "core/tests/",
    "atma/api/tests/",
    "lib/tests/",
    "tests/",
    "raga/tests/",
    "bhasa/tests/",
)
EXEMPT = {"atma/mcp/test_mcp_client.py"}
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", "dist", ".omni-local", ".pytest_cache"}
E2E_SUFFIXES = (
    ".spec.ts", ".spec.js", ".spec.mjs",
    ".test.ts", ".test.js", ".test.mjs",
)


def looks_like_test(path: Path) -> bool:
    name = path.name
    if name.startswith("test_") and path.suffix in {".py", ".sh"}:
        return True
    if name.endswith("_test.py"):
        return True
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
        if name.endswith(".test" + ext) or name.endswith(".spec" + ext):
            return True
    return False


def covered(rel: str, text: str = "") -> bool:
    # The manual smoke client is exempt only while it stays a script. A pytest
    # test added to that file has to be collected like every other test.
    if rel in EXEMPT and "def test_" not in text:
        return True
    name = rel.rsplit("/", 1)[-1]
    if rel.startswith(PY_DIRS):
        return (name.startswith("test_") and rel.endswith(".py")) or name.endswith("_test.py")
    if rel.startswith("omni-sdlc/tests/"):
        return name.startswith("test_") and rel.endswith(".sh")
    if rel.startswith(("web/src/", "raga/desktop/src/", "bhasa/app/src/")):
        return name.endswith(".test.ts") or name.endswith(".test.tsx")
    if rel.startswith("web/e2e/"):
        return any(name.endswith(suffix) for suffix in E2E_SUFFIXES)
    return False


def uncovered(root: Path) -> list[str]:
    missed = []
    for path in root.rglob("*"):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
            continue
        if not looks_like_test(path):
            continue
        rel = path.relative_to(root).as_posix()
        text = ""
        if rel in EXEMPT:
            text = path.read_text(encoding="utf-8", errors="replace")
        if not covered(rel, text):
            missed.append(rel)
    return sorted(missed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    missed = uncovered(root)
    if missed:
        print("check_test_layout: these tests are not collected by CI:", file=sys.stderr)
        for rel in missed:
            print(f"  {rel}", file=sys.stderr)
        return 1
    print(f"check_test_layout: every test file under {root} is on a CI suite")
    return 0


if __name__ == "__main__":
    sys.exit(main())

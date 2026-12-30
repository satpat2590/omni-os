"""The CI layout check accepts this repo and rejects a test file outside the suites."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_test_layout.py"


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root)],
        capture_output=True, text=True, check=False,
    )


def test_this_repo_is_covered():
    result = run(ROOT)
    assert result.returncode == 0, result.stderr


def test_stray_python_test_is_rejected(tmp_path: Path):
    stray = tmp_path / "scratch" / "test_orphan.py"
    stray.parent.mkdir()
    stray.write_text("def test_orphan():\n    assert True\n")
    result = run(tmp_path)
    assert result.returncode == 1
    assert "scratch/test_orphan.py" in result.stderr


def test_known_pytest_shell_and_web_paths_pass(tmp_path: Path):
    files = [
        "core/tests/test_ok.py",
        "atma/api/tests/test_ok.py",
        "lib/tests/test_ok.py",
        "tests/test_ok.py",
        "omni-sdlc/tests/test_ok.sh",
        "raga/desktop/src/library.test.ts",
        "bhasa/tests/test_ok.py",
        "bhasa/app/src/App.test.tsx",
        "bhasa/app/src/lib/session.test.ts",
        "web/src/app.test.ts",
        "web/src/app.test.tsx",
        "web/e2e/app.spec.ts",
        "atma/mcp/test_mcp_client.py",
    ]
    for rel in files:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# test\n")
    assert run(tmp_path).returncode == 0


def test_pytest_added_to_the_smoke_client_is_rejected(tmp_path: Path):
    path = tmp_path / "atma" / "mcp" / "test_mcp_client.py"
    path.parent.mkdir(parents=True)
    path.write_text("def test_smoke():\n    assert True\n")
    result = run(tmp_path)
    assert result.returncode == 1
    assert "atma/mcp/test_mcp_client.py" in result.stderr


def test_web_spec_outside_playwright_is_rejected(tmp_path: Path):
    path = tmp_path / "web" / "src" / "app.spec.ts"
    path.parent.mkdir(parents=True)
    path.write_text("// spec\n")
    result = run(tmp_path)
    assert result.returncode == 1
    assert "web/src/app.spec.ts" in result.stderr

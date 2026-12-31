"""The domain modules stay importable without the legacy web app or its .env (OMNI-333)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[1]
ROOT = API.parents[1]


def _loaded_after(statement: str, *names: str) -> str:
    """Which of ``names`` are in ``sys.modules`` once a fresh interpreter has run ``statement``."""
    code = f"import sys\n{statement}\nprint(','.join(n for n in {names!r} if n in sys.modules))"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(API), str(ROOT / "atma/mcp"), os.environ["PYTHONPATH"]])}
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize("module", ["utils.dharma", "utils.skill_tree", "utils.dokim_runner"])
def test_domain_modules_load_neither_the_app_nor_dotenv(module):
    assert _loaded_after(f"import {module}", "main", "dotenv") == ""


def test_the_bridge_does_not_import_the_legacy_app():
    assert _loaded_after("import local_server", "main") == ""


def test_a_refusal_carries_its_status_and_reads_as_plain_text():
    from utils.dharma import DharmaError

    refused = DharmaError(404, "Task not found")
    assert (refused.status_code, refused.detail, str(refused)) == (404, "Task not found", "Task not found")

"""The suite must test this checkout's lib/, not a copy the venv has installed from elsewhere."""
import subprocess
import sys
from pathlib import Path

import omnikit

LIB = Path(__file__).resolve().parents[3] / "lib" / "src"


def test_omnikit_comes_from_this_checkout():
    assert Path(omnikit.__file__).resolve().is_relative_to(LIB)


def test_subprocesses_import_it_too():
    done = subprocess.run([sys.executable, "-c", "import omnikit; print(omnikit.__file__)"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).resolve().is_relative_to(LIB)

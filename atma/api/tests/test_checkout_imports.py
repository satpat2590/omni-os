"""The suite must test this checkout's lib/, not a copy the venv has installed from elsewhere."""
import subprocess
import sys
from pathlib import Path

import omni_plugin_sdk
import omnikit

LIB = Path(__file__).resolve().parents[3] / "lib" / "src"


def test_lib_comes_from_this_checkout():
    for module in (omnikit, omni_plugin_sdk):
        assert Path(module.__file__).resolve().is_relative_to(LIB), module.__file__


def test_subprocesses_import_it_too():
    done = subprocess.run([sys.executable, "-c", "import omnikit, omni_plugin_sdk; print(omnikit.__file__); print(omni_plugin_sdk.__file__)"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    for path in done.stdout.split():
        assert Path(path).resolve().is_relative_to(LIB), path

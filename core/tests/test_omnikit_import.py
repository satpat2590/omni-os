"""Importing core modules must not require omnikit to be installed or on PYTHONPATH.

CI installs lib into the core venv and sets PYTHONPATH=.:lib/src for other suites, which hides
the ModuleNotFoundError a host base venv hits. This test strips both.
"""
import os
import subprocess
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
REPO = CORE.parent
LIB_SRC = REPO / "lib" / "src"

# The child hides every installed omnikit, then imports the four modules that used to import
# omnikit.connect at module top. Their own fallback has to put this checkout's lib/src back.
_CHILD = r"""
import importlib
import sys
from pathlib import Path

lib_src = Path(sys.argv[1]).resolve()
core = Path(sys.argv[2]).resolve()

sys.path = [
    entry for entry in sys.path
    if not entry or Path(entry).resolve() != lib_src
]
sys.path.insert(0, str(core))
for name in list(sys.modules):
    if name == "omnikit" or name.startswith("omnikit.") or name.startswith("omni_core"):
        del sys.modules[name]


class _HideInstalledOmnikit:
    # Block omnikit until this checkout's lib/src is on sys.path. Raising ModuleNotFoundError
    # stops the search, which is what a base venv without lib looks like. Once the modules
    # add lib/src, return None and let the normal finder load that copy.
    def find_spec(self, fullname, path, target=None):
        if fullname != "omnikit" and not fullname.startswith("omnikit."):
            return None
        if any(entry and Path(entry).resolve() == lib_src for entry in sys.path):
            return None
        raise ModuleNotFoundError(fullname)


sys.meta_path.insert(0, _HideInstalledOmnikit())
try:
    import omnikit  # noqa: F401
except ModuleNotFoundError:
    pass
else:
    raise SystemExit("omnikit was still importable; the regression test did not hide it")

import omni_core.board
import omni_core.dispatch
import omni_core.ledger
import omni_core.readiness
connect = importlib.import_module("omnikit.connect")
assert callable(connect.safe_connect_reason)
assert any(entry and Path(entry).resolve() == lib_src for entry in sys.path)
"""


def test_core_modules_import_omnikit_without_lib_on_pythonpath():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(CORE)
    result = subprocess.run(
        [sys.executable, "-c", _CHILD, str(LIB_SRC), str(CORE)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr

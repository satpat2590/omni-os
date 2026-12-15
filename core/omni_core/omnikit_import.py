"""Import ``omnikit`` from this checkout when the interpreter did not install it.

Host base venvs put ``core`` on ``PYTHONPATH`` and do not install ``lib``. The same fallback
``plugins._sdk`` uses for ``omnikit.plugins`` applies here to ``omnikit.connect``, so importing
``board``, ``dispatch``, ``ledger`` or ``readiness`` works on a plain checkout.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

LIB_SRC = Path(__file__).resolve().parents[2] / "lib" / "src"


def ensure_omnikit() -> None:
    """Make ``import omnikit.connect`` succeed, adding this checkout's ``lib/src`` if needed."""
    try:
        import omnikit.connect  # noqa: F401
        return
    except ModuleNotFoundError:
        lib_src = str(LIB_SRC)
        if lib_src not in sys.path:
            sys.path.insert(0, lib_src)
        importlib.invalidate_caches()
        # A namespace ``omnikit`` cached from another location may lack ``connect``.
        existing = sys.modules.get("omnikit")
        if existing is not None and not hasattr(existing, "connect"):
            pkg_path = getattr(existing, "__path__", None)
            our_pkg = str(LIB_SRC / "omnikit")
            if pkg_path is not None and our_pkg not in list(pkg_path):
                pkg_path.insert(0, our_pkg)
        import omnikit.connect  # noqa: F401

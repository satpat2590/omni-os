"""Lazy SDK import for hosts that run directly from a checkout."""
import importlib
import sys
from pathlib import Path


def _sdk():
    try:
        import omnikit.plugins as sdk
    except ModuleNotFoundError as exc:
        if exc.name not in {"omnikit", "omnikit.plugins"}:
            raise
        # An earlier import may have cached an omnikit package without plugins.
        package = sys.modules.get("omnikit")
        local = str(Path(__file__).resolve().parent / "omnikit")
        if package is not None and local not in package.__path__:
            package.__path__ = [local, *package.__path__]
        importlib.invalidate_caches()
        import omnikit.plugins as sdk
    return sdk

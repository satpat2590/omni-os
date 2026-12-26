"""Start this checkout's Atma HTTP bridge with the install's private database environment.

Used by launchd, systemd user services, and the Windows Task Scheduler job. Loopback HTTP on
port 8765 is the default; set ATMA_BIND_HOST / ATMA_PORT / TLS variables to serve a LAN.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT / "atma" / "mcp") not in sys.path:
    sys.path.insert(0, str(ROOT / "atma" / "mcp"))
if str(ROOT / "atma" / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "atma" / "api"))
if str(ROOT / "lib" / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "lib" / "src"))

from local import runtime_env  # noqa: E402


def main():
    os.environ.update(runtime_env())
    os.environ.setdefault("ATMA_TRANSPORT", "streamable-http")
    os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
    from local_server import serve

    serve("streamable-http")


if __name__ == "__main__":
    main()

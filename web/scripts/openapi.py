"""Write the bridge's OpenAPI document (what GET /api/openapi.json serves) to openapi/atma.json.

    ../atma/api/.venv/bin/python scripts/openapi.py      # npm run gen:spec

The app's types are generated from that file (npm run gen:api), so they follow the bridge's code.
"""
import json
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]
ROOT = WEB.parent
sys.path[:0] = [str(ROOT / "atma" / "api"), str(ROOT / "atma" / "mcp")]

import local_server  # noqa: E402  (after the path setup)

out = WEB / "openapi" / "atma.json"
out.write_text(json.dumps(local_server.openapi_document(), indent=2) + "\n")
print(f"wrote {out.relative_to(WEB)}")

"""Omni OS base dashboard: the system page.

    uvicorn dashboard:app --host 127.0.0.1 --port 8600

A machine with domains of its own runs its own dashboard (on its instance branch) and mounts the
same system router there. This module is what a fresh Omni OS checkout serves.
"""
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"

MINDMAP_RETIRED_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mindmap retired — Omni OS</title>
<style>
  :root { --bg:#050D0A; --card:#0A1712; --line:#16261F; --ink:#C6D8C8; --bright:#DCE8DC; --dim:#93AD99; --mute:#6F8A77; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.6 -apple-system, "Segoe UI", system-ui, sans-serif; }
  main { max-width:600px; margin:0 auto; padding:48px 20px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:20px 22px; }
  h1 { font-size:20px; font-weight:500; color:var(--bright); margin:0 0 10px; }
  p { margin:10px 0; }
  code { color:var(--bright); background:var(--bg); border:1px solid var(--line); border-radius:4px; padding:1px 6px; font-size:13px; }
  .sub { color:var(--mute); font-size:13px; margin-top:16px; }
  a { color:var(--dim); }
</style>
</head>
<body>
<main>
  <div class="card">
    <h1>Legacy mindmap retired</h1>
    <p>The static mindmap has been retired in favor of the live Atma web app, served by the Atma bridge at <code>/app/</code>.</p>
    <p>To redirect <code>/mindmap</code> automatically, set <code>ATMA_APP_URL</code> to your bridge's <code>/app/</code> URL.</p>
    <p class="sub"><a href="/system">Back to Omni system</a></p>
  </div>
</main>
</body>
</html>
"""

# Every request that arrives through a Cloudflare tunnel needs the key in ~/.config/omni-system.key
# (core/omni_core/tunnel_guard.py). Deliberately not in a try/except: if the guard cannot load, the
# dashboard must fail to start, not start open to the internet.
sys.path.insert(0, str(ROOT / "core"))
from omni_core.tunnel_guard import TunnelGuard  # noqa: E402
from system_page import router as system_router  # noqa: E402

app = FastAPI(title="Omni OS")
app.add_middleware(TunnelGuard)
app.include_router(system_router)


def _atma_app_url() -> str | None:
    raw = os.environ.get("ATMA_APP_URL", "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n")):
        return None
    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return raw
    if not parsed.scheme and not parsed.netloc and raw.startswith("/") and not raw.startswith("//"):
        return raw
    return None


@app.get("/")
def index():
    return RedirectResponse("/system")


@app.get("/mindmap")
def mindmap():
    """Retired endpoint: redirect to ATMA_APP_URL if configured, else point to the bridge /app/."""
    target = _atma_app_url()
    if target:
        return RedirectResponse(target, status_code=302)
    return HTMLResponse(MINDMAP_RETIRED_HTML, status_code=410)


app.mount("/static", StaticFiles(directory=STATIC), name="static")

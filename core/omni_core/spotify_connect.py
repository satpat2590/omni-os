"""Spotify connection and foreground polling commands; OAuth secrets never enter Omni DB."""
from __future__ import annotations

import hmac
import json
import os
import re
import socket
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

DEFAULT_REDIRECT = "http://127.0.0.1:8768/spotify/callback"


def load_settings(path=None):
    from omnikit.plugins import PluginConfig
    if path:
        data = json.loads(Path(path).expanduser().read_text())
        if data.get("plugin_id") != "spotify":
            raise ValueError("settings file must name plugin_id spotify")
    else:
        data = {"plugin_id": "spotify", "streams": ["profile", "recently_played"],
                "poll_schedule": "every 1m", "consumers": [], "options": {"scope_preset": "all"}}
    config = PluginConfig.from_dict(data)
    from omnikit.plugins.providers.spotify import SpotifyPlugin
    SpotifyPlugin().validate_config(config)
    return config


def connect(opts, manager, *, auth=None, browser_open=webbrowser.open):
    from omnikit.plugins.providers.spotify_auth import PREFIX, SpotifyAuth, TokenStore, credential_path
    config = load_settings(opts.settings)
    auth = auth or SpotifyAuth()
    client_id = opts.client_id or manager._env.get(PREFIX + "CLIENT_ID", "")
    preset = opts.scope_preset or config.options.get("scope_preset", "all")
    scopes = opts.scopes if opts.scopes is not None else config.options.get("scopes")
    session = auth.begin(client_id, opts.redirect_uri, preset=preset, scopes=scopes)
    redirect = urllib.parse.urlsplit(session.redirect_uri)
    if redirect.hostname not in ("127.0.0.1", "::1") or redirect.scheme != "http":
        raise ValueError("the local connection helper requires an HTTP loopback redirect URI")
    store = TokenStore(opts.credentials_file or credential_path(manager._env) or
                       Path.home()/".config"/"omni"/"spotify.env")
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Callback query strings contain authorization codes.

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            state = query.get("state", [""])[0]
            if parsed.path != redirect.path or not hmac.compare_digest(state, session.state):
                self.send_error(400, "Invalid Spotify callback")
                return
            try:
                result["connection"] = auth.complete(session, session.redirect_uri + "?" + parsed.query, store)
                message = b"Spotify connected. You may close this tab and return to Omni."
                status = 200
            except Exception:
                result["error"] = "Spotify connection failed or consent was denied; start again"
                message = result["error"].encode()
                status = 400
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(message)

    class IPv6Server(HTTPServer):
        address_family = socket.AF_INET6

    server_type = IPv6Server if redirect.hostname == "::1" else HTTPServer
    with server_type((redirect.hostname, redirect.port or 80), Handler) as server:
        server.timeout = 1
        print("Approve the requested Spotify permissions in your browser:", flush=True)
        print(session.url, flush=True)
        if not opts.no_browser:
            browser_open(session.url)
        timeout = min(600, max(1, opts.timeout))
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "connection" not in result:
        raise ValueError(result.get("error", "Spotify connection timed out; run connect again"))
    if opts.enable:
        config.options["credentials_file"] = str(store.path)
        # consumers=None keeps whatever domains already consume Spotify across a reconnect.
        manager.enable("spotify", streams=config.streams, poll_schedule=config.poll_schedule,
                       storage=config.storage, consumers=None, options=config.options)
    print(json.dumps({**result["connection"], "enabled": bool(opts.enable)}, indent=2))
    return 0


def connection_status(opts, manager):
    from omnikit.plugins.providers.spotify_auth import PREFIX, TokenStore, credential_path
    path = opts.credentials_file or credential_path(manager._env)
    store = TokenStore(path) if path else None
    values = {k: v for k, v in manager._env.items() if k.startswith(PREFIX)}
    if store:
        values.update(store.read())
    if opts.plugin_cmd == "disconnect":
        if store and store.path.exists():
            with store.locked():
                store.write({})
        print("Local Spotify credentials cleared. Revoke the app in Spotify account settings to revoke its grant.")
        return 0
    print(json.dumps({"connected": bool(values.get(PREFIX+"REFRESH_TOKEN") or values.get(PREFIX+"ACCESS_TOKEN")),
                      "scopes": values.get(PREFIX+"SCOPES", "").split(),
                      "expires_at": values.get(PREFIX+"EXPIRES_AT"),
                      "client_id_configured": bool(values.get(PREFIX+"CLIENT_ID"))}, indent=2))
    return 0


def watch(opts, manager, *, sleep=time.sleep):
    """Foreground runner; interval comes from the saved config, not an implied installed service."""
    from .schedule import to_launchd
    cycles = 0
    while opts.cycles is None or cycles < opts.cycles:
        config = manager.get_config("spotify")
        if not config.enabled:
            return 0
        timer = to_launchd(config.poll_schedule)
        if "StartInterval" not in timer:
            raise ValueError("foreground watch requires an every-N interval; use a registry job for calendar schedules")
        result = manager.sync("spotify", run_dokim=False)
        print(json.dumps(result), flush=True)
        cycles += 1
        if opts.cycles is not None and cycles >= opts.cycles:
            return 0 if result.get("ok") else 1
        interval = timer["StartInterval"]
        for message in result.get("errors", []):
            retry = re.search(r"retry after (\d+)s", message)
            if retry:
                interval = max(interval, int(retry.group(1)))
        sleep(interval)
    return 0

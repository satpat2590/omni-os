"""Spotify OAuth CLI, foreground scheduler, and domain-neutral Core persistence."""
import argparse
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from test_plugins_core import omni_db_url
from omni_core import cli, plugins as runtime, spotify_connect
from omnikit.plugins import PluginConfig, PluginRecord, register_plugin, unregister_plugin
from omnikit.plugins.providers.spotify import SpotifyPlugin
from omnikit.plugins.providers.spotify_auth import PREFIX, SpotifyAuth, TokenStore
from omnikit.plugins.retention import prune_records


def test_loopback_pkce_connect_custom_store_and_no_secret_console(tmp_path, capsys):
    calls, callbacks = [], []
    auth = SpotifyAuth(transport=lambda *args: (200, {
        "access_token": "private-test-access", "refresh_token": "private-test-refresh", "expires_in": 3600,
        "scope": "user-read-recently-played",
    }))
    class Manager:
        _env = {}
        def enable(self, plugin_id, **kwargs):
            calls.append((plugin_id, kwargs))
    # A disposable local port avoids clashing with a real connection helper.
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]
    redirect = f"http://127.0.0.1:{port}/spotify/callback"
    threads = []
    def browser_open(url):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        def callback():
            # Unmatched nonce must not consume the session or trigger exchange.
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(redirect + "?code=code&state=wrong", timeout=5)
            with urllib.request.urlopen(redirect + "?code=code&state="+query["state"][0], timeout=5) as response:
                callbacks.append(response.read().decode())
        thread = threading.Thread(target=callback)
        thread.start(); threads.append(thread)
    opts = argparse.Namespace(settings=None, client_id="client-id", scope_preset="history", scopes=None,
                              redirect_uri=redirect, credentials_file=str(tmp_path/"custom.env"),
                              no_browser=False, timeout=5, enable=True)
    assert spotify_connect.connect(opts, Manager(), auth=auth, browser_open=browser_open) == 0
    for thread in threads:
        thread.join(timeout=5)
    assert callbacks and "Spotify connected" in callbacks[0]
    # Reconnecting keeps the consumers already configured (None = unchanged), so a domain
    # that consumes Spotify is not silently detached by a token refresh.
    assert calls[0][1]["consumers"] is None
    assert calls[0][1]["options"]["credentials_file"] == str(tmp_path/"custom.env")
    assert TokenStore(tmp_path/"custom.env").read()[PREFIX+"REFRESH_TOKEN"] == "private-test-refresh"
    output = capsys.readouterr().out
    assert "private-test-refresh" not in output and "private-test-access" not in output


def test_connection_status_supports_environment_credentials(capsys):
    class Manager:
        _env = {PREFIX+"ACCESS_TOKEN": "private-test-access", PREFIX+"SCOPES": "user-top-read"}
    opts = argparse.Namespace(plugin_cmd="connection", credentials_file=None)
    spotify_connect.connection_status(opts, Manager())
    data = json.loads(capsys.readouterr().out)
    assert data["connected"] is True
    assert "private-test-access" not in json.dumps(data)


def test_foreground_polling_honors_interval_quota_and_disable():
    config = PluginConfig("spotify", enabled=True, poll_schedule="every 1m")
    sleeps = []
    class Manager:
        def get_config(self, plugin):
            return config
        def sync(self, plugin, **kwargs):
            assert kwargs["run_dokim"] is False
            return {"ok": False, "errors": ["Spotify HTTP 429: rate limited; retry after 120s"]}
    opts = argparse.Namespace(cycles=2)
    assert spotify_connect.watch(opts, Manager(), sleep=sleeps.append) == 1
    assert sleeps == [120]
    config.enabled = False
    assert spotify_connect.watch(opts, Manager(), sleep=sleeps.append) == 0


def test_spotify_core_sink_retention_and_no_atma_handoff(omni_db_url):
    def runner(argv, input_text, *_):
        # Atma may learn that Spotify works. It never gets a record, and Dokim never runs.
        if argv[1:3] != ["plugin", "health-report"] or input_text is not None:
            pytest.fail("Spotify must not hand records to Atma")
        return runtime.CommandResult(0, "", "")
    manager = runtime.PluginManager(omni_db_url, env={PREFIX+"ACCESS_TOKEN": "test-access"}, command_runner=runner)
    now = datetime.now(timezone.utc)
    def transport(method, url, headers, timeout):
        return 200, {"items": [{"played_at": now.isoformat(), "track": {"id": "track", "name": "Track"}}], "next": None}
    plugin = SpotifyPlugin(transport=transport, clock=lambda: now)
    register_plugin(plugin, replace=True)
    try:
        manager.enable("spotify", streams=("recently_played",), consumers=(),
                       options={"retention_days": {"recently_played": 7}})
        sink = runtime.build_sink({"kind": "omni_db"}, dsn_url=omni_db_url)
        old = now-timedelta(days=10)
        sink.write([PluginRecord("spotify", "recently_played", "old-play", "listening_event", old),
                    PluginRecord("whoop", "workouts", "other-workout", "workout", old)])
        result = manager.sync("spotify")
        assert result["ok"] and not result["consumers"]
        rows = manager._query("SELECT external_id FROM plugins.records WHERE plugin_id='spotify'", fetch=True)
        assert len(rows) == 1 and rows[0][0] != "old-play"
        assert manager._query("SELECT external_id FROM plugins.records WHERE external_id='other-workout'", fetch=True)
        again = manager.sync("spotify")
        assert again["ok"] and again["records_fetched"] == 0
        # Config validation happens before persisting invalid ETL values.
        with pytest.raises(ValueError, match="integer"):
            manager.configure("spotify", options={"retention_days": {"recently_played": "7"}})
        with pytest.raises(ValueError, match="not Atma-compatible"):
            manager.configure("spotify", consumers=("atma",))
    finally:
        register_plugin(SpotifyPlugin(), replace=True)

"""bin/raga as core runs it, and the whole path: Spotify plugin -> core sync -> Raga's tables."""
from __future__ import annotations

import json
import subprocess
import urllib.parse
from datetime import datetime, timezone

from conftest import REPO_ROOT
from raga import db

RAGA = str(REPO_ROOT / "raga" / "bin" / "raga")


def run(args, *, stdin="", env_extra=None):
    import os
    env = {**os.environ, **(env_extra or {})}
    return subprocess.run([RAGA, *args], input=stdin, capture_output=True, text=True, env=env, timeout=60)


def test_cli_exit_codes_and_messages(raga_dsn, no_machine_env):
    no_db = run(["status"])
    assert no_db.returncode == 3 and "set RAGA_DATABASE_URL" in no_db.stderr
    unknown = run(["ingest", "--provider", "whoop"], env_extra={"RAGA_DATABASE_URL": raga_dsn})
    assert unknown.returncode == 2 and "no adapter" in unknown.stderr

    env = {"RAGA_DATABASE_URL": raga_dsn}
    missing = run(["status", "--json"], env_extra=env)
    assert missing.returncode == 1 and json.loads(missing.stdout)["schema"] == "missing"
    behind = run(["ingest", "--provider", "spotify"], stdin="", env_extra=env)
    assert behind.returncode == 3 and "run `raga migrate`" in behind.stderr

    assert json.loads(run(["migrate", "--dry-run", "--json"], env_extra=env).stdout) == {"pending": ["001_raga", "002_host", "003_rhythm"]}
    assert run(["migrate"], env_extra=env).returncode == 0
    empty = run(["ingest", "--provider", "spotify"], stdin="", env_extra=env)
    assert empty.returncode == 0 and json.loads(empty.stdout)["received"] == 0
    status = json.loads(run(["status", "--json"], env_extra=env).stdout)
    assert status["schema"] == "current" and status["counts"]["plays"] == 0


def test_core_sync_hands_spotify_records_to_raga(raga_dsn, no_machine_env, monkeypatch):
    """Omni OS end to end, offline: no core code knows Raga, no Raga code knows core."""
    from omni_core import plugins as core_plugins, registry
    from omni_core.ledger import Ledger
    from omnikit.plugins import register_plugin
    from omnikit.plugins.providers.spotify import SpotifyPlugin
    from omnikit.plugins.providers.spotify_auth import PREFIX

    now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    track = {"id": "tr1", "name": "Raga Yaman", "type": "track", "duration_ms": 300000,
             "artists": [{"id": "ar1", "name": "Player"}], "album": {"id": "al1", "name": "Evening"}}

    def api(method, url, headers, timeout):
        path = urllib.parse.urlsplit(url).path
        if path.endswith("/me/player/recently-played"):
            return 200, {"items": [{"played_at": "2026-12-12T11:00:00Z", "track": track,
                                    "context": {"type": "album", "uri": "spotify:album:al1"}}], "next": None}
        if path.endswith("/me/player"):
            return 200, {"is_playing": True, "progress_ms": 42000, "currently_playing_type": "track",
                         "item": track, "device": {"id": "d1", "name": "Desk", "type": "Computer", "is_active": True}}
        if path.endswith("/me"):
            return 200, {"id": "me", "product": "premium"}
        raise AssertionError(url)

    Ledger(raga_dsn).migrate()
    c = db.connect(raga_dsn)
    db.migrate(c)
    monkeypatch.setenv("RAGA_DATABASE_URL", raga_dsn)
    register_plugin(SpotifyPlugin(transport=api, clock=lambda: now), replace=True)
    try:
        # Core gives the consumer only what it declares: its database (PGPASSWORD for CI's server)
        # and, in a worktree without core/.venv, the interpreter to use.
        domains = {"raga": registry.Domain(name="raga", workdir=REPO_ROOT / "raga", consume=("bin/raga", "ingest"),
                                           consume_env=("RAGA_DATABASE_URL", "PGPASSWORD", "RAGA_PYTHON"))}
        mgr = core_plugins.PluginManager(raga_dsn, env={PREFIX + "ACCESS_TOKEN": "test-access"}, domains=domains)
        mgr.enable("spotify", streams=["profile", "recently_played", "playback"], consumers=["raga"],
                   options={"store_raw": True})
        result = mgr.sync("spotify")
        assert result["ok"], result
        handoff = result["consumers"]["raga"]["ingest"]
        assert handoff["returncode"] == 0, handoff["stderr"]
        assert json.loads(handoff["stdout"])["applied"] == 3

        with c.cursor() as cur:
            cur.execute("select item_id, context_uri from raga.plays")
            assert cur.fetchall() == [("tr1", "spotify:album:al1")]
            cur.execute("select artist_ids, album_id from raga.items where item_id = 'tr1'")
            assert cur.fetchone() == (["ar1"], "al1")
            cur.execute("select progress_ms, device_name from raga.playback_samples")
            assert cur.fetchone() == (42000, "Desk")
            cur.execute("select account_id from raga.profile")
            assert cur.fetchone() == ("me",)
        c.rollback()
    finally:
        register_plugin(SpotifyPlugin(), replace=True)
        c.close()

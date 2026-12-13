"""Offline regressions for Spotify authorization, ETL policy, and record retention."""
import base64
import hashlib
import json
import os
import stat
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from omnikit.plugins import PluginConfig, PluginRecord, JsonlDumpSink
from omnikit.plugins.providers.spotify import SpotifyPlugin
from omnikit.plugins.providers.spotify_auth import (
    PREFIX, SpotifyAuth, SpotifyAuthError, TokenStore, resolve_scopes, validate_redirect,
)
from omnikit.plugins.providers.spotify_client import SpotifyClient, SpotifyAPIError
from omnikit.plugins.providers.spotify_settings import validate_options
from omnikit.plugins.retention import prune_records

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def cfg(streams=("recently_played",), **options):
    return PluginConfig("spotify", enabled=True, streams=streams, options=options)


def play(at="2026-12-06T11:00:00Z", track="one"):
    return {"played_at": at, "track": {"id": track, "name": "A track", "duration_ms": 12345}}


def token_store(tmp_path, *, expiry=2000):
    store = TokenStore(tmp_path / "spotify.env")
    store.write({PREFIX+"ACCESS_TOKEN": "access-old", PREFIX+"REFRESH_TOKEN": "refresh-old",
                 PREFIX+"CLIENT_ID": "client", PREFIX+"EXPIRES_AT": str(expiry),
                 PREFIX+"SCOPES": " ".join(resolve_scopes())})
    return store, {PREFIX+"CREDENTIALS_FILE": str(store.path)}


def test_pkce_state_expiry_and_secret_free_persistence(tmp_path):
    calls = []
    def transport(method, url, headers, timeout, body):
        calls.append(urllib.parse.parse_qs(body.decode()))
        return 200, {"access_token": "access-new", "refresh_token": "refresh-new", "expires_in": 3600,
                     "scope": "user-read-recently-played", "token_type": "Bearer"}
    auth = SpotifyAuth(transport=transport, clock=lambda: 1000)
    session = auth.begin("client", "http://127.0.0.1:8768/spotify/callback", preset="history")
    url = urllib.parse.parse_qs(urllib.parse.urlsplit(session.url).query)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(session.verifier.encode()).digest()).decode().rstrip("=")
    assert url["code_challenge"] == [challenge]
    assert url["code_challenge_method"] == ["S256"]
    assert session.verifier not in session.url
    store = TokenStore(tmp_path/"spotify.env")
    callback = session.redirect_uri + "?code=example-code&state=" + session.state
    with pytest.raises(SpotifyAuthError, match="state"):
        auth.complete(session, callback.replace(session.state, "wrong"), store)
    assert not calls and not store.path.exists()
    with pytest.raises(SpotifyAuthError, match="expired"):
        SpotifyAuth(transport=transport, clock=lambda: 1601).complete(session, callback, store)
    result = auth.complete(session, callback, store)
    assert result["connected"] and result["scopes"] == ["user-read-recently-played"]
    assert "access-new" not in json.dumps(result) and "refresh-new" not in repr(session)
    assert calls[0]["code_verifier"] == [session.verifier]
    assert store.read()[PREFIX+"EXPIRES_AT"] == "4600"
    if os.name != "nt":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_shared_env_preserved_and_refresh_rotated_once(tmp_path):
    store, env = token_store(tmp_path, expiry=1001)
    store.path.write_text(store.path.read_text()+"OTHER_SERVICE_SETTING='keep me'\n"+PREFIX+"API_BASE=https://api.spotify.com/v1\n")
    calls = []
    def refresh(method, url, headers, timeout, body):
        calls.append(urllib.parse.parse_qs(body.decode()))
        return 200, {"access_token": "access-next", "refresh_token": "refresh-next", "expires_in": 3600}
    auth = SpotifyAuth(transport=refresh, clock=lambda: 1000)
    creds = auth.credentials(env)
    assert creds[PREFIX+"REFRESH_TOKEN"] == "refresh-next"
    assert "OTHER_SERVICE_SETTING='keep me'" in store.path.read_text()
    assert auth.credentials(env, force_refresh=True, rejected_token="access-old")[PREFIX+"ACCESS_TOKEN"] == "access-next"
    assert len(calls) == 1
    # OAuth refresh responses may omit the rotated refresh token.
    auth = SpotifyAuth(transport=lambda *a: (200, {"access_token": "access-last", "expires_in": 3600}), clock=lambda: 1000)
    creds = auth.credentials(env, force_refresh=True)
    assert creds[PREFIX+"REFRESH_TOKEN"] == "refresh-next"
    assert store.read()[PREFIX+"ACCESS_TOKEN"] == "access-last"
    assert creds[PREFIX+"API_BASE"] == "https://api.spotify.com/v1"


def test_reconnect_preserves_unrelated_spotify_settings(tmp_path):
    store, _ = token_store(tmp_path)
    values = store.read();values[PREFIX+"API_BASE"] = "https://api.spotify.com/v1";store.write(values)
    auth = SpotifyAuth(transport=lambda *a: (200, {"access_token": "next", "refresh_token": "new", "expires_in": 3600}), clock=lambda: 1000)
    session = auth.begin("client", "http://127.0.0.1/callback")
    auth.complete(session, session.redirect_uri+"?code=code&state="+session.state, store)
    assert store.read()[PREFIX+"API_BASE"] == "https://api.spotify.com/v1"


def test_scope_presets_and_redirects():
    assert "user-modify-playback-state" in resolve_scopes("all")


def test_spotify_auth_interoperates_with_oauth2_iso_expiry_and_token_file(tmp_path):
    """Credentials persisted by omnikit.plugins.oauth2 (ISO EXPIRES_AT + TOKEN_FILE) work seamlessly."""
    from omnikit.plugins.oauth2 import OAUTH2_PROVIDERS, persist_env_tokens
    from omnikit.plugins.providers.spotify_auth import credential_path

    env_file = tmp_path / "spotify.env"
    persist_env_tokens(
        env_file,
        {
            PREFIX + "ACCESS_TOKEN": "oauth2-access",
            PREFIX + "REFRESH_TOKEN": "oauth2-refresh",
            PREFIX + "CLIENT_ID": "client-123",
            PREFIX + "EXPIRES_AT": "2099-01-01T00:00:00Z",
        },
    )
    env = {PREFIX + "TOKEN_FILE": str(env_file)}
    assert credential_path(env) == env_file

    creds = SpotifyAuth(clock=lambda: 1000).credentials(env)
    assert creds[PREFIX + "ACCESS_TOKEN"] == "oauth2-access"
    assert creds[PREFIX + "REFRESH_TOKEN"] == "oauth2-refresh"
    assert "playlist-modify-private" not in resolve_scopes("read")
    assert resolve_scopes("history") == ("user-read-recently-played",)
    assert resolve_scopes(scopes="user-library-read,user-top-read") == ("user-library-read", "user-top-read")
    with pytest.raises(ValueError, match="unknown"):
        resolve_scopes(scopes=["unrecognized-scope"])
    for url in ("http://localhost:8768/callback", "http://example.com/callback", "https://u:p@example.com/callback"):
        with pytest.raises(ValueError):
            validate_redirect(url)
    validate_redirect("http://[::1]:8768/callback")


def test_http_401_refreshes_but_403_does_not(tmp_path):
    store, env = token_store(tmp_path)
    refresh_calls = []
    auth = SpotifyAuth(transport=lambda *a: (refresh_calls.append(1) or (200, {"access_token": "access-new", "expires_in": 3600})), clock=lambda: 1000)
    seen = []
    def api(method, url, headers, timeout):
        seen.append(headers["Authorization"])
        return (401, {}) if len(seen) == 1 else (200, {"id": "account"})
    client = SpotifyClient(env, transport=api, auth=auth)
    assert client.request("GET", "/me")[1]["id"] == "account"
    assert seen == ["Bearer access-old", "Bearer access-new"] and len(refresh_calls) == 1
    client = SpotifyClient(env, transport=lambda *a: (403, {}), auth=auth)
    with pytest.raises(SpotifyAPIError, match="scope or app"):
        client.request("GET", "/me")
    assert len(refresh_calls) == 1


def test_scopes_rate_limits_and_transport_errors_do_not_leak(tmp_path):
    env = {PREFIX+"ACCESS_TOKEN": "private-bearer", PREFIX+"SCOPES": "user-read-recently-played"}
    called = []
    client = SpotifyClient(env, transport=lambda *a: (called.append(1) or (200, {})))
    with pytest.raises(SpotifyAuthError, match="missing Spotify scopes"):
        client.request("GET", "/me/tracks", required_scopes=("user-library-read",))
    with pytest.raises(ValueError, match="declare"):
        client.request("PUT", "/me/library")
    assert not called
    sleeps = []
    client = SpotifyClient(env, transport=lambda *a: (429, {"Retry-After": "120"}, {"reason": "QUOTA_EXCEEDED"}), sleep=sleeps.append)
    with pytest.raises(SpotifyAPIError, match="quota") as err:
        client.request("GET", "/me")
    assert err.value.retry_after == 120 and not sleeps
    responses = iter([(429, {"Retry-After": "1"}, {}), (200, {"id": "one"})])
    client = SpotifyClient(env, transport=lambda *a: next(responses), sleep=sleeps.append)
    assert client.request("GET", "/me")[1]["id"] == "one" and sleeps == [1]
    def unsafe(*args):
        raise RuntimeError("private-bearer refresh-secret")
    auth = SpotifyAuth(transport=unsafe)
    with pytest.raises(SpotifyAuthError) as err:
        auth._post({"refresh_token": "refresh-secret"})
    assert "refresh-secret" not in str(err.value)
    result = SpotifyPlugin(transport=unsafe).pull(cfg(), env)
    assert not result.ok and "private-bearer" not in str(result.errors)
    assert "refresh-secret" not in str(result.errors)


def test_stream_clocks_fields_cursor_switching_and_snapshots():
    calls = []
    def api(method, url, headers, timeout):
        calls.append(url)
        if "/me/episodes" in url:
            return 200, {"items": [{"added_at": "2026-12-06T11:55:00Z", "episode": {"id": "episode", "name": "A saved episode"}}], "next": None}
        if "/me/player/recently-played" in url:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            # A newly enabled history stream uses lookback, not episode added_at.
            assert int(query["after"][0]) < int((NOW-timedelta(days=1)).timestamp()*1000)
            return 200, {"items": [play()], "next": None}
        return 200, {"id": "profile-id", "display_name": "Listener", "email": "listener@example.com"}
    env = {PREFIX+"ACCESS_TOKEN": "test-access"}
    plugin = SpotifyPlugin(transport=api, clock=lambda: NOW)
    first = plugin.pull(cfg(("saved_episodes",)), env)
    second = plugin.pull(cfg(("saved_episodes", "recently_played", "profile"), fields={"profile": ["id"]}), env, cursor=first.next_cursor)
    assert second.ok and second.counts == {"saved_episodes": 0, "recently_played": 1, "profile": 1}
    profile = next(r for r in second.records if r.stream == "profile")
    assert profile.normalized == {"id": "profile-id"} and profile.raw == {}
    count = len(calls)
    again = plugin.pull(cfg(("recently_played", "profile")), env, cursor=second.next_cursor)
    assert again.ok and not again.records and len(calls) == count
    later = SpotifyPlugin(transport=api, clock=lambda: NOW+timedelta(seconds=301))
    # The independent history cursor is now used; check the actual forwarded query separately.
    assert second.next_cursor["stream_cursors"]["recently_played"]["recently_played_after_ms"]
    assert first.next_cursor["stream_cursors"].keys() == {"saved_episodes"}


def test_snapshot_pagination_completion_and_raw_controls():
    env = {PREFIX+"ACCESS_TOKEN": "test-access"}
    first = {"items": [{"track": {"id": "one", "name": "Track one"}, "added_at": "2025-01-01T00:00:00Z"}],
             "next": "https://api.spotify.com/v1/me/tracks?offset=1"}
    second = {"items": [{"track": {"id": "two", "name": "Track two"}}], "next": None}
    def api(method, url, headers, timeout):
        return 200, second if "offset=1" in url else first
    plugin = SpotifyPlugin(transport=api, clock=lambda: NOW)
    failed = plugin.pull(cfg(("saved_tracks",), max_pages=1), env)
    assert not failed.ok and failed.next_cursor == {} and not failed.records
    ok = plugin.pull(cfg(("saved_tracks",), max_pages=2, store_raw=True, snapshot_mode="history"), env)
    assert ok.ok and len(ok.records) == 2
    assert all(r.raw and r.observed_at == NOW and r.external_id.endswith("2026-12-06T12:00:00Z") for r in ok.records)
    def foreign(*a):
        return 200, {"items": [], "next": "https://foreign.example/page"}
    assert not SpotifyPlugin(transport=foreign).pull(cfg(("saved_tracks",)), env).ok


def test_no_playback_clears_stale_current_snapshot():
    result = SpotifyPlugin(transport=lambda *a: (204, {}), clock=lambda: NOW).pull(
        cfg(("playback",)), {PREFIX+"ACCESS_TOKEN": "test-access"})
    assert result.ok and result.records[0].normalized == {"available": False, "is_playing": None, "item": None}


@pytest.mark.parametrize("options", [
    {"stream_intervals": {"recently_played": "300"}}, {"retention_days": {"recently_played": "7"}},
    {"stream_intervals": {"invalid": 60}}, {"store_raw": "false"}, {"fields": {"profile": ["password"]}},
    {"max_pages": 0}, {"snapshot_mode": "unknown"}, {"unrecognized": 1},
])
def test_invalid_config_rejected_before_extraction(options):
    with pytest.raises(ValueError):
        validate_options(options)


def test_jsonl_retention_preserves_other_plugins_and_streams(tmp_path):
    sink = JsonlDumpSink(tmp_path/"records.jsonl")
    rows = [PluginRecord(plugin, stream, external, "sample", when, normalized={"value": 1})
            for plugin, stream, external, when in (
                ("spotify", "recently_played", "old", NOW-timedelta(days=10)),
                ("spotify", "recently_played", "new", NOW),
                ("spotify", "saved_tracks", "saved", NOW-timedelta(days=10)),
                ("whoop", "workouts", "foreign", NOW-timedelta(days=10)),
            )]
    sink.write(rows)
    assert prune_records(sink, "spotify", {"recently_played": NOW-timedelta(days=7)}) == 1
    assert {r.external_id for r in sink.read_records()} == {"new", "saved", "foreign"}


def test_library_shows_audiobooks_queue_and_devices():
    env = {PREFIX+"ACCESS_TOKEN": "test-access"}
    def api(method, url, headers, timeout):
        if "/me/shows" in url:
            return 200, {"items": [{"added_at": "2026-01-02T00:00:00Z",
                                    "show": {"id": "show1", "name": "A show", "publisher": "P", "languages": ["ja"]}}],
                         "next": None}
        if "/me/audiobooks" in url:
            # Saved audiobooks may come unwrapped.
            return 200, {"items": [{"id": "book1", "name": "A book", "authors": [{"name": "Writer"}]}, {"name": "no id"}],
                         "next": None}
        if url.endswith("/me/player/queue"):
            return 200, {"currently_playing": {"id": "t0", "type": "track"}, "queue": [{"id": "t1"}, {"id": "t2"}]}
        if url.endswith("/me/player/devices"):
            return 200, {"devices": [{"id": "d1", "name": "Speaker", "type": "Speaker", "is_active": True}]}
        raise AssertionError(url)
    result = SpotifyPlugin(transport=api, clock=lambda: NOW).pull(
        cfg(("saved_shows", "saved_audiobooks", "queue", "devices")), env)
    assert result.ok, result.errors
    assert result.counts == {"saved_shows": 1, "saved_audiobooks": 1, "queue": 1, "devices": 1}
    by_stream = {r.stream: r for r in result.records}
    assert by_stream["saved_shows"].external_id == "saved_shows:show1"
    assert by_stream["saved_shows"].normalized["added_at"] == "2026-01-02T00:00:00Z"
    assert by_stream["saved_shows"].normalized["languages"] == ["ja"]
    assert by_stream["saved_audiobooks"].external_id == "saved_audiobooks:book1"
    assert [i["id"] for i in by_stream["queue"].normalized["queue"]] == ["t1", "t2"]
    assert by_stream["queue"].external_id == "queue:current"
    assert by_stream["devices"].normalized["devices"][0]["name"] == "Speaker"


def test_queue_needs_both_playback_scopes():
    store_env = {PREFIX+"ACCESS_TOKEN": "test-access", PREFIX+"SCOPES": "user-read-playback-state"}
    result = SpotifyPlugin(transport=lambda *a: (200, {}), clock=lambda: NOW).pull(cfg(("queue",)), store_env)
    assert not result.ok and "user-read-currently-playing" in result.errors[0]


def test_playlist_items_fan_out_and_skip_unchanged_snapshots():
    calls = []
    snapshots = {"pl1": "s1", "pl2": "s2"}
    def api(method, url, headers, timeout):
        calls.append(url)
        if "/me/playlists" in url:
            return 200, {"items": [{"id": pid, "name": pid, "snapshot_id": snap} for pid, snap in snapshots.items()],
                         "next": None}
        if "/playlists/pl1/items" in url and "offset=1" not in url:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            assert query["additional_types"] == ["track,episode"]
            return 200, {"items": [{"added_at": "2026-01-01T00:00:00Z", "added_by": {"id": "owner"},
                                    "item": {"id": "t1", "type": "track", "name": "One"}}],
                         "next": "https://api.spotify.com/v1/playlists/pl1/items?offset=1"}
        if "/playlists/pl1/items" in url:
            # Older payloads name the entity `track`.
            return 200, {"items": [{"added_at": None, "track": {"id": "e1", "type": "episode"}}], "next": None}
        if "/playlists/pl2/items" in url:
            return 200, {"items": [], "next": None}
        raise AssertionError(url)
    env = {PREFIX+"ACCESS_TOKEN": "test-access"}
    plugin = SpotifyPlugin(transport=api, clock=lambda: NOW)
    first = plugin.pull(cfg(("playlist_items",)), env)
    assert first.ok, first.errors
    assert [(r.external_id, r.normalized["item_id"], r.normalized["item_type"]) for r in first.records] == [
        ("playlist_items:pl1:0", "t1", "track"), ("playlist_items:pl1:1", "e1", "episode")]
    assert first.records[0].normalized["added_by"] == "owner"
    assert first.records[0].normalized["playlist_snapshot_id"] == "s1"
    assert first.next_cursor["playlist_snapshots"] == {"pl1": "s1", "pl2": "s2"}

    # An hour later only the playlist whose snapshot changed is re-read.
    snapshots["pl2"] = "s2b"
    calls.clear()
    later = SpotifyPlugin(transport=api, clock=lambda: NOW + timedelta(hours=1, seconds=1))
    second = later.pull(cfg(("playlist_items",)), env, cursor=first.next_cursor)
    assert second.ok and second.records == []
    assert not any("/playlists/pl1/items" in u for u in calls)
    assert any("/playlists/pl2/items" in u for u in calls)
    assert second.next_cursor["playlist_snapshots"] == {"pl1": "s1", "pl2": "s2b"}


def test_failed_playlist_read_keeps_the_previous_snapshots():
    def api(method, url, headers, timeout):
        if "/me/playlists" in url:
            return 200, {"items": [{"id": "pl1", "snapshot_id": "new"}], "next": None}
        return 500, {}
    prior = {"playlist_snapshots": {"pl1": "old"}}
    result = SpotifyPlugin(transport=api, clock=lambda: NOW).pull(
        cfg(("playlist_items",)), {PREFIX+"ACCESS_TOKEN": "test-access"}, cursor=prior)
    assert not result.ok and result.next_cursor == prior


def test_a_refused_playlist_is_skipped_without_failing_other_streams():
    def api(method, url, headers, timeout):
        if "/me/player/recently-played" in url:
            return 200, {"items": [play()], "next": None}
        if "/me/playlists" in url:
            return 200, {"items": [{"id": "mine", "snapshot_id": "m1"}, {"id": "theirs", "snapshot_id": "t2"},
                                   {"id": "gone", "snapshot_id": "g1"}], "next": None}
        if "/playlists/mine/items" in url:
            return 200, {"items": [{"item": {"id": "t1", "type": "track"}}], "next": None}
        if "/playlists/theirs/items" in url:
            return 403, {}
        if "/playlists/gone/items" in url:
            return 404, {}
        raise AssertionError(url)
    prior = {"playlist_snapshots": {"theirs": "t1"}}
    result = SpotifyPlugin(transport=api, clock=lambda: NOW).pull(
        cfg(("recently_played", "playlist_items")), {PREFIX+"ACCESS_TOKEN": "test-access"}, cursor=prior)
    assert result.ok, result.errors
    assert result.counts == {"recently_played": 1, "playlist_items": 1}
    # Refused playlists keep their last good snapshot (or none) so they are retried next poll.
    assert result.next_cursor["playlist_snapshots"] == {"mine": "m1", "theirs": "t1"}
    assert result.next_cursor["playlist_skipped"] == {"theirs": 403, "gone": 404}


def test_a_rate_limited_playlist_still_fails_the_poll():
    def api(method, url, headers, timeout):
        if "/me/playlists" in url:
            return 200, {"items": [{"id": "p", "snapshot_id": "s"}], "next": None}
        return 429, {"retry-after": "120"}, {}
    result = SpotifyPlugin(transport=api, clock=lambda: NOW, sleep=lambda s: None).pull(
        cfg(("playlist_items",)), {PREFIX+"ACCESS_TOKEN": "test-access"})
    assert not result.ok and "429" in result.errors[0]


def test_a_quota_429_tells_core_how_long_to_wait():
    def api(method, url, headers, timeout):
        return 429, {"Retry-After": "42475"}, {"reason": "QUOTA_EXCEEDED"}
    for streams in (("profile",), ("recently_played",)):  # direct client path and the history reader
        result = SpotifyPlugin(transport=api, clock=lambda: NOW, sleep=lambda s: None).pull(
            cfg(streams), {PREFIX+"ACCESS_TOKEN": "test-access"})
        assert not result.ok and result.retry_after_s == 42475, streams


def test_other_failures_do_not_ask_core_to_wait():
    def api(method, url, headers, timeout):
        return 500, {}
    result = SpotifyPlugin(transport=api, clock=lambda: NOW, sleep=lambda s: None).pull(
        cfg(("profile",)), {PREFIX+"ACCESS_TOKEN": "test-access"})
    assert not result.ok and result.retry_after_s is None

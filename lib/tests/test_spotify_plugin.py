"""Offline unit tests for SpotifyPlugin (health_check, pagination, options, cursors, hashing)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest

from omnikit.plugins import Plugin, PluginConfig
from omnikit.plugins.providers.spotify import SpotifyPlugin


def _cfg(**kwargs) -> PluginConfig:
    return PluginConfig(plugin_id="spotify", enabled=True, **kwargs)


def test_spotify_manifest_and_atma_compat():
    plugin = SpotifyPlugin()
    assert isinstance(plugin, Plugin)
    m = plugin.manifest()
    assert m.id == "spotify"
    assert m.auth.kind == "oauth2"
    assert m.auth.env_vars == ("OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN",)
    assert {"OMNI_PLUGIN_SPOTIFY_CREDENTIALS_FILE", "OMNI_PLUGIN_SPOTIFY_EXPIRES_AT",
            "OMNI_PLUGIN_SPOTIFY_SCOPES"} <= set(m.auth.optional_env_vars)
    assert {"recently_played", "saved_episodes", "profile", "saved_tracks", "saved_albums",
            "playlists", "followed_artists", "top_tracks", "top_artists", "playback",
            "saved_shows", "saved_audiobooks", "playlist_items", "queue", "devices"} == set(m.stream_names())
    assert m.default_streams() == ("recently_played", "profile")
    assert m.atma_compat.compatible is False
    assert not m.atma_compat.dokim_sources


def test_spotify_health_check_classifications_and_pii_safety():
    secret = "spotify-super-secret-token-888"
    env = {"OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": secret}

    # auth_missing
    missing = SpotifyPlugin(transport=lambda *a: (200, {})).health_check(_cfg(), {})
    assert not missing.ok and missing.status == "auth_missing"

    # ok — opaque id/product only, never email/display_name or token
    def ok_transport(method, url, headers, timeout):
        assert method == "GET"
        assert url.endswith("/me")
        assert headers["Authorization"] == f"Bearer {secret}"
        return 200, {
            "id": "opaque_user_42",
            "product": "premium",
            "email": "listener@example.com",
            "display_name": "Listener Real Name",
        }

    res_ok = SpotifyPlugin(transport=ok_transport).health_check(_cfg(), env)
    assert res_ok.ok and res_ok.status == "ok"
    assert res_ok.account_hint == "user:opaque_user_42 (premium)"
    serialized = json.dumps(res_ok.to_dict())
    assert secret not in serialized
    assert "listener@example.com" not in serialized
    assert "Listener Real Name" not in serialized

    # 401 is expired auth; 403 is an app/scope restriction, not a refresh loop.
    for code in (401, 403):
        r = SpotifyPlugin(transport=lambda *a, c=code: (c, b"unauthorized")).health_check(
            _cfg(), env
        )
        assert not r.ok and r.status == ("auth_expired" if code == 401 else "error")
        assert secret not in r.detail

    # rate_limited (429)
    r429 = SpotifyPlugin(transport=lambda *a: (429, b"rate limited")).health_check(_cfg(), env)
    assert not r429.ok and r429.status == "rate_limited"

    # unreachable (URLError & TimeoutError)
    def unreach(*a):
        raise urllib.error.URLError("dns failure")

    r_unreach = SpotifyPlugin(transport=unreach).health_check(_cfg(), env)
    assert not r_unreach.ok and r_unreach.status == "unreachable"

    def timed_out(*a):
        raise TimeoutError("timed out")

    r_to = SpotifyPlugin(transport=timed_out).health_check(_cfg(), env)
    assert not r_to.ok and r_to.status == "unreachable"

    # server error (500) & bad JSON
    r500 = SpotifyPlugin(transport=lambda *a: (500, b"boom")).health_check(_cfg(), env)
    assert not r500.ok and r500.status == "error"
    r_bad = SpotifyPlugin(transport=lambda *a: (200, b"not-json")).health_check(_cfg(), env)
    assert not r_bad.ok and r_bad.status == "error"


def test_spotify_pull_recently_played_and_saved_episodes_pagination():
    calls = []
    base = "https://mock.spotify.local/v1"

    def fake_transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append((parsed.path, qs))

        if parsed.path.endswith("/me/player/recently-played"):
            if qs.get("page", [None])[0] is None:
                return 200, {
                    "items": [
                        {
                            "played_at": "2026-04-02T15:00:00.000Z",
                            "context": {"type": "playlist"},
                            "track": {
                                "id": "trk-1",
                                "name": "Deep Focus",
                                "artists": [{"name": "Artist A"}, {"name": "Artist B"}],
                                "album": {"name": "Focus Vol 1"},
                                "duration_ms": 215000,
                            },
                        }
                    ],
                    "next": f"{base}/me/player/recently-played?page=2",
                    "cursors": {"after": "1775142000000", "before": "1775142000000"},
                }
            return 200, {
                "items": [
                    {
                        "played_at": "2026-04-02T15:10:00Z",
                        "context": None,
                        "track": {
                            "id": "trk-2",
                            "name": "Ambient Drift",
                            "artists": [{"name": "Artist C"}],
                            "album": {"name": "Drift"},
                            "duration_ms": 180000,
                        },
                    }
                ],
                "next": None,
                "cursors": {"after": "1775142600000"},
            }

        if parsed.path.endswith("/me/episodes"):
            offset = int(qs.get("offset", ["0"])[0])
            if offset == 0:
                return 200, {
                    "items": [
                        {
                            "added_at": "2026-04-02T16:00:00Z",
                            "episode": {
                                "id": "ep-1",
                                "name": "Systems Thinking Ep 1",
                                "show": {"name": "Systems Cast"},
                                "duration_ms": 3600000,
                                "resume_point": {
                                    "fully_played": True,
                                    "resume_position_ms": 3600000,
                                },
                            },
                        }
                    ],
                    "next": f"{base}/me/episodes?limit=25&offset=1&market=US",
                }
            assert offset == 1
            return 200, {
                "items": [
                    {
                        "added_at": "2026-04-01T08:00:00Z",
                        "episode": {
                            "id": "ep-2",
                            "name": "Deep Reading Ep 2",
                            "show": {"name": "Book Club"},
                            "duration_ms": 2400000,
                            "resume_point": {
                                "fully_played": False,
                                "resume_position_ms": 600000,
                            },
                        },
                    }
                ],
                "next": None,
            }

        raise AssertionError(f"unexpected URL: {url}")

    plugin = SpotifyPlugin(transport=fake_transport)
    env = {
        "OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": "tok-123",
        "OMNI_PLUGIN_SPOTIFY_API_BASE": base,
    }
    since_dt = datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc)
    res = plugin.pull(
        _cfg(
            streams=("recently_played", "saved_episodes"),
            options={"page_limit": 25, "market": "US"},
        ),
        env,
        since=since_dt,
    )

    assert res.ok is True
    assert res.counts == {"recently_played": 2, "saved_episodes": 2}
    assert len(res.records) == 4

    # Verify initial recently_played request sent `after` ms cursor matching `since`
    rp_calls = [c for c in calls if c[0].endswith("/me/player/recently-played")]
    assert len(rp_calls) == 2
    assert rp_calls[0][1]["after"] == [str(int(since_dt.timestamp() * 1000))]
    assert rp_calls[0][1]["limit"] == ["25"]

    ep_calls = [c for c in calls if c[0].endswith("/me/episodes")]
    assert len(ep_calls) == 2
    assert ep_calls[0][1]["market"] == ["US"]

    by_type = {}
    for rec in res.records:
        by_type.setdefault(rec.record_type, []).append(rec)

    p1 = by_type["listening_event"][0]
    assert p1.external_id == "play:trk-1:2026-04-02T15:00:00Z"
    assert p1.normalized == {
        "track_id": "trk-1",
        "track_name": "Deep Focus",
        "artists": ["Artist A", "Artist B"],
        "album": "Focus Vol 1",
        "duration_ms": 215000,
        "context_type": "playlist",
        "played_at": "2026-04-02T15:00:00Z",
    }

    p2 = by_type["listening_event"][1]
    assert p2.normalized["context_type"] is None

    e1 = by_type["podcast_episode"][0]
    assert e1.external_id == "episode:ep-1"
    assert e1.normalized == {
        "episode_id": "ep-1",
        "name": "Systems Thinking Ep 1",
        "show_name": "Systems Cast",
        "duration_ms": 3600000,
        "fully_played": True,
        "resume_position_ms": 3600000,
        "added_at": "2026-04-02T16:00:00Z",
    }

    e2 = by_type["podcast_episode"][1]
    assert e2.normalized["fully_played"] is False
    assert e2.normalized["resume_position_ms"] == 600000

    assert res.next_cursor["last_sync_at"] == "2026-04-02T16:00:00Z"
    assert res.next_cursor["recently_played_after_ms"] == 1775142600000


def test_spotify_saved_episodes_offset_pagination_and_cursor_filtering():
    offsets_seen = []

    def offset_transport(method, url, headers, timeout):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        off = int(qs.get("offset", ["0"])[0])
        offsets_seen.append(off)
        if off == 0:
            return 200, {
                "total": 2,
                "items": [
                    {
                        "added_at": "2026-04-05T12:00:00Z",
                        "episode": {"id": "ep-new", "name": "New Ep", "show": {"name": "Show"}},
                    }
                ],
            }
        return 200, {
            "total": 2,
            "items": [
                {
                    "added_at": "2026-04-01T12:00:00Z",
                    "episode": {"id": "ep-old", "name": "Old Ep", "show": {"name": "Show"}},
                }
            ],
        }

    plugin = SpotifyPlugin(transport=offset_transport)
    env = {"OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": "tok"}
    res = plugin.pull(
        _cfg(streams=("saved_episodes",)),
        env,
        cursor={"last_sync_at": "2026-04-02T00:00:00Z"},
    )
    assert res.ok is True
    assert offsets_seen == [0, 1]
    # Library snapshots revisit old saved episodes so playback progress can update.
    assert [r.external_id for r in res.records] == ["episode:ep-new", "episode:ep-old"]
    assert res.next_cursor["last_sync_at"] == "2026-04-05T12:00:00Z"


def test_spotify_empty_poll_preserves_cursor_instead_of_jumping_to_now():
    seen_after = []

    def empty_transport(method, url, headers, timeout):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "after" in qs:
            seen_after.append(qs["after"][0])
        return 200, {"items": [], "next": None, "cursors": None}

    plugin = SpotifyPlugin(transport=empty_transport)
    env = {"OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": "tok"}

    # No prior cursor -> must not invent last_sync_at at now()
    r_none = plugin.pull(_cfg(streams=("recently_played",)), env)
    assert r_none.ok and r_none.records == []
    assert "last_sync_at" not in r_none.next_cursor
    assert "recently_played_after_ms" not in r_none.next_cursor

    # Prior cursor -> preserved verbatim on empty poll
    prior_ts = "2026-04-01T10:00:00Z"
    prior_ms = 1775037600000
    r_kept = plugin.pull(
        _cfg(
            streams=("recently_played",),
            cursor={"last_sync_at": prior_ts, "recently_played_after_ms": prior_ms},
        ),
        env,
    )
    assert r_kept.ok and r_kept.records == []
    assert r_kept.next_cursor["last_sync_at"] == prior_ts
    assert r_kept.next_cursor["recently_played_after_ms"] == prior_ms
    assert seen_after[-1] == str(prior_ms)


def test_spotify_content_hash_determinism():
    play_a = {
        "played_at": "2026-04-02T15:00:00Z",
        "context": {"type": "album", "uri": "spotify:album:1"},
        "track": {
            "id": "trk-9",
            "name": "Track Nine",
            "artists": [{"name": "Solo"}],
            "album": {"name": "LP"},
            "duration_ms": 200000,
            "popularity": 50,
        },
    }
    play_b = {
        **play_a,
        "played_at": "2026-04-02T11:00:00-04:00",  # Same UTC instant
        "track": {**play_a["track"], "popularity": 99},
    }
    play_c = {**play_a, "track": {**play_a["track"], "name": "Track Nine (Remix)"}}

    p = SpotifyPlugin()
    ra = p._normalize_recently_played(play_a)
    rb = p._normalize_recently_played(play_b)
    rc = p._normalize_recently_played(play_c)
    assert ra is not None and rb is not None and rc is not None
    assert ra.content_hash.startswith("sha256:")
    assert ra.content_hash == rb.content_hash
    assert ra.content_hash != rc.content_hash

    ep_a = {
        "added_at": "2026-04-02T16:00:00Z",
        "episode": {
            "id": "ep-9",
            "name": "Episode Nine",
            "show": {"name": "Pod"},
            "duration_ms": 1800000,
            "resume_point": {"fully_played": False, "resume_position_ms": 120000},
        },
    }
    ep_b = {
        **ep_a,
        "episode": {
            **ep_a["episode"],
            "resume_point": {"fully_played": True, "resume_position_ms": 1800000},
        },
    }
    ea = p._normalize_saved_episode(ep_a)
    eb = p._normalize_saved_episode(ep_b)
    assert ea is not None and eb is not None
    assert ea.content_hash != eb.content_hash


def test_spotify_pull_errors_and_secret_option_guard():
    plugin = SpotifyPlugin(transport=lambda *a: (401, b"expired"))

    r_missing = plugin.pull(_cfg(), {})
    assert not r_missing.ok and "OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN" in r_missing.errors[0]

    r_401 = plugin.pull(
        _cfg(streams=("recently_played",)),
        {"OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": "super-secret"},
    )
    assert not r_401.ok and "401" in r_401.errors[0]
    assert "super-secret" not in r_401.errors[0]

    r_unknown = plugin.pull(
        _cfg(streams=("playlists_invalid",)),
        {"OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": "tok"},
    )
    assert not r_unknown.ok and "unknown Spotify stream" in r_unknown.errors[0]

    with pytest.raises(ValueError, match="secrets must not be stored"):
        _cfg(options={"refresh_token": "never-allowed"})


def test_spotify_pagination_rejects_off_origin_next_urls_without_calling_foreign_host():
    for stream, foreign_url in (
        ("recently_played", "https://evil.example/steal?after=1"),
        ("saved_episodes", "http://mock.spotify.local/v1/me/episodes?offset=1"),
    ):
        called_hosts = []

        def transport(method, url, headers, timeout, _foreign=foreign_url):
            parsed = urllib.parse.urlparse(url)
            called_hosts.append((parsed.scheme, parsed.netloc))
            assert (parsed.scheme, parsed.netloc) == ("https", "mock.spotify.local")
            return 200, {"items": [], "next": _foreign}

        res = SpotifyPlugin(transport=transport).pull(
            _cfg(streams=(stream,)),
            {
                "OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN": "super-secret-bearer",
                "OMNI_PLUGIN_SPOTIFY_API_BASE": "https://mock.spotify.local/v1",
            },
        )
        assert res.ok is False
        assert "different origin" in res.errors[0]
        assert "super-secret-bearer" not in res.errors[0]
        assert called_hosts == [("https", "mock.spotify.local")]

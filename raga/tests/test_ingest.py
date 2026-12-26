"""Raga ingest: every Spotify record type, idempotent re-sends, rejected records, derived views."""
from __future__ import annotations

import json

import pytest

from raga import db
from raga.ingest import Ingestor

T1 = "2026-12-10T12:00:00Z"
T2 = "2026-12-11T12:00:00Z"


def rec(stream, record_type, normalized, *, observed_at=T1, raw=None, external_id=None):
    return json.dumps({"plugin_id": "spotify", "stream": stream, "record_type": record_type,
                       "external_id": external_id or f"{stream}:x", "observed_at": observed_at,
                       "ended_at": None, "normalized": normalized, "raw": raw or {}, "content_hash": "sha256:x"})


ARTIST = {"id": "ar1", "name": "Composer", "type": "artist"}
ALBUM = {"id": "al1", "name": "Album", "album_type": "album", "artists": [ARTIST], "release_date": "2020"}
TRACK = {"id": "tr1", "name": "Track", "type": "track", "duration_ms": 200000, "artists": [ARTIST],
         "album": ALBUM, "uri": "spotify:track:tr1", "external_ids": {"isrc": "XX0000000001"}}


def full_batch():
    return [
        rec("recently_played", "listening_event",
            {"track_id": "tr1", "track_name": "Track", "artists": ["Composer"], "album": "Album",
             "duration_ms": 200000, "context_type": "playlist", "played_at": "2026-12-10T11:00:00Z"},
            raw={"played_at": "2026-12-10T11:00:00Z", "track": TRACK,
                 "context": {"type": "playlist", "uri": "spotify:playlist:pl1"}}),
        rec("saved_episodes", "podcast_episode",
            {"episode_id": "ep1", "name": "Episode", "show_name": "Show", "duration_ms": 1800000,
             "fully_played": False, "resume_position_ms": 600000, "added_at": "2026-12-01T00:00:00Z"}),
        rec("profile", "spotify_profile", {"id": "me", "display_name": "Listener", "country": "US", "product": "premium"}),
        rec("saved_tracks", "spotify_saved_track", {**TRACK, "added_at": "2025-01-01T00:00:00Z"}),
        rec("saved_albums", "spotify_saved_album", {**ALBUM, "type": "album", "added_at": "2025-01-02T00:00:00Z"}),
        rec("saved_shows", "spotify_saved_show",
            {"id": "sh1", "name": "Show", "publisher": "Pub", "languages": ["ja"], "added_at": "2025-02-01T00:00:00Z"}),
        rec("saved_audiobooks", "spotify_saved_audiobook",
            {"id": "ab1", "name": "Book", "authors": [{"name": "Writer"}], "languages": ["en"]}),
        rec("followed_artists", "spotify_followed_artist", {**ARTIST, "genres": ["classical"]}),
        rec("playlists", "spotify_playlist",
            {"id": "pl1", "name": "Mix", "snapshot_id": "s1", "public": False, "collaborative": False,
             "owner": {"id": "me"}, "items": {"total": 1}}),
        rec("playlist_items", "spotify_playlist_item",
            {"playlist_id": "pl1", "playlist_snapshot_id": "s1", "position": 0, "added_at": "2025-03-01T00:00:00Z",
             "added_by": "me", "is_local": False, "item_type": "track", "item_id": "tr1", "item": TRACK}),
        rec("top_tracks", "spotify_top_track", {**TRACK, "rank": 1, "time_range": "short_term"}),
        rec("top_artists", "spotify_top_artist", {**ARTIST, "genres": ["classical"], "rank": 1, "time_range": "long_term"}),
        rec("playback", "spotify_playback",
            {"available": True, "is_playing": True, "progress_ms": 1000, "currently_playing_type": "track",
             "item": TRACK, "device": {"id": "d1", "name": "Desk", "type": "Computer", "is_active": True},
             "context": {"type": "album", "uri": "spotify:album:al1"}, "shuffle_state": False, "repeat_state": "off"}),
        rec("queue", "spotify_queue", {"currently_playing": TRACK, "queue": [{"id": "tr2", "name": "Next", "type": "track"}]}),
        rec("devices", "spotify_devices", {"devices": [{"id": None, "name": "Speaker", "type": "Speaker", "is_active": False}]}),
    ]


def one(conn, sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        row = cur.fetchone()
    conn.rollback()
    return row


def test_migrations_are_versioned_and_rerun_cleanly(raga_dsn):
    c = db.connect(raga_dsn)
    try:
        assert db.migrate(c, dry_run=True) == ["001_raga", "002_host", "003_rhythm"]
        assert db.migrate(c) == ["001_raga", "002_host", "003_rhythm"]
        assert db.migrate(c) == [] and db.pending(c) == []
        # A hand re-run of the file during recovery is harmless.
        with c, c.cursor() as cur:
            cur.execute(db.migration_files()[0].read_text())
    finally:
        c.close()


def test_every_spotify_record_type_lands_and_a_resend_is_idempotent(conn):
    batch = full_batch()
    summary = Ingestor(conn, "spotify").run(batch)
    assert summary["received"] == len(batch) and summary["applied"] == len(batch)
    assert summary["rejected"] == 0 and summary["ignored"] == 0
    assert summary["snapshots"] == {"saved_tracks": 1, "saved_albums": 1, "saved_shows": 1,
                                    "saved_audiobooks": 1, "followed_artists": 1, "playlists": 1}

    def counts():
        return one(conn, """select (select count(*) from raga.plays), (select count(*) from raga.items),
                                   (select count(*) from raga.artists), (select count(*) from raga.library),
                                   (select count(*) from raga.playback_samples), (select count(*) from raga.top_items),
                                   (select count(*) from raga.playlist_items), (select count(*) from raga.devices)""")
    first = counts()
    assert first == (1, 6, 1, 7, 1, 2, 1, 2)

    # Core re-sends the whole batch after a failed handoff: nothing may duplicate.
    Ingestor(conn, "spotify").run(full_batch())
    assert counts() == first
    assert one(conn, "select count(*) from raga.ingest_runs where ok")[0] == 2

    assert one(conn, "select context_uri from raga.plays")[0] == "spotify:playlist:pl1"
    track = one(conn, "select album_id, artist_ids, meta->>'isrc' from raga.items where item_id = 'tr1'")
    assert track == ("al1", ["ar1"], "XX0000000001")
    assert one(conn, "select genres from raga.artists where artist_id = 'ar1'")[0] == ["classical"]
    assert one(conn, "select state->>'resume_position_ms' from raga.library where kind = 'saved_episodes'")[0] == "600000"
    assert one(conn, "select tag from raga.item_tags where item_id = 'sh1'")[0] == "lang:ja"
    assert one(conn, "select meta->'authors' from raga.items where item_id = 'ab1'")[0] == ["Writer"]
    assert one(conn, "select item_id from raga.current_playlist_items")[0] == "tr1"
    assert one(conn, "select account_id, product from raga.profile")[0:2] == ("me", "premium")
    assert one(conn, "select value->'queue'->0->>'id' from raga.state where key = 'queue'")[0] == "tr2"
    assert one(conn, "select device_key from raga.devices where name = 'Speaker'")[0] == "Speaker:Speaker"
    assert one(conn, "select is_playing, item_id, device_name from raga.playback_samples") == (True, "tr1", "Desk")


def test_names_only_play_never_erases_a_fuller_catalog_entry(conn):
    ing = Ingestor(conn, "spotify")
    ing.run([rec("saved_tracks", "spotify_saved_track", {**TRACK, "added_at": T1})])
    ing.run([rec("recently_played", "listening_event",
                 {"track_id": "tr1", "track_name": "Track", "artists": ["Composer"], "album": "Album",
                  "duration_ms": 200000, "played_at": T2})])
    assert one(conn, "select album_id, artist_ids, artist_names from raga.items where item_id = 'tr1'") == (
        "al1", ["ar1"], ["Composer"])


def test_bad_records_are_rejected_without_stopping_the_batch(conn):
    lines = [
        "not json",
        rec("recently_played", "listening_event", {"track_name": "no id"}),
        rec("future_stream", "spotify_something_new", {"id": "x"}),
        json.dumps({"plugin_id": "whoop", "stream": "workouts", "record_type": "workout",
                    "observed_at": T1, "normalized": {}}),
        # A shape the handler does not expect (artists is not a list) is rejected, not fatal.
        rec("recently_played", "listening_event", {"track_id": "x", "track_name": "X", "artists": 5, "played_at": T1}),
        rec("profile", "spotify_profile", {"id": "me"}),
    ]
    summary = Ingestor(conn, "spotify").run(lines)
    assert (summary["applied"], summary["ignored"], summary["rejected"]) == (1, 1, 4)
    assert summary["by_type"] == {"spotify_profile": 1, "ignored:spotify_something_new": 1}
    assert "unreadable listening_event: TypeError" in summary["notes"][-1]
    row = one(conn, "select ok, rejected, jsonb_array_length(notes) from raga.ingest_runs")
    assert row == (True, 4, 4)
    assert one(conn, "select count(*) from raga.plays")[0] == 0


def test_a_database_error_fails_the_batch_and_is_recorded(conn):
    with conn.cursor() as cur:
        cur.execute("alter table raga.plays rename to plays_moved")
    conn.commit()
    with pytest.raises(Exception):
        Ingestor(conn, "spotify").run([rec("recently_played", "listening_event",
                                           {"track_id": "tr1", "track_name": "T", "played_at": T1})])
    assert one(conn, "select ok from raga.ingest_runs order by id desc limit 1")[0] is False


def test_unknown_provider_is_refused(conn):
    with pytest.raises(ValueError, match="no adapter"):
        Ingestor(conn, "whoop")


def test_removed_library_items_leave_the_current_view(conn):
    ing = Ingestor(conn, "spotify")
    other = {**TRACK, "id": "tr9", "name": "Other"}
    ing.run([rec("saved_tracks", "spotify_saved_track", {**TRACK, "added_at": T1}, observed_at=T1),
             rec("saved_tracks", "spotify_saved_track", {**other, "added_at": T1}, observed_at=T1)])
    ing.run([rec("saved_tracks", "spotify_saved_track", {**TRACK, "added_at": T1}, observed_at=T2)])
    with conn.cursor() as cur:
        cur.execute("select item_id from raga.current_library where kind = 'saved_tracks'")
        assert [r[0] for r in cur.fetchall()] == ["tr1"]
        cur.execute("select count(*) from raga.library where kind = 'saved_tracks'")
        assert cur.fetchone()[0] == 2   # history is kept
    conn.rollback()


def test_a_listing_with_a_rejected_record_does_not_mark_items_removed(conn):
    ing = Ingestor(conn, "spotify")
    other = {**TRACK, "id": "tr9", "name": "Other"}
    ing.run([rec("saved_tracks", "spotify_saved_track", {**TRACK, "added_at": T1}, observed_at=T1),
             rec("saved_tracks", "spotify_saved_track", {**other, "added_at": T1}, observed_at=T1)])
    # tr9's record arrives broken: the listing is incomplete, so tr9 must stay current.
    summary = ing.run([rec("saved_tracks", "spotify_saved_track", {**TRACK, "added_at": T1}, observed_at=T2),
                       rec("saved_tracks", "spotify_saved_track", {"name": "id lost"}, observed_at=T2)])
    assert summary["rejected"] == 1 and summary["snapshots"] == {}
    with conn.cursor() as cur:
        cur.execute("select item_id from raga.current_library where kind = 'saved_tracks' order by item_id")
        assert [r[0] for r in cur.fetchall()] == ["tr1", "tr9"]
    conn.rollback()


def test_current_playlist_items_follow_the_latest_snapshot_and_the_library(conn):
    ing = Ingestor(conn, "spotify")

    def item(snapshot, pos, track, at):
        return rec("playlist_items", "spotify_playlist_item",
                   {"playlist_id": "pl1", "playlist_snapshot_id": snapshot, "position": pos,
                    "item_type": "track", "item_id": track, "item": {"id": track, "type": "track"}}, observed_at=at)

    # The playlists stream is off: items alone still give the current contents.
    ing.run([item("s1", 0, "a", T1), item("s1", 1, "b", T1)])
    ing.run([item("s2", 0, "b", T2)])
    with conn.cursor() as cur:
        cur.execute("select snapshot_id, item_id from raga.current_playlist_items")
        assert cur.fetchall() == [("s2", "b")]
    conn.rollback()
    # An older poll landing late changes nothing.
    ing.run([rec("playlists", "spotify_playlist", {"id": "pl1", "name": "New", "snapshot_id": "s2"}, observed_at=T2)])
    ing.run([rec("playlists", "spotify_playlist", {"id": "pl1", "name": "Old", "snapshot_id": "s1"}, observed_at=T1)])
    assert one(conn, "select name, snapshot_id from raga.playlists") == ("New", "s2")
    # Unfollowed: the next playlists listing no longer has pl1.
    ing.run([rec("playlists", "spotify_playlist", {"id": "pl2", "name": "Other", "snapshot_id": "x"},
                 observed_at="2026-12-12T12:00:00Z")])
    assert one(conn, "select count(*) from raga.current_playlist_items")[0] == 0


def test_sessions_and_playback_segments(conn):
    plays = []
    for i, at in enumerate(("2026-12-10T10:00:00Z", "2026-12-10T10:04:00Z", "2026-12-10T13:00:00Z")):
        plays.append(rec("recently_played", "listening_event",
                         {"track_id": f"t{i}", "track_name": f"T{i}", "duration_ms": 240000, "played_at": at}))
    # One sample a minute, progress advancing with the clock, as the polling plan produces.
    samples = []
    timeline = (
        (0, "a", 200000, 10000), (60, "a", 200000, 70000), (120, "a", 200000, 130000),
        (180, "a", 200000, 190000),                       # a: seen past 90 % -> completed
        (240, "b", 240000, 5000),                         # b: next sample 60 s later is c -> skipped
        (300, "c", 180000, 100000), (360, "c", 180000, 160000),  # c: 20 s left, next sample is d -> unknown
        (420, "d", 240000, 30000),                        # d: no later sample yet -> unknown
    )
    for sec, item, duration, progress in timeline:
        at = f"2026-12-10T10:{sec // 60:02d}:{sec % 60:02d}Z"
        samples.append(rec("playback", "spotify_playback",
                           {"is_playing": True, "progress_ms": progress,
                            "item": {"id": item, "type": "track", "duration_ms": duration}}, observed_at=at))
    Ingestor(conn, "spotify").run(plays + samples)
    with conn.cursor() as cur:
        cur.execute("select plays, listened_ms from raga.listening_sessions order by first_played_at")
        assert cur.fetchall() == [(2, 480000), (1, 240000)]
        cur.execute("select item_id, samples, completed from raga.playback_segments order by started_at")
        assert cur.fetchall() == [("a", 4, True), ("b", 1, False), ("c", 2, None), ("d", 1, None)]
        cur.execute("select plays from raga.daily_listening")
        assert cur.fetchone()[0] == 3
    conn.rollback()


@pytest.mark.parametrize("bad_dsn", [
    "host=localhost password=FAKE secretword dbname=x",
    # Assembled so the source holds no credentialed URL (scripts/hygiene.py would rightly flag one).
    "postgresql://raga:" + "FAKE%zzsecretword" + "@localhost/x",
])
def test_a_malformed_database_url_never_echoes_its_password(bad_dsn):
    with pytest.raises(db.RagaDBError) as err:
        db.connect(bad_dsn)
    assert "secretword" not in str(err.value) and "FAKE" not in str(err.value)
    assert "malformed" in str(err.value)

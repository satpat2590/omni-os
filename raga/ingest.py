"""Turn canonical plugin records (JSONL from core's handoff) into Raga's tables.

Every write is an upsert keyed on provider identity, because core re-sends a whole batch when a
handoff fails. A record Raga cannot read is rejected and counted, never allowed to fail the batch:
one bad record must not stop the feed. Database errors do fail the batch, so core retries it.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

PROVIDERS = ("spotify",)
# Streams whose every poll lists the whole collection, so absence from the latest listing means
# the item was removed. saved_episodes is incremental and is not one of them.
SNAPSHOT_STREAMS = ("saved_tracks", "saved_albums", "saved_shows", "saved_audiobooks",
                    "followed_artists", "playlists")
LIBRARY_ITEM_TYPES = {"saved_tracks": "track", "saved_albums": "album", "saved_shows": "show",
                      "saved_audiobooks": "audiobook"}
RAW_WRAPPERS = {"saved_tracks": "track", "saved_albums": "album", "saved_shows": "show",
                "saved_audiobooks": "audiobook"}
META_KEYS = ("isrc", "album_type", "total_tracks", "total_episodes", "total_chapters", "label",
             "media_type", "edition", "is_local", "track_number", "disc_number")
MAX_NOTES = 20


class RejectedRecord(ValueError):
    """A record that is not shaped the way its record_type promises."""


def _dict(value) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _names(values) -> List[str]:
    out = []
    for v in values or []:
        name = v.get("name") if isinstance(v, dict) else v
        if isinstance(name, str) and name:
            out.append(name)
    return out


class Ingestor:
    def __init__(self, conn, provider: str):
        if provider not in PROVIDERS:
            raise ValueError(f"Raga has no adapter for provider {provider!r}; known: {', '.join(PROVIDERS)}")
        self.conn = conn
        self.provider = provider
        self.handlers: Dict[str, Callable[[Any, Dict[str, Any]], None]] = {
            "listening_event": self._listening_event,
            "podcast_episode": self._saved_episode,
            "spotify_profile": self._profile,
            "spotify_saved_track": self._library_item,
            "spotify_saved_album": self._library_item,
            "spotify_saved_show": self._library_item,
            "spotify_saved_audiobook": self._library_item,
            "spotify_followed_artist": self._followed_artist,
            "spotify_playlist": self._playlist,
            "spotify_playlist_item": self._playlist_item,
            "spotify_top_track": self._top_item,
            "spotify_top_artist": self._top_item,
            "spotify_playback": self._playback,
            "spotify_queue": self._queue,
            "spotify_devices": self._devices,
        }

    # -- catalog -------------------------------------------------------------------------------

    def upsert_artist(self, cur, obj: Dict[str, Any]) -> Optional[str]:
        if not isinstance(obj, dict) or not obj.get("id"):
            return None
        genres = [g for g in obj.get("genres") or [] if isinstance(g, str)]
        followers = _dict(obj.get("followers")).get("total")
        cur.execute(
            """
            insert into raga.artists (provider, artist_id, name, genres, popularity, followers, uri)
            values (%s, %s, %s, %s, %s, %s, %s)
            on conflict (provider, artist_id) do update set
                name       = coalesce(excluded.name, raga.artists.name),
                genres     = case when cardinality(excluded.genres) > 0 then excluded.genres
                                  else raga.artists.genres end,
                popularity = coalesce(excluded.popularity, raga.artists.popularity),
                followers  = coalesce(excluded.followers, raga.artists.followers),
                uri        = coalesce(excluded.uri, raga.artists.uri),
                updated_at = now()
            """,
            (self.provider, str(obj["id"]), obj.get("name"), genres, _int(obj.get("popularity")),
             _int(followers), obj.get("uri")),
        )
        return str(obj["id"])

    def upsert_item(self, cur, obj: Dict[str, Any], item_type: Optional[str] = None) -> Optional[Tuple[str, str]]:
        """Upsert a track, episode, show, audiobook or album, and the artists/album/show it names.

        Partial objects (names only) never overwrite fuller ones already stored.
        """
        if not isinstance(obj, dict) or not obj.get("id"):
            return None
        kind = item_type or obj.get("type") or "track"
        artists = obj.get("artists") or []
        artist_ids = [str(a["id"]) for a in artists if isinstance(a, dict) and a.get("id")]
        for artist in artists:
            if isinstance(artist, dict):
                self.upsert_artist(cur, artist)
        album = obj.get("album")
        album_id = album_name = None
        if isinstance(album, dict):
            album_id, album_name = album.get("id"), album.get("name")
            if album_id and kind != "album":
                self.upsert_item(cur, album, "album")
        elif isinstance(album, str):
            album_name = album
        show = _dict(obj.get("show"))
        if show.get("id") and kind != "show":
            self.upsert_item(cur, show, "show")
        languages = [x for x in obj.get("languages") or [] if isinstance(x, str)]
        if not languages and isinstance(obj.get("language"), str):
            languages = [obj["language"]]
        meta = {k: obj[k] for k in META_KEYS if k in obj and obj[k] is not None}
        for key in ("authors", "narrators"):
            if obj.get(key):
                meta[key] = _names(obj[key])
        ext_ids = _dict(obj.get("external_ids"))
        if ext_ids.get("isrc"):
            meta["isrc"] = ext_ids["isrc"]
        cur.execute(
            """
            insert into raga.items (provider, item_type, item_id, name, duration_ms, explicit, popularity,
                                    uri, artist_ids, artist_names, album_id, album_name, show_id,
                                    show_name, publisher, languages, release_date, meta)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            on conflict (provider, item_type, item_id) do update set
                name         = coalesce(excluded.name, raga.items.name),
                duration_ms  = coalesce(excluded.duration_ms, raga.items.duration_ms),
                explicit     = coalesce(excluded.explicit, raga.items.explicit),
                popularity   = coalesce(excluded.popularity, raga.items.popularity),
                uri          = coalesce(excluded.uri, raga.items.uri),
                artist_ids   = case when cardinality(excluded.artist_ids) > 0 then excluded.artist_ids
                                    else raga.items.artist_ids end,
                artist_names = case when cardinality(excluded.artist_names) > 0 then excluded.artist_names
                                    else raga.items.artist_names end,
                album_id     = coalesce(excluded.album_id, raga.items.album_id),
                album_name   = coalesce(excluded.album_name, raga.items.album_name),
                show_id      = coalesce(excluded.show_id, raga.items.show_id),
                show_name    = coalesce(excluded.show_name, raga.items.show_name),
                publisher    = coalesce(excluded.publisher, raga.items.publisher),
                languages    = case when cardinality(excluded.languages) > 0 then excluded.languages
                                    else raga.items.languages end,
                release_date = coalesce(excluded.release_date, raga.items.release_date),
                meta         = raga.items.meta || excluded.meta,
                updated_at   = now()
            """,
            (self.provider, kind, str(obj["id"]), obj.get("name") or None, _int(obj.get("duration_ms")),
             obj.get("explicit") if isinstance(obj.get("explicit"), bool) else None,
             _int(obj.get("popularity")), obj.get("uri"), artist_ids, _names(artists),
             album_id, album_name, show.get("id"), show.get("name") or obj.get("show_name"),
             obj.get("publisher") or show.get("publisher"), languages, obj.get("release_date"),
             json.dumps(meta, sort_keys=True, default=str)),
        )
        for lang in languages:
            cur.execute(
                "insert into raga.item_tags (provider, item_type, item_id, tag, source) "
                "values (%s, %s, %s, %s, %s) on conflict do nothing",
                (self.provider, kind, str(obj["id"]), "lang:" + lang.lower(), self.provider),
            )
        return kind, str(obj["id"])

    def touch_library(self, cur, kind: str, item_id: str, seen_at: str, added_at=None, state=None) -> None:
        cur.execute(
            """
            insert into raga.library (provider, kind, item_id, added_at, state, first_seen_at, last_seen_at)
            values (%s, %s, %s, %s, %s::jsonb, %s, %s)
            on conflict (provider, kind, item_id) do update set
                added_at     = coalesce(excluded.added_at, raga.library.added_at),
                state        = raga.library.state || excluded.state,
                last_seen_at = greatest(raga.library.last_seen_at, excluded.last_seen_at)
            """,
            (self.provider, kind, item_id, added_at, json.dumps(state or {}, sort_keys=True), seen_at, seen_at),
        )

    # -- record types ------------------------------------------------------------------------

    def _listening_event(self, cur, rec):
        n, raw = rec["normalized"], _dict(rec.get("raw"))
        played_at = n.get("played_at") or raw.get("played_at")
        track = _dict(raw.get("track"))
        if not track.get("id"):
            # Without the raw payload only names are known; ids of artists and album are not.
            track = {"id": n.get("track_id"), "name": n.get("track_name"), "duration_ms": n.get("duration_ms"),
                     "artists": n.get("artists") or [], "album": n.get("album"), "type": "track"}
        if not track.get("id") or not played_at:
            raise RejectedRecord("listening_event without track id or played_at")
        self.upsert_item(cur, track, "track")
        context = _dict(raw.get("context"))
        cur.execute(
            """
            insert into raga.plays (provider, item_type, item_id, played_at, duration_ms, context_type,
                                    context_uri, source)
            values (%s, 'track', %s, %s, %s, %s, %s, %s)
            on conflict (provider, item_type, item_id, played_at) do update set
                duration_ms  = coalesce(excluded.duration_ms, raga.plays.duration_ms),
                context_type = coalesce(excluded.context_type, raga.plays.context_type),
                context_uri  = coalesce(excluded.context_uri, raga.plays.context_uri)
            """,
            (self.provider, str(track["id"]), played_at, _int(track.get("duration_ms") or n.get("duration_ms")),
             context.get("type") or n.get("context_type"), context.get("uri"), rec.get("stream") or "recently_played"),
        )

    def _saved_episode(self, cur, rec):
        n, raw = rec["normalized"], _dict(rec.get("raw"))
        episode = _dict(raw.get("episode"))
        if not episode.get("id"):
            episode = {"id": n.get("episode_id"), "name": n.get("name"), "duration_ms": n.get("duration_ms"),
                       "show_name": n.get("show_name"), "type": "episode"}
        if not episode.get("id"):
            raise RejectedRecord("podcast_episode without episode id")
        self.upsert_item(cur, episode, "episode")
        state = {k: n[k] for k in ("fully_played", "resume_position_ms") if k in n}
        self.touch_library(cur, "saved_episodes", str(episode["id"]), rec["observed_at"],
                           n.get("added_at") or raw.get("added_at"), state)

    def _profile(self, cur, rec):
        n = rec["normalized"]
        if not n.get("id"):
            raise RejectedRecord("profile without id")
        cur.execute(
            """
            insert into raga.profile (provider, account_id, display_name, country, product, updated_at)
            values (%s, %s, %s, %s, %s, now())
            on conflict (provider) do update set
                account_id = excluded.account_id,
                display_name = coalesce(excluded.display_name, raga.profile.display_name),
                country = coalesce(excluded.country, raga.profile.country),
                product = coalesce(excluded.product, raga.profile.product),
                updated_at = now()
            """,
            (self.provider, str(n["id"]), n.get("display_name"), n.get("country"), n.get("product")),
        )

    def _entity(self, rec) -> Dict[str, Any]:
        """The fullest object a library record carries: the raw wrapped entity, else normalized."""
        wrapper = RAW_WRAPPERS.get(rec.get("stream"))
        raw = _dict(rec.get("raw"))
        entity = _dict(raw.get(wrapper)) if wrapper else raw
        return entity if entity.get("id") else dict(rec["normalized"])

    def _library_item(self, cur, rec):
        stream = rec.get("stream")
        item_type = LIBRARY_ITEM_TYPES.get(stream)
        if item_type is None:
            raise RejectedRecord(f"library record from unknown stream {stream!r}")
        obj = self._entity(rec)
        key = self.upsert_item(cur, obj, item_type)
        if key is None:
            raise RejectedRecord(f"{stream} record without id")
        added_at = rec["normalized"].get("added_at") or _dict(rec.get("raw")).get("added_at")
        self.touch_library(cur, stream, key[1], rec["observed_at"], added_at)

    def _followed_artist(self, cur, rec):
        obj = self._entity(rec)
        artist_id = self.upsert_artist(cur, obj)
        if artist_id is None:
            raise RejectedRecord("followed artist without id")
        self.touch_library(cur, "followed_artists", artist_id, rec["observed_at"])

    def _playlist(self, cur, rec):
        n = self._entity(rec)
        if not n.get("id"):
            raise RejectedRecord("playlist without id")
        total = _dict(n.get("items")).get("total")
        if total is None:
            total = _dict(n.get("tracks")).get("total")
        cur.execute(
            """
            insert into raga.playlists (provider, playlist_id, name, description, owner_id, public,
                                        collaborative, snapshot_id, item_total, uri, updated_at)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (provider, playlist_id) do update set
                name = excluded.name, description = excluded.description, owner_id = excluded.owner_id,
                public = excluded.public, collaborative = excluded.collaborative,
                snapshot_id = excluded.snapshot_id, item_total = excluded.item_total,
                uri = coalesce(excluded.uri, raga.playlists.uri), updated_at = excluded.updated_at
            where raga.playlists.updated_at <= excluded.updated_at   -- an older poll never wins
            """,
            (self.provider, str(n["id"]), n.get("name"), n.get("description"), _dict(n.get("owner")).get("id"),
             n.get("public") if isinstance(n.get("public"), bool) else None,
             n.get("collaborative") if isinstance(n.get("collaborative"), bool) else None,
             n.get("snapshot_id"), _int(total), n.get("uri"), rec["observed_at"]),
        )
        self.touch_library(cur, "playlists", str(n["id"]), rec["observed_at"])

    def _playlist_item(self, cur, rec):
        n = rec["normalized"]
        if not n.get("playlist_id") or _int(n.get("position")) is None:
            raise RejectedRecord("playlist item without playlist id or position")
        item = _dict(n.get("item"))
        key = self.upsert_item(cur, item, n.get("item_type") or item.get("type")) if item.get("id") else None
        cur.execute(
            """
            insert into raga.playlist_items (provider, playlist_id, snapshot_id, position, item_type, item_id,
                                             added_at, added_by, is_local, seen_at)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (provider, playlist_id, snapshot_id, position) do update set
                item_type = excluded.item_type, item_id = excluded.item_id, added_at = excluded.added_at,
                added_by = excluded.added_by, is_local = excluded.is_local,
                seen_at = greatest(raga.playlist_items.seen_at, excluded.seen_at)
            """,
            (self.provider, str(n["playlist_id"]), n.get("playlist_snapshot_id") or "", _int(n["position"]),
             key[0] if key else n.get("item_type"), key[1] if key else n.get("item_id"),
             n.get("added_at"), n.get("added_by"), bool(n.get("is_local")), rec["observed_at"]),
        )

    def _top_item(self, cur, rec):
        n = rec["normalized"]
        rank, time_range = _int(n.get("rank")), n.get("time_range")
        if rank is None or not time_range:
            raise RejectedRecord("top item without rank or time_range")
        if rec["record_type"] == "spotify_top_artist":
            kind, item_id = "artists", self.upsert_artist(cur, n)
        else:
            kind, key = "tracks", self.upsert_item(cur, n, "track")
            item_id = key[1] if key else None
        if item_id is None:
            raise RejectedRecord("top item without id")
        cur.execute(
            """
            insert into raga.top_items (provider, kind, time_range, taken_on, rank, item_id)
            values (%s, %s, %s, (%s::timestamptz at time zone 'UTC')::date, %s, %s)
            on conflict (provider, kind, time_range, taken_on, rank) do update set item_id = excluded.item_id
            """,
            (self.provider, kind, time_range, rec["observed_at"], rank, item_id),
        )

    def _upsert_device(self, cur, device: Dict[str, Any], seen_at: str) -> Optional[str]:
        if not device or not (device.get("id") or device.get("name")):
            return None
        key = str(device.get("id") or f"{device.get('name')}:{device.get('type')}")
        active = device.get("is_active") is True
        cur.execute(
            """
            insert into raga.devices (provider, device_key, device_id, name, type, is_active, volume_percent,
                                      last_seen_at, last_active_at)
            values (%s, %s, %s, %s, %s, %s, %s, %s, case when %s then %s::timestamptz end)
            on conflict (provider, device_key) do update set
                name = coalesce(excluded.name, raga.devices.name),
                type = coalesce(excluded.type, raga.devices.type),
                is_active = excluded.is_active,
                volume_percent = coalesce(excluded.volume_percent, raga.devices.volume_percent),
                last_seen_at = greatest(raga.devices.last_seen_at, excluded.last_seen_at),
                last_active_at = greatest(raga.devices.last_active_at, excluded.last_active_at)
            """,
            (self.provider, key, device.get("id"), device.get("name"), device.get("type"), active,
             _int(device.get("volume_percent")), seen_at, active, seen_at),
        )
        return key

    def _playback(self, cur, rec):
        n, at = rec["normalized"], rec["observed_at"]
        item = _dict(n.get("item"))
        key = self.upsert_item(cur, item, item.get("type") or n.get("currently_playing_type")) if item.get("id") else None
        device = _dict(n.get("device"))
        self._upsert_device(cur, device, at)
        context = _dict(n.get("context"))
        cur.execute(
            """
            insert into raga.playback_samples (provider, sampled_at, is_playing, item_type, item_id, progress_ms,
                                               duration_ms, device_id, device_name, device_type, context_type,
                                               context_uri, shuffle_state, repeat_state)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (provider, sampled_at) do nothing
            """,
            (self.provider, at, n.get("is_playing") if isinstance(n.get("is_playing"), bool) else False,
             key[0] if key else (n.get("currently_playing_type") if item else None), key[1] if key else None,
             _int(n.get("progress_ms")), _int(item.get("duration_ms")), device.get("id"), device.get("name"),
             device.get("type"), context.get("type"), context.get("uri"),
             n.get("shuffle_state") if isinstance(n.get("shuffle_state"), bool) else None, n.get("repeat_state")),
        )

    def _queue(self, cur, rec):
        n = rec["normalized"]
        queue = [q for q in n.get("queue") or [] if isinstance(q, dict)]
        for entry in [_dict(n.get("currently_playing"))] + queue:
            if entry.get("id"):
                self.upsert_item(cur, entry)
        value = {"currently_playing": _dict(n.get("currently_playing")).get("id"),
                 "queue": [{"type": q.get("type"), "id": q.get("id")} for q in queue]}
        cur.execute(
            """
            insert into raga.state (provider, key, value, updated_at) values (%s, 'queue', %s::jsonb, %s)
            on conflict (provider, key) do update set value = excluded.value, updated_at = excluded.updated_at
            where raga.state.updated_at <= excluded.updated_at
            """,
            (self.provider, json.dumps(value, sort_keys=True), rec["observed_at"]),
        )

    def _devices(self, cur, rec):
        for device in rec["normalized"].get("devices") or []:
            if isinstance(device, dict):
                self._upsert_device(cur, device, rec["observed_at"])

    # -- batch -------------------------------------------------------------------------------

    def run(self, lines: Iterable[str]) -> Dict[str, Any]:
        """Apply one batch in one transaction. Raises on database errors so core retries the batch."""
        import psycopg2

        counts: Counter = Counter()
        summary = {"provider": self.provider, "received": 0, "applied": 0, "ignored": 0, "rejected": 0}
        notes: List[str] = []
        snapshots: Dict[str, Dict[str, Any]] = {}
        # A listing with a rejected record is incomplete: recording it would mark that item removed.
        incomplete: set = set()

        def reject(line_no: int, reason: str, stream: Optional[str] = None) -> None:
            if stream:
                incomplete.add(stream)
            summary["rejected"] += 1
            if len(notes) < MAX_NOTES:
                notes.append(f"line {line_no}: {reason}")

        conn = self.conn
        try:
            with conn.cursor() as cur:
                cur.execute("insert into raga.ingest_runs (provider) values (%s) returning id", (self.provider,))
                run_id = cur.fetchone()[0]
                for line_no, line in enumerate(lines, 1):
                    if not line.strip():
                        continue
                    summary["received"] += 1
                    try:
                        rec = json.loads(line)
                        if not isinstance(rec, dict) or not isinstance(rec.get("normalized"), dict):
                            raise RejectedRecord("not a plugin record")
                        if rec.get("plugin_id") not in (None, self.provider):
                            raise RejectedRecord(f"record from {rec.get('plugin_id')!r}, expected {self.provider!r}")
                        if not rec.get("observed_at"):
                            raise RejectedRecord("record without observed_at")
                    except (ValueError, RejectedRecord) as exc:
                        reject(line_no, str(exc) if isinstance(exc, RejectedRecord) else "not valid JSON")
                        continue
                    handler = self.handlers.get(rec.get("record_type"))
                    if handler is None:
                        summary["ignored"] += 1
                        counts["ignored:" + str(rec.get("record_type"))] += 1
                        continue
                    cur.execute("savepoint raga_record")
                    try:
                        handler(cur, rec)
                    except RejectedRecord as exc:
                        cur.execute("rollback to savepoint raga_record")
                        reject(line_no, str(exc), rec.get("stream"))
                        continue
                    except (psycopg2.DataError, psycopg2.IntegrityError) as exc:
                        cur.execute("rollback to savepoint raga_record")
                        reject(line_no, type(exc).__name__ + ": " + str(exc).strip().splitlines()[0], rec.get("stream"))
                        continue
                    except psycopg2.Error:
                        raise   # schema or connection trouble: fail the batch so core retries it
                    except Exception as exc:  # an unexpected shape must not wedge the feed
                        cur.execute("rollback to savepoint raga_record")
                        reject(line_no, f"unreadable {rec.get('record_type')}: {type(exc).__name__}", rec.get("stream"))
                        continue
                    cur.execute("release savepoint raga_record")
                    summary["applied"] += 1
                    counts[rec["record_type"]] += 1
                    stream = rec.get("stream")
                    if stream in SNAPSHOT_STREAMS:
                        snap = snapshots.setdefault(stream, {"taken_at": rec["observed_at"], "items": 0})
                        snap["items"] += 1
                        snap["taken_at"] = max(snap["taken_at"], rec["observed_at"])
                for stream in incomplete:
                    snapshots.pop(stream, None)
                for stream, snap in snapshots.items():
                    cur.execute(
                        "insert into raga.snapshots (provider, stream, taken_at, items) values (%s, %s, %s, %s) "
                        "on conflict (provider, stream, taken_at) do update set items = excluded.items",
                        (self.provider, stream, snap["taken_at"], snap["items"]),
                    )
                cur.execute(
                    """
                    update raga.ingest_runs set finished_at = now(), received = %s, applied = %s, ignored = %s,
                           rejected = %s, by_type = %s::jsonb, notes = %s::jsonb, ok = true
                    where id = %s
                    """,
                    (summary["received"], summary["applied"], summary["ignored"], summary["rejected"],
                     json.dumps(dict(counts), sort_keys=True), json.dumps(notes), run_id),
                )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            detail = type(exc).__name__ + ": " + (str(exc).strip().splitlines() or [""])[0]
            try:  # best effort: the database may be the thing that failed
                with conn.cursor() as cur:
                    cur.execute(
                        "insert into raga.ingest_runs (provider, finished_at, received, ok, error) "
                        "values (%s, now(), %s, false, %s)",
                        (self.provider, summary["received"], detail[:500]),
                    )
                conn.commit()
            except psycopg2.Error:
                pass
            raise
        summary["run_id"] = run_id
        summary["by_type"] = dict(counts)
        summary["snapshots"] = {s: v["items"] for s, v in snapshots.items()}
        if notes:
            summary["notes"] = notes
        return summary

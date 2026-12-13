"""Non-secret Spotify extraction settings and scope requirements."""
from __future__ import annotations

from .spotify_auth import resolve_scopes

# endpoint, record type, required scopes, default polling interval in seconds
STREAMS = {
    "recently_played": ("/me/player/recently-played", "listening_event", ("user-read-recently-played",), 300),
    "saved_episodes": ("/me/episodes", "podcast_episode", ("user-library-read",), 3600),
    "profile": ("/me", "spotify_profile", (), 86400),
    "saved_tracks": ("/me/tracks", "spotify_saved_track", ("user-library-read",), 3600),
    "saved_albums": ("/me/albums", "spotify_saved_album", ("user-library-read",), 3600),
    "playlists": ("/me/playlists", "spotify_playlist", (), 3600),
    "followed_artists": ("/me/following?type=artist", "spotify_followed_artist", ("user-follow-read",), 86400),
    "top_tracks": ("/me/top/tracks", "spotify_top_track", ("user-top-read",), 86400),
    "top_artists": ("/me/top/artists", "spotify_top_artist", ("user-top-read",), 86400),
    "playback": ("/me/player", "spotify_playback", ("user-read-playback-state",), 60),
    "saved_shows": ("/me/shows", "spotify_saved_show", ("user-library-read",), 3600),
    "saved_audiobooks": ("/me/audiobooks", "spotify_saved_audiobook", ("user-library-read",), 3600),
    # Fans out over the owner's playlists; a playlist is re-read only when its snapshot_id changed.
    "playlist_items": ("/playlists/{id}/items", "spotify_playlist_item", ("playlist-read-private",), 3600),
    "queue": ("/me/player/queue", "spotify_queue", ("user-read-currently-playing", "user-read-playback-state"), 60),
    "devices": ("/me/player/devices", "spotify_devices", ("user-read-playback-state",), 300),
}
# Streams answered by one object rather than a paged list.
SINGLE_OBJECT_STREAMS = ("profile", "playback", "queue", "devices")
# Library pages wrap each entity in an object holding added_at.
LIBRARY_WRAPPERS = {"saved_tracks": "track", "saved_albums": "album", "saved_shows": "show",
                    "saved_audiobooks": "audiobook"}
COMMON_FIELDS = ("id", "name", "uri", "external_urls", "artists", "album", "type", "duration_ms")
FIELDS = {
    "recently_played": ("track_id", "track_name", "artists", "album", "duration_ms", "context_type", "played_at"),
    "saved_episodes": ("episode_id", "name", "show_name", "duration_ms", "fully_played", "resume_position_ms", "added_at"),
    "profile": ("id", "display_name", "uri", "external_urls", "country", "product", "email"),
    "playlists": ("id", "name", "uri", "external_urls", "description", "public", "collaborative", "snapshot_id", "owner", "items", "tracks"),
    "playback": ("available", "is_playing", "progress_ms", "currently_playing_type", "item", "context", "device", "repeat_state", "shuffle_state"),
    "saved_tracks": COMMON_FIELDS + ("added_at",),
    "saved_albums": COMMON_FIELDS + ("added_at",),
    "followed_artists": COMMON_FIELDS + ("genres",),
    "top_tracks": COMMON_FIELDS + ("rank", "time_range"),
    "top_artists": COMMON_FIELDS + ("genres", "rank", "time_range"),
    "saved_shows": ("id", "name", "uri", "external_urls", "type", "publisher", "description", "languages",
                    "media_type", "total_episodes", "explicit", "added_at"),
    "saved_audiobooks": ("id", "name", "uri", "external_urls", "type", "authors", "narrators", "publisher",
                         "description", "languages", "total_chapters", "edition", "explicit", "added_at"),
    "playlist_items": ("playlist_id", "playlist_snapshot_id", "position", "added_at", "added_by", "is_local",
                       "item_type", "item_id", "item"),
    "queue": ("currently_playing", "queue"),
    "devices": ("devices",),
}


def integer(value, name, minimum, maximum):
    if type(value) is not int:
        raise ValueError(name + " must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError(name + " must be an integer") from None
    if str(value) != str(result) or not minimum <= result <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return result


def validate_options(options):
    allowed = {"scope_preset", "scopes", "stream_intervals", "store_raw", "fields", "lookback_days",
               "page_limit", "limit", "max_pages", "market", "time_range", "api_base_url", "retention_days", "credentials_file", "snapshot_mode", "request_timeout_s", "max_retries", "max_retry_after_s"}
    if set(options) - allowed:
        raise ValueError("unknown Spotify option(s): " + ", ".join(sorted(set(options) - allowed)))
    if "credentials_file" in options:
        value = options["credentials_file"]
        if not isinstance(value, str) or not value.endswith(".env"):
            raise ValueError("credentials_file must name a private .env file")
    resolve_scopes(options.get("scope_preset", "all"), options.get("scopes"))
    for key, lo, hi in (("request_timeout_s", 1, 120), ("max_retries", 0, 5), ("max_retry_after_s", 0, 60), ("lookback_days", 1, 365), ("page_limit", 1, 50), ("limit", 1, 50), ("max_pages", 1, 1000)):
        if key in options:
            integer(options[key], key, lo, hi)
    if options.get("snapshot_mode", "latest") not in ("latest", "history"):
        raise ValueError("snapshot_mode must be latest or history")
    if "store_raw" in options and not isinstance(options["store_raw"], bool):
        raise ValueError("store_raw must be true or false")
    if options.get("time_range", "medium_term") not in ("short_term", "medium_term", "long_term"):
        raise ValueError("time_range must be short_term, medium_term, or long_term")
    intervals = options.get("stream_intervals", {})
    if not isinstance(intervals, dict) or set(intervals) - STREAMS.keys():
        raise ValueError("stream_intervals must map supported stream names to seconds")
    for stream, interval in intervals.items():
        integer(interval, "stream_intervals." + stream, 10, 2678400)
    fields = options.get("fields", {})
    if not isinstance(fields, dict) or set(fields) - STREAMS.keys():
        raise ValueError("fields must map supported stream names to field lists")
    for stream, names in fields.items():
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names) or set(names) - set(FIELDS[stream]):
            raise ValueError("unsupported field selection for " + stream)
    retention = options.get("retention_days", {})
    if not isinstance(retention, dict) or set(retention) - STREAMS.keys():
        raise ValueError("retention_days must map streams to a positive number of days or null")
    for stream, days in retention.items():
        if days is not None:
            integer(days, "retention_days." + stream, 1, 36500)
    return dict(options)

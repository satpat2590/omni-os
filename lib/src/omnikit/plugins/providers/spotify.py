"""Spotify Web API v1 plugin provider.

Reads credentials strictly from environment variables (injected via ``omni-svc``):
    OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN    (required)
    OMNI_PLUGIN_SPOTIFY_REFRESH_TOKEN   (optional)
    OMNI_PLUGIN_SPOTIFY_CLIENT_ID       (optional)
    OMNI_PLUGIN_SPOTIFY_CLIENT_SECRET   (optional)
    OMNI_PLUGIN_SPOTIFY_API_BASE        (optional; default https://api.spotify.com/v1)

Uses stdlib ``urllib.request`` with an injectable ``transport`` callable so tests run
100% offline with zero live credentials.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from ..contract import (
    AtmaCompatSpec,
    AuthSpec,
    HealthResult,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    StreamSpec,
    SyncResult,
    ensure_utc,
    format_utc,
)

DEFAULT_API_BASE = "https://api.spotify.com/v1"
DEFAULT_TIMEOUT_S = 10.0
HEALTH_TIMEOUT_S = 5.0
DEFAULT_LOOKBACK_DAYS = 7
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 50
MAX_PAGES = 100
USER_AGENT = "omnikit-plugin-spotify/1.0"

TransportResponse = Union[
    Tuple[int, Union[bytes, str, Dict[str, Any]]],
    Tuple[int, Mapping[str, str], Union[bytes, str, Dict[str, Any]]],
]
HttpTransport = Callable[[str, str, Dict[str, str], float], TransportResponse]


def _default_urllib_transport(
    method: str,
    url: str,
    headers: Dict[str, str],
    timeout: float,
) -> Tuple[int, Dict[str, str], bytes]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **headers}
    req = urllib.request.Request(url, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or 200
            raw = resp.read()
            resp_headers = dict(resp.headers.items()) if resp.headers else {}
            return int(status), resp_headers, raw
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001
            body = b""
        resp_headers = dict(exc.headers.items()) if exc.headers else {}
        return int(exc.code), resp_headers, body


def _int_or_none(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _dt_to_epoch_ms(dt: datetime) -> int:
    return int(ensure_utc(dt).timestamp() * 1000)


def _validate_same_origin_next_url(next_url: str, *, api_base: str, endpoint: str) -> str:
    base_parsed = urllib.parse.urlparse(api_base)
    next_parsed = urllib.parse.urlparse(next_url)
    base_origin = (base_parsed.scheme.lower(), base_parsed.netloc.lower())
    next_origin = (next_parsed.scheme.lower(), next_parsed.netloc.lower())
    if not next_parsed.scheme or not next_parsed.netloc or next_origin != base_origin:
        raise RuntimeError(
            f"Spotify pagination next URL on {endpoint} points to a different origin"
        )
    return next_url


class SpotifyPlugin:
    """Spotify Web API v1 provider emitting ``listening_event`` and ``podcast_episode`` records."""

    ENV_ACCESS_TOKEN = "OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN"
    ENV_REFRESH_TOKEN = "OMNI_PLUGIN_SPOTIFY_REFRESH_TOKEN"
    ENV_CLIENT_ID = "OMNI_PLUGIN_SPOTIFY_CLIENT_ID"
    ENV_CLIENT_SECRET = "OMNI_PLUGIN_SPOTIFY_CLIENT_SECRET"
    ENV_API_BASE = "OMNI_PLUGIN_SPOTIFY_API_BASE"

    _MANIFEST = PluginManifest(
        id="spotify",
        version="1.0.0",
        display_name="Spotify",
        description=(
            "Spotify Web API v1 connector pulling recently played listening events "
            "and saved podcast episodes."
        ),
        auth=AuthSpec(
            kind="oauth2",
            env_vars=(ENV_ACCESS_TOKEN,),
            optional_env_vars=(
                ENV_REFRESH_TOKEN,
                ENV_CLIENT_ID,
                ENV_CLIENT_SECRET,
                ENV_API_BASE,
            ),
            refresh_supported=True,
            scopes=("user-read-recently-played", "user-library-read", "user-read-private"),
        ),
        streams=(
            StreamSpec(
                name="recently_played",
                record_type="listening_event",
                description="Recently played Spotify tracks with artist, album, duration, and context.",
            ),
            StreamSpec(
                name="saved_episodes",
                record_type="podcast_episode",
                description="Saved Spotify podcast episodes with show name, duration, and playback progress.",
            ),
        ),
        capabilities=("pull", "health_check"),
        default_schedule="every 1h",
        atma_compat=AtmaCompatSpec(
            compatible=True,
            dokim_sources=("spotify",),
            signal_types=("listening_event", "podcast_episode"),
            suggested_subtrees=(
                "mental/reading-and-research",
                "mental/mindfulness-and-focus",
            ),
        ),
    )

    def __init__(
        self,
        transport: Optional[HttpTransport] = None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._transport: HttpTransport = transport or _default_urllib_transport
        self._timeout_s = float(timeout_s)

    def manifest(self) -> PluginManifest:
        return self._MANIFEST

    def _api_base(self, config: PluginConfig, env: Mapping[str, str]) -> str:
        raw = (
            str(env.get(self.ENV_API_BASE, "")).strip()
            or str(config.options.get("api_base_url", "")).strip()
            or DEFAULT_API_BASE
        )
        return raw.rstrip("/")

    def _request_json(
        self,
        url: str,
        *,
        token: str,
        timeout: float,
    ) -> Tuple[int, Optional[Dict[str, Any]], str]:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        resp = self._transport("GET", url, headers, timeout)
        if len(resp) == 2:
            status, body = resp
        elif len(resp) == 3:
            status, _resp_headers, body = resp
        else:
            raise RuntimeError(f"transport returned invalid tuple length {len(resp)}")

        if isinstance(body, dict):
            return int(status), body, ""
        if isinstance(body, bytes):
            text = body.decode("utf-8", errors="replace")
        else:
            text = str(body)
        if not text.strip():
            return int(status), None, ""
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return int(status), parsed, text
            return int(status), None, text
        except json.JSONDecodeError:
            return int(status), None, text

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        token = str(env.get(self.ENV_ACCESS_TOKEN, "")).strip()
        if not token:
            return HealthResult(
                ok=False,
                status="auth_missing",
                latency_ms=0,
                detail=f"missing {self.ENV_ACCESS_TOKEN}",
            )

        url = f"{self._api_base(config, env)}/me"
        t0 = time.monotonic()
        try:
            status, data, _text = self._request_json(
                url,
                token=token,
                timeout=min(self._timeout_s, HEALTH_TIMEOUT_S),
            )
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            return HealthResult(
                ok=False,
                status="unreachable",
                latency_ms=latency_ms,
                detail=f"Spotify API unreachable: {type(exc).__name__}",
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = int((time.monotonic() - t0) * 1000)
            return HealthResult(
                ok=False,
                status="error",
                latency_ms=latency_ms,
                detail=f"Spotify health check error: {type(exc).__name__}",
            )

        latency_ms = int((time.monotonic() - t0) * 1000)
        if status == 200:
            if data is None:
                return HealthResult(
                    ok=False,
                    status="error",
                    latency_ms=latency_ms,
                    detail="Spotify profile response was not valid JSON",
                )
            # Only expose opaque id / product — never email or display_name.
            uid = str(data.get("id") or "").strip()
            product = str(data.get("product") or "").strip()
            hint: Optional[str] = None
            if uid and product:
                hint = f"user:{uid} ({product})"
            elif uid:
                hint = f"user:{uid}"
            elif product:
                hint = f"product:{product}"
            return HealthResult(
                ok=True,
                status="ok",
                latency_ms=latency_ms,
                detail="Spotify API reachable and token valid",
                account_hint=hint,
            )
        if status in (401, 403):
            return HealthResult(
                ok=False,
                status="auth_expired",
                latency_ms=latency_ms,
                detail=f"HTTP {status}: access token rejected or expired",
            )
        if status == 429:
            return HealthResult(
                ok=False,
                status="rate_limited",
                latency_ms=latency_ms,
                detail="HTTP 429: Spotify API rate limit exceeded",
            )
        return HealthResult(
            ok=False,
            status="error",
            latency_ms=latency_ms,
            detail=f"HTTP {status}: unexpected Spotify API response",
        )

    def _raise_for_status(self, status: int, data: Optional[Dict[str, Any]], endpoint: str) -> None:
        if status in (401, 403):
            raise PermissionError(f"Spotify HTTP {status} on {endpoint}: token rejected or expired")
        if status == 429:
            raise RuntimeError(f"Spotify HTTP 429 on {endpoint}: rate limited")
        if status != 200 or data is None:
            raise RuntimeError(f"Spotify HTTP {status} on {endpoint}")

    def _fetch_recently_played(
        self,
        *,
        api_base: str,
        token: str,
        after_ms: Optional[int],
        limit: int,
    ) -> Tuple[List[Dict[str, Any]], Optional[int]]:
        params: Dict[str, str] = {"limit": str(limit)}
        if after_ms is not None:
            params["after"] = str(after_ms)
        url: Optional[str] = f"{api_base}/me/player/recently-played?{urllib.parse.urlencode(params)}"

        collected: List[Dict[str, Any]] = []
        seen_urls: set[str] = set()
        latest_after_ms: Optional[int] = None

        for _page in range(MAX_PAGES):
            if not url or url in seen_urls:
                break
            seen_urls.add(url)
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            self._raise_for_status(status, data, "/me/player/recently-played")

            items = data.get("items") if data else None
            page_items = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
            collected.extend(page_items)

            cursors = data.get("cursors") if (data and isinstance(data.get("cursors"), Mapping)) else {}
            cursor_after = _int_or_none(cursors.get("after"))
            if page_items and cursor_after is not None:
                if latest_after_ms is None or cursor_after > latest_after_ms:
                    latest_after_ms = cursor_after

            raw_next = str(data.get("next") or "").strip() if data else ""
            if raw_next:
                url = _validate_same_origin_next_url(
                    raw_next,
                    api_base=api_base,
                    endpoint="/me/player/recently-played",
                )
            else:
                url = None

        return collected, latest_after_ms

    def _fetch_saved_episodes(
        self,
        *,
        api_base: str,
        token: str,
        limit: int,
        market: Optional[str],
    ) -> List[Dict[str, Any]]:
        offset = 0
        params: Dict[str, str] = {"limit": str(limit), "offset": str(offset)}
        if market:
            params["market"] = market
        url: Optional[str] = f"{api_base}/me/episodes?{urllib.parse.urlencode(params)}"

        collected: List[Dict[str, Any]] = []
        seen_urls: set[str] = set()

        for _page in range(MAX_PAGES):
            if not url or url in seen_urls:
                break
            seen_urls.add(url)
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            self._raise_for_status(status, data, "/me/episodes")

            items = data.get("items") if data else None
            page_items = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
            collected.extend(page_items)

            if data is not None and "next" in data:
                raw_next = str(data.get("next") or "").strip()
                if raw_next:
                    url = _validate_same_origin_next_url(
                        raw_next,
                        api_base=api_base,
                        endpoint="/me/episodes",
                    )
                else:
                    url = None
            else:
                total = _int_or_none(data.get("total")) if data else None
                if total is not None and page_items and (offset + len(page_items)) < total:
                    offset += len(page_items)
                    next_params: Dict[str, str] = {"limit": str(limit), "offset": str(offset)}
                    if market:
                        next_params["market"] = market
                    url = f"{api_base}/me/episodes?{urllib.parse.urlencode(next_params)}"
                else:
                    url = None

        return collected

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        started_at = datetime.now(timezone.utc)
        token = str(env.get(self.ENV_ACCESS_TOKEN, "")).strip()
        if not token:
            return SyncResult(
                plugin_id="spotify",
                ok=False,
                errors=[f"missing {self.ENV_ACCESS_TOKEN}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        valid_streams = set(self._MANIFEST.stream_names())
        requested_streams = (
            tuple(config.streams) if config.streams else self._MANIFEST.default_streams()
        )
        unknown = [s for s in requested_streams if s not in valid_streams]
        if unknown:
            return SyncResult(
                plugin_id="spotify",
                ok=False,
                errors=[f"unknown Spotify stream(s): {', '.join(unknown)}"],
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        effective_cursor = dict(cursor if cursor is not None else config.cursor)
        prior_after_ms = _int_or_none(effective_cursor.get("recently_played_after_ms"))

        if since is not None:
            since_dt = ensure_utc(since)
            after_ms: Optional[int] = _dt_to_epoch_ms(since_dt)
            episodes_cutoff: Optional[datetime] = since_dt
            episodes_strict = False
        elif prior_after_ms is not None:
            after_ms = prior_after_ms
            episodes_cutoff = (
                ensure_utc(effective_cursor["last_sync_at"])
                if effective_cursor.get("last_sync_at")
                else None
            )
            episodes_strict = True
        elif effective_cursor.get("last_sync_at"):
            last_dt = ensure_utc(effective_cursor["last_sync_at"])
            after_ms = _dt_to_epoch_ms(last_dt)
            episodes_cutoff = last_dt
            episodes_strict = True
        else:
            lookback_days = int(config.options.get("lookback_days", DEFAULT_LOOKBACK_DAYS))
            after_ms = _dt_to_epoch_ms(started_at - timedelta(days=max(1, lookback_days)))
            episodes_cutoff = None
            episodes_strict = False

        raw_limit = config.options.get(
            "page_limit",
            config.options.get("limit", DEFAULT_PAGE_LIMIT),
        )
        limit = min(max(1, int(raw_limit)), MAX_PAGE_LIMIT)
        market_raw = config.options.get("market")
        market = str(market_raw).strip() if market_raw is not None and str(market_raw).strip() else None
        api_base = self._api_base(config, env)

        raw_plays: List[Dict[str, Any]] = []
        raw_episodes: List[Dict[str, Any]] = []
        fetched_after_ms: Optional[int] = None
        errors: List[str] = []

        if "recently_played" in requested_streams:
            try:
                raw_plays, fetched_after_ms = self._fetch_recently_played(
                    api_base=api_base,
                    token=token,
                    after_ms=after_ms,
                    limit=limit,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"recently_played: {exc}")

        if "saved_episodes" in requested_streams:
            try:
                raw_episodes = self._fetch_saved_episodes(
                    api_base=api_base,
                    token=token,
                    limit=limit,
                    market=market,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"saved_episodes: {exc}")

        if errors:
            return SyncResult(
                plugin_id="spotify",
                ok=False,
                errors=errors,
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
            )

        records: List[PluginRecord] = []
        counts: Dict[str, int] = {s: 0 for s in requested_streams}
        play_max_ms: Optional[int] = None

        if "recently_played" in requested_streams:
            for item in raw_plays:
                rec = self._normalize_recently_played(item)
                if rec is not None:
                    records.append(rec)
                    counts["recently_played"] += 1
                    rec_ms = _dt_to_epoch_ms(rec.observed_at)
                    if play_max_ms is None or rec_ms > play_max_ms:
                        play_max_ms = rec_ms

        if "saved_episodes" in requested_streams:
            for item in raw_episodes:
                rec = self._normalize_saved_episode(item)
                if rec is None:
                    continue
                if episodes_cutoff is not None:
                    if episodes_strict and rec.observed_at <= episodes_cutoff:
                        continue
                    if not episodes_strict and rec.observed_at < episodes_cutoff:
                        continue
                records.append(rec)
                counts["saved_episodes"] += 1

        ended_at = datetime.now(timezone.utc)
        next_cursor: Dict[str, Any] = {"streams": dict(counts)}
        if records:
            next_cursor["last_sync_at"] = format_utc(max(r.observed_at for r in records))
        elif effective_cursor.get("last_sync_at"):
            next_cursor["last_sync_at"] = format_utc(ensure_utc(effective_cursor["last_sync_at"]))

        next_after_candidates = [v for v in (fetched_after_ms, play_max_ms) if v is not None]
        if next_after_candidates:
            next_cursor["recently_played_after_ms"] = max(next_after_candidates)
        elif prior_after_ms is not None:
            next_cursor["recently_played_after_ms"] = prior_after_ms

        return SyncResult(
            plugin_id="spotify",
            ok=True,
            records=records,
            next_cursor=next_cursor,
            counts=counts,
            errors=[],
            started_at=started_at,
            ended_at=ended_at,
        )

    def _normalize_recently_played(self, item: Dict[str, Any]) -> Optional[PluginRecord]:
        track = item.get("track") if isinstance(item.get("track"), Mapping) else {}
        track_id = track.get("id")
        played_at_raw = item.get("played_at")
        if not track_id or not played_at_raw:
            return None

        played_dt = ensure_utc(played_at_raw)
        artists_raw = track.get("artists") if isinstance(track.get("artists"), list) else []
        artists = [
            str(artist["name"])
            for artist in artists_raw
            if isinstance(artist, Mapping) and artist.get("name")
        ]
        album_obj = track.get("album") if isinstance(track.get("album"), Mapping) else {}
        album_name = str(album_obj["name"]) if album_obj.get("name") is not None else None
        context_obj = item.get("context") if isinstance(item.get("context"), Mapping) else None
        context_type = (
            str(context_obj["type"])
            if (context_obj is not None and context_obj.get("type"))
            else None
        )

        normalized: Dict[str, Any] = {
            "track_id": str(track_id),
            "track_name": str(track.get("name") or ""),
            "artists": artists,
            "album": album_name,
            "duration_ms": _int_or_none(track.get("duration_ms")),
            "context_type": context_type,
            "played_at": format_utc(played_dt),
        }
        return PluginRecord(
            plugin_id="spotify",
            stream="recently_played",
            external_id=f"play:{track_id}:{format_utc(played_dt)}",
            record_type="listening_event",
            observed_at=played_dt,
            ended_at=None,
            normalized=normalized,
            raw=item,
        )

    def _normalize_saved_episode(self, item: Dict[str, Any]) -> Optional[PluginRecord]:
        episode = item.get("episode") if isinstance(item.get("episode"), Mapping) else item
        episode_id = episode.get("id")
        added_raw = item.get("added_at") or episode.get("release_date")
        if not episode_id or not added_raw:
            return None

        added_dt = ensure_utc(added_raw)
        show_obj = episode.get("show") if isinstance(episode.get("show"), Mapping) else {}
        show_name = str(show_obj["name"]) if show_obj.get("name") is not None else None
        resume_obj = (
            episode.get("resume_point")
            if isinstance(episode.get("resume_point"), Mapping)
            else {}
        )
        fully_played = bool(resume_obj.get("fully_played", False))
        resume_pos = _int_or_none(resume_obj.get("resume_position_ms"))

        normalized: Dict[str, Any] = {
            "episode_id": str(episode_id),
            "name": str(episode.get("name") or ""),
            "show_name": show_name,
            "duration_ms": _int_or_none(episode.get("duration_ms")),
            "fully_played": fully_played,
            "resume_position_ms": resume_pos if resume_pos is not None else 0,
            "added_at": format_utc(added_dt),
        }
        return PluginRecord(
            plugin_id="spotify",
            stream="saved_episodes",
            external_id=f"episode:{episode_id}",
            record_type="podcast_episode",
            observed_at=added_dt,
            ended_at=None,
            normalized=normalized,
            raw=item,
        )

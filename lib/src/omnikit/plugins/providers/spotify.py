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
import re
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


def _rate_limit_wait(exc, detail):
    """Seconds Spotify told us to wait after an HTTP 429, else None.

    The history reader flattens its errors to text, so fall back to the "retry after Ns" it prints.
    """
    from .spotify_client import SpotifyAPIError
    if isinstance(exc, SpotifyAPIError):
        return exc.retry_after if exc.status == 429 else None
    found = re.search(r"HTTP 429.*?retry after (\d+)s", detail or "")
    return int(found.group(1)) if found else None


class _SpotifyHistoryReader:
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
        self._max_pages = MAX_PAGES
        self._clock = lambda: datetime.now(timezone.utc)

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

        for _page in range(self._max_pages):
            if not url or url in seen_urls:
                break
            seen_urls.add(url)
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            self._raise_for_status(status, data, "/me/player/recently-played")

            if not data or not isinstance(data.get("items"), list):
                raise RuntimeError("Spotify feed response has invalid items")
            items = data.get("items")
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

        if url:
            raise RuntimeError("Spotify recently_played pagination did not finish; increase max_pages")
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

        for _page in range(self._max_pages):
            if not url or url in seen_urls:
                break
            seen_urls.add(url)
            status, data, _text = self._request_json(url, token=token, timeout=self._timeout_s)
            self._raise_for_status(status, data, "/me/episodes")

            if not data or not isinstance(data.get("items"), list):
                raise RuntimeError("Spotify feed response has invalid items")
            items = data.get("items")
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

        if url:
            raise RuntimeError("Spotify saved_episodes pagination did not finish; increase max_pages")
        return collected

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        started_at = ensure_utc(self._clock())
        token = str(env.get(self.ENV_ACCESS_TOKEN, "")).strip()
        if not token:
            return SyncResult(
                plugin_id="spotify",
                ok=False,
                errors=[f"missing {self.ENV_ACCESS_TOKEN}"],
                started_at=started_at,
                ended_at=ensure_utc(self._clock()),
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
                ended_at=ensure_utc(self._clock()),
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
            episodes_strict = False
        elif effective_cursor.get("last_sync_at"):
            last_dt = ensure_utc(effective_cursor["last_sync_at"])
            after_ms = _dt_to_epoch_ms(last_dt)
            episodes_cutoff = last_dt
            episodes_strict = False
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
                ended_at=ensure_utc(self._clock()),
            )

        if since is None:
            episodes_cutoff = None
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

        ended_at = ensure_utc(self._clock())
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


class SpotifyPlugin(_SpotifyHistoryReader):
    """Domain-neutral Spotify ETL with independent stream clocks and persisted OAuth."""

    def __init__(self, transport=None, *, timeout_s=DEFAULT_TIMEOUT_S, auth=None, clock=None, sleep=None):
        super().__init__(transport=transport, timeout_s=timeout_s)
        from .spotify_auth import SpotifyAuth
        self._api_transport = transport
        self._auth = auth or SpotifyAuth()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sleep = sleep or time.sleep

    def manifest(self):
        from dataclasses import replace
        from .spotify_settings import STREAMS
        from .spotify_auth import READ_SCOPES
        base = _SpotifyHistoryReader._MANIFEST
        return replace(
            base, version="2.0.0", description="Configurable Spotify OAuth and domain-neutral data feeds.",
            auth=replace(base.auth, scopes=READ_SCOPES, optional_env_vars=base.auth.optional_env_vars + (
                "OMNI_PLUGIN_SPOTIFY_CREDENTIALS_FILE", "OMNI_PLUGIN_SPOTIFY_EXPIRES_AT", "OMNI_PLUGIN_SPOTIFY_SCOPES")),
            streams=tuple(StreamSpec(name, values[1], description=values[0],
                                     default_enabled=name in ("profile", "recently_played"))
                          for name, values in STREAMS.items()),
            default_schedule="every 1m", atma_compat=AtmaCompatSpec(compatible=False),
        )

    def validate_config(self, config):
        from .spotify_settings import STREAMS, validate_options
        validate_options(config.options)
        if set(config.streams) - STREAMS.keys():
            raise ValueError("unknown Spotify stream(s)")
        if "atma" in config.consumers:
            raise ValueError("Spotify is not Atma-compatible; list a domain consumer instead (a registry "
                             "domain with `consume`)")

    def _client(self, config, env):
        from .spotify_client import SpotifyClient
        from .spotify_auth import resolve_scopes
        if config.options.get("credentials_file"):
            env = {**env, "OMNI_PLUGIN_SPOTIFY_CREDENTIALS_FILE": config.options["credentials_file"]}
        return SpotifyClient(env, api_base=self._api_base(config, env), transport=self._api_transport,
                             auth=self._auth, timeout=config.options.get("request_timeout_s", self._timeout_s),
                             sleep=self._sleep, max_retries=config.options.get("max_retries", 2),
                             max_retry_after_s=config.options.get("max_retry_after_s", 5),
                             allowed_scopes=resolve_scopes(config.options.get("scope_preset", "all"), config.options.get("scopes")))

    def api_client(self, config, env):
        """Domain adapter entry point; authorization and data extraction remain independent."""
        self.validate_config(config)
        return self._client(config, env)

    def remote(self, config, env, action, **params):
        """Foreground remote only. Disable rate-limit retries. A rejected 401 may refresh once."""
        from .spotify_remote import remote
        if not config.enabled:
            raise ValueError("Spotify connection disabled")
        client = self.api_client(config, env)
        client.max_retries = 0
        return remote(client, action, **params)

    def health_check(self, config, env):
        from .spotify_auth import SpotifyAuthError
        from .spotify_client import SpotifyAPIError
        from .spotify_settings import STREAMS
        t0 = time.monotonic()
        try:
            self.validate_config(config)
            client = self._client(config, env)
            credentials = client.credentials()
            for stream in config.streams or self.manifest().default_streams():
                client.require_scopes(STREAMS[stream][2], credentials)
            _, profile = client.request("GET", "/me")
            if not profile.get("id"):
                raise ValueError("Spotify profile response lacks an account ID")
            uid = str(profile.get("id") or "")
            product = str(profile.get("product") or "")
            hint = f"user:{uid}" if uid else None
            if product and hint:
                hint += f" ({product})"
            return HealthResult(ok=True, status="ok", latency_ms=int((time.monotonic()-t0)*1000),
                                detail="Spotify connected; enabled feed scopes checked", account_hint=hint)
        except SpotifyAuthError as exc:
            state = "auth_missing" if not env.get(self.ENV_ACCESS_TOKEN) and "missing" in str(exc) else "auth_expired"
            return HealthResult(ok=False, status=state, detail=str(exc))
        except SpotifyAPIError as exc:
            state = {401: "auth_expired", 429: "rate_limited"}.get(exc.status, "error")
            return HealthResult(ok=False, status=state, detail=str(exc))
        except (OSError, TimeoutError):
            return HealthResult(ok=False, status="unreachable", detail="Spotify API unreachable")
        except ValueError as exc:
            return HealthResult(ok=False, status="error", detail=str(exc))
        except Exception as exc:
            return HealthResult(ok=False, status="error", detail="Spotify health check: " + type(exc).__name__)

    def _snapshot(self, stream, client, config, now):
        from .spotify_settings import LIBRARY_WRAPPERS, SINGLE_OBJECT_STREAMS, STREAMS
        endpoint, record_type, scopes, _ = STREAMS[stream]
        limit = int(config.options.get("page_limit", config.options.get("limit", 50)))
        params = {"limit": limit}
        if stream.startswith("top_"):
            params["time_range"] = config.options.get("time_range", "medium_term")
        if config.options.get("market") and stream in ("saved_tracks", "saved_albums"):
            params["market"] = config.options["market"]
        url = endpoint
        if stream not in SINGLE_OBJECT_STREAMS:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        records, visited = [], set()
        max_pages = int(config.options.get("max_pages", MAX_PAGES))
        for _ in range(max_pages):
            if url in visited:
                raise RuntimeError("Spotify pagination repeated a page")
            visited.add(url)
            status, data = client.request("GET", url, required_scopes=scopes)
            if stream == "playback":
                values = {"available": False, "is_playing": None, "item": None} if status == 204 else {**data, "available": True}
                return [PluginRecord("spotify", stream, "playback:current", record_type, now,
                                     normalized=values, raw=data)]
            if stream == "queue":
                values = {"currently_playing": data.get("currently_playing"), "queue": data.get("queue") or []}
                return [PluginRecord("spotify", stream, "queue:current", record_type, now,
                                     normalized=values, raw=data)]
            if stream == "devices":
                devices = data.get("devices") if isinstance(data.get("devices"), list) else []
                return [PluginRecord("spotify", stream, "devices:current", record_type, now,
                                     normalized={"devices": devices}, raw=data)]
            if stream == "profile":
                if not data.get("id"):
                    raise RuntimeError("Spotify profile response lacks an account ID")
                return [PluginRecord("spotify", stream, "profile:" + str(data["id"]), record_type, now,
                                     normalized=data, raw=data)]
            page = data.get("artists", {}) if stream == "followed_artists" else data
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise RuntimeError("Spotify feed response has invalid items")
            for item in page["items"]:
                if not isinstance(item, dict):
                    continue
                wrapper = LIBRARY_WRAPPERS.get(stream)
                # Saved audiobooks may come unwrapped; an item without an id is skipped below.
                entity = item.get(wrapper) if wrapper and isinstance(item.get(wrapper), dict) else item
                if not isinstance(entity, dict) or not entity.get("id"):
                    continue
                values = dict(entity)
                if "added_at" in item:
                    values["added_at"] = item["added_at"]
                suffix = ""
                if stream.startswith("top_"):
                    values.update(rank=len(records) + 1, time_range=params["time_range"])
                    suffix = ":" + params["time_range"]
                records.append(PluginRecord("spotify", stream, stream + ":" + str(entity["id"]) + suffix,
                                            record_type, now, normalized=values, raw=item))
            url = page.get("next")
            if not url:
                return records
        raise RuntimeError("Spotify pagination did not finish; increase max_pages")

    def _playlist_items(self, client, config, now, prior):
        """Items of every playlist the owner can read, re-read only when a playlist's snapshot changed.

        Returns ``(records, snapshots, skipped)``: ``snapshots`` maps every current playlist id to
        the snapshot_id just read, and becomes the cursor only if the whole pull succeeds. A playlist
        the API refuses (403/404, e.g. one the owner follows but may not read) is left out of
        ``snapshots`` (or keeps its previous one) so it is retried next poll, and is listed in
        ``skipped`` instead of failing every other stream.
        """
        from .spotify_client import SpotifyAPIError
        from .spotify_settings import STREAMS
        scopes = STREAMS["playlist_items"][2]
        seen = dict(prior.get("playlist_snapshots") or {})
        limit = int(config.options.get("page_limit", config.options.get("limit", 50)))
        max_pages = int(config.options.get("max_pages", MAX_PAGES))
        records, snapshots, skipped = [], {}, {}
        for playlist in self._snapshot("playlists", client, config, now):
            pid = str(playlist.normalized.get("id") or "")
            snapshot = playlist.normalized.get("snapshot_id")
            if not pid:
                continue
            snapshots[pid] = snapshot
            if snapshot and seen.get(pid) == snapshot:
                continue
            url = (f"/playlists/{urllib.parse.quote(pid, safe='')}/items?"
                   + urllib.parse.urlencode({"limit": limit, "additional_types": "track,episode"}))
            try:
                records.extend(self._read_playlist(client, url, pid, snapshot, scopes, max_pages, now))
            except SpotifyAPIError as exc:
                if exc.status not in (403, 404):
                    raise
                skipped[pid] = exc.status
                if pid in seen:
                    snapshots[pid] = seen[pid]
                else:
                    snapshots.pop(pid, None)
        return records, snapshots, skipped

    def _read_playlist(self, client, url, pid, snapshot, scopes, max_pages, now):
        records, position, visited = [], 0, set()
        for _ in range(max_pages):
            if url in visited:
                raise RuntimeError("Spotify pagination repeated a page")
            visited.add(url)
            _, data = client.request("GET", url, required_scopes=scopes)
            if not isinstance(data.get("items"), list):
                raise RuntimeError("Spotify playlist items response has invalid items")
            for entry in data["items"]:
                if not isinstance(entry, dict):
                    position += 1
                    continue
                # The Feb 2026 /items endpoint names the entity `item`; older payloads use `track`.
                obj = entry.get("item") if isinstance(entry.get("item"), dict) else entry.get("track")
                obj = obj if isinstance(obj, dict) else {}
                added_by = entry.get("added_by") if isinstance(entry.get("added_by"), dict) else {}
                values = {"playlist_id": pid, "playlist_snapshot_id": snapshot, "position": position,
                          "added_at": entry.get("added_at"), "added_by": added_by.get("id"),
                          "is_local": bool(entry.get("is_local") or obj.get("is_local")),
                          "item_type": obj.get("type"), "item_id": obj.get("id"), "item": obj}
                records.append(PluginRecord("spotify", "playlist_items",
                                            f"playlist_items:{pid}:{position}", "spotify_playlist_item",
                                            now, normalized=values, raw=entry))
                position += 1
            url = data.get("next")
            if not url:
                return records
        raise RuntimeError("Spotify pagination did not finish; increase max_pages")

    def pull(self, config, env, *, since=None, cursor=None):
        from dataclasses import replace
        from .spotify_auth import PREFIX
        from .spotify_settings import STREAMS, FIELDS
        now = ensure_utc(self._clock())
        prior = dict(config.cursor if cursor is None else cursor)
        try:
            self.validate_config(config)
            client = self._client(config, env)
            credentials = client.credentials()
            requested = tuple(config.streams) or self.manifest().default_streams()
            polled = dict(prior.get("polled_at") or {})
            intervals = config.options.get("stream_intervals", {})
            due = [s for s in requested if since is not None or not polled.get(s) or
                   (now - ensure_utc(polled[s])).total_seconds() >= intervals.get(s, STREAMS[s][3])]
            records, counts = [], {s: 0 for s in requested}
            next_cursor = dict(prior)
            for stream in due:
                client.require_scopes(STREAMS[stream][2], credentials)
                if stream in ("recently_played", "saved_episodes"):
                    reader = _SpotifyHistoryReader(transport=client.legacy_transport, timeout_s=self._timeout_s)
                    reader._max_pages = int(config.options.get("max_pages", MAX_PAGES))
                    reader._clock = self._clock
                    # Independent stream cursors avoid library timestamps skipping listening events.
                    stream_cursor = prior.get("stream_cursors", {}).get(stream)
                    if stream_cursor is None:
                        legacy = "stream_cursors" not in prior and "polled_at" not in prior
                        stream_cursor = prior if stream == "recently_played" and legacy else {}
                    legacy_config = replace(config, streams=(stream,), cursor=dict(stream_cursor))
                    result = reader.pull(legacy_config, {**env, PREFIX+"ACCESS_TOKEN": credentials[PREFIX+"ACCESS_TOKEN"]},
                                         since=since, cursor=stream_cursor)
                    if not result.ok:
                        raise RuntimeError("; ".join(result.errors))
                    batch = result.records
                    next_cursor.setdefault("stream_cursors", {})
                    next_cursor["stream_cursors"] = {**next_cursor["stream_cursors"], stream: result.next_cursor}
                    # Preserve the legacy history cursor for existing installations.
                    if stream == "recently_played":
                        next_cursor.update({k: v for k, v in result.next_cursor.items() if k != "streams"})
                    if stream == "saved_episodes" and result.next_cursor.get("last_sync_at"):
                        old = next_cursor.get("last_sync_at")
                        new = result.next_cursor["last_sync_at"]
                        next_cursor["last_sync_at"] = max(old, new) if old else new
                elif stream == "playlist_items":
                    batch, snapshots, skipped = self._playlist_items(client, config, now, prior)
                    next_cursor["playlist_snapshots"] = snapshots
                    next_cursor["playlist_skipped"] = skipped
                else:
                    batch = self._snapshot(stream, client, config, now)
                for record in batch:
                    names = config.options.get("fields", {}).get(stream, FIELDS[stream])
                    if stream == "profile" and stream not in config.options.get("fields", {}):
                        names = [n for n in names if n != "email"]
                    normalized = {k: v for k, v in record.normalized.items() if k in names}
                    external_id = record.external_id
                    if stream != "recently_played" and config.options.get("snapshot_mode") == "history":
                        external_id += ":" + format_utc(now)
                    records.append(replace(record, normalized=normalized, external_id=external_id,
                                           raw=record.raw if config.options.get("store_raw", False) else {},
                                           observed_at=record.observed_at if stream == "recently_played" else now,
                                           content_hash=""))
                counts[stream] = len(batch)
                polled[stream] = format_utc(now)
            next_cursor["polled_at"] = polled
            next_cursor["streams"] = counts
            return SyncResult("spotify", True, records=records, counts=counts,
                              next_cursor=next_cursor, started_at=now, ended_at=ensure_utc(self._clock()))
        except Exception as exc:
            # Only local validation and typed API/auth errors are allowed into sync history.
            from .spotify_auth import SpotifyAuthError
            from .spotify_client import SpotifyAPIError
            detail = str(exc) if isinstance(exc, (SpotifyAuthError, SpotifyAPIError, ValueError, RuntimeError)) else type(exc).__name__
            return SyncResult("spotify", False, errors=[detail], next_cursor=prior,
                              started_at=now, ended_at=ensure_utc(self._clock()),
                              retry_after_s=_rate_limit_wait(exc, detail))

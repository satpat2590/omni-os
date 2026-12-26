"""Explicit Data Contract and extension-hook layer for Omni OS & Atma plugins (OMNI-146).

Separates data models, default pull configurations, and safe custom pull/transform
extension hooks from connection/auth management (``AuthSpec``, OAuth token stores,
and ``~/.config/omni/*.env``). Zero third-party dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .contract import PluginConfig, PluginRecord, validate_non_secret_options

FIELD_TYPES: Tuple[str, ...] = (
    "string",
    "integer",
    "number",
    "boolean",
    "datetime",
    "object",
    "array",
    "any",
)

PullHook = Callable[
    [PluginConfig, Mapping[str, str], Optional[datetime], Mapping[str, Any]],
    Sequence[PluginRecord],
]
TransformHook = Callable[[PluginRecord, PluginConfig], Optional[PluginRecord]]


def _check_field_type(name: str, value: Any, expected: str) -> None:
    if value is None or expected == "any":
        return
    checks: Dict[str, Callable[[Any], bool]] = {
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "datetime": lambda v: isinstance(v, (str, datetime)),
        "object": lambda v: isinstance(v, Mapping),
        "array": lambda v: isinstance(v, (list, tuple)),
    }
    checker = checks.get(expected)
    if checker is not None and not checker(value):
        raise ValueError(
            f"field {name!r} expected type {expected!r}, got {type(value).__name__}"
        )


@dataclass(frozen=True)
class FieldSpec:
    """Schema specification for one field in a stream's ``normalized`` payload."""

    name: str
    field_type: str = "any"
    required: bool = False
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("FieldSpec.name must be a non-empty string")
        if self.field_type not in FIELD_TYPES:
            raise ValueError(
                f"FieldSpec.field_type must be one of {FIELD_TYPES}, got {self.field_type!r}"
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "field_type": self.field_type,
            "required": self.required,
            "description": self.description,
        }


@dataclass(frozen=True)
class StreamContract:
    """Default data schema and pull defaults for one plugin stream."""

    stream: str
    record_type: str
    description: str = ""
    fields: Tuple[FieldSpec, ...] = ()
    allow_extra_fields: bool = True
    default_lookback_days: int = 7
    default_page_limit: int = 25
    retention_days: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.stream.strip():
            raise ValueError("StreamContract.stream must be non-empty")
        if not self.record_type.strip():
            raise ValueError("StreamContract.record_type must be non-empty")
        if self.default_lookback_days < 1:
            raise ValueError("StreamContract.default_lookback_days must be >= 1")
        if self.default_page_limit < 1:
            raise ValueError("StreamContract.default_page_limit must be >= 1")
        if self.retention_days is not None and self.retention_days < 1:
            raise ValueError("StreamContract.retention_days must be >= 1 or None")
        object.__setattr__(self, "fields", tuple(self.fields))

    def field_names(self) -> Tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    def validate_record(self, record: PluginRecord) -> None:
        """Validate ``record`` against this stream's default schema without mutating it."""
        if record.stream != self.stream:
            raise ValueError(
                f"record stream {record.stream!r} does not match contract stream {self.stream!r}"
            )
        if record.record_type != self.record_type:
            raise ValueError(
                f"stream {self.stream!r}: expected record_type {self.record_type!r}, "
                f"got {record.record_type!r}"
            )
        norm = record.normalized
        if not isinstance(norm, Mapping):
            raise ValueError(f"stream {self.stream!r}: normalized payload must be a mapping")
        known = set()
        for spec in self.fields:
            known.add(spec.name)
            if spec.required and (spec.name not in norm or norm[spec.name] is None):
                raise ValueError(
                    f"stream {self.stream!r}: missing required field {spec.name!r}"
                )
            if spec.name in norm:
                _check_field_type(spec.name, norm[spec.name], spec.field_type)
        if not self.allow_extra_fields:
            extra = set(norm.keys()) - known - {"extensions"}
            if extra:
                raise ValueError(
                    f"stream {self.stream!r}: unexpected field(s) {sorted(extra)}"
                )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stream": self.stream,
            "record_type": self.record_type,
            "description": self.description,
            "fields": [f.to_dict() for f in self.fields],
            "allow_extra_fields": self.allow_extra_fields,
            "default_lookback_days": self.default_lookback_days,
            "default_page_limit": self.default_page_limit,
            "retention_days": self.retention_days,
        }


@dataclass(frozen=True)
class PullConfig:
    """Non-secret default pull configuration separated from auth/credentials."""

    streams: Tuple[str, ...]
    poll_schedule: str = "every 15m"
    lookback_days: int = 7
    page_limit: int = 25
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        streams = tuple(str(s).strip() for s in self.streams if str(s).strip())
        if not streams:
            raise ValueError("PullConfig.streams must contain at least one stream")
        if self.lookback_days < 1:
            raise ValueError("PullConfig.lookback_days must be >= 1")
        if self.page_limit < 1:
            raise ValueError("PullConfig.page_limit must be >= 1")
        opts = dict(self.options or {})
        validate_non_secret_options(opts, where="PullConfig.options")
        object.__setattr__(self, "streams", streams)
        object.__setattr__(self, "options", opts)

    def merge_options(self, overrides: Optional[Mapping[str, Any]]) -> "PullConfig":
        """Return a new ``PullConfig`` with validated non-secret option overrides."""
        if not overrides:
            return self
        validate_non_secret_options(overrides, where="PullConfig.overrides")
        merged = {**self.options, **dict(overrides)}
        return PullConfig(
            streams=self.streams,
            poll_schedule=self.poll_schedule,
            lookback_days=self.lookback_days,
            page_limit=self.page_limit,
            options=merged,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "streams": list(self.streams),
            "poll_schedule": self.poll_schedule,
            "lookback_days": self.lookback_days,
            "page_limit": self.page_limit,
            "options": dict(self.options),
        }


@dataclass(frozen=True)
class DataContract:
    """Declarative data contract for a plugin, independent of auth/connection state."""

    plugin_id: str
    version: str
    streams: Tuple[StreamContract, ...]
    default_pull: PullConfig
    description: str = ""

    def __post_init__(self) -> None:
        if not self.plugin_id.strip():
            raise ValueError("DataContract.plugin_id must be non-empty")
        streams = tuple(self.streams)
        if not streams:
            raise ValueError("DataContract.streams must be non-empty")
        names = {s.stream for s in streams}
        unknown_defaults = set(self.default_pull.streams) - names
        if unknown_defaults:
            raise ValueError(
                f"DataContract({self.plugin_id}): default_pull references unknown streams {sorted(unknown_defaults)}"
            )
        object.__setattr__(self, "streams", streams)

    def stream_names(self) -> Tuple[str, ...]:
        return tuple(s.stream for s in self.streams)

    def get_stream(self, stream: str) -> Optional[StreamContract]:
        for s in self.streams:
            if s.stream == stream:
                return s
        return None

    def validate_record(self, record: PluginRecord) -> None:
        """Validate ``record`` against the matching stream schema if defined."""
        if record.plugin_id != self.plugin_id:
            raise ValueError(
                f"record plugin_id {record.plugin_id!r} does not match contract {self.plugin_id!r}"
            )
        spec = self.get_stream(record.stream)
        if spec is not None:
            spec.validate_record(record)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "version": self.version,
            "description": self.description,
            "streams": [s.to_dict() for s in self.streams],
            "default_pull": self.default_pull.to_dict(),
        }


def _fields(names: Sequence[str], *, required: Sequence[str] = ()) -> Tuple[FieldSpec, ...]:
    req = set(required)
    return tuple(FieldSpec(name=n, required=(n in req)) for n in names)


WHOOP_DATA_CONTRACT = DataContract(
    plugin_id="whoop",
    version="2.0.0",
    description="Default WHOOP v2 canonical telemetry schemas and pull config.",
    streams=(
        StreamContract(
            stream="workouts",
            record_type="workout",
            description="WHOOP v2 workout sessions with strain, HR zones, and energy.",
            fields=(
                FieldSpec("sport", "string", required=True),
                FieldSpec("duration_min", "number"),
                FieldSpec("strain", "number"),
                FieldSpec("sport_id", "integer"),
                FieldSpec("avg_hr_bpm", "number"),
                FieldSpec("max_hr_bpm", "number"),
                FieldSpec("kilojoules", "number"),
                FieldSpec("zone_duration_ms", "object"),
                FieldSpec("elevated_minutes", "number"),
            ),
            default_lookback_days=7,
            default_page_limit=25,
        ),
        StreamContract(
            stream="cycles",
            record_type="daily_hr",
            description="WHOOP v2 physiological cycles with resting/avg/max HR and strain.",
            fields=(
                FieldSpec("cycle_id", "integer", required=True),
                FieldSpec("avg_hr_bpm", "number"),
                FieldSpec("max_hr_bpm", "number"),
                FieldSpec("resting_hr_bpm", "number"),
                FieldSpec("hr_delta_bpm", "number"),
                FieldSpec("strain", "number"),
                FieldSpec("kilojoules", "number"),
                FieldSpec("elevated_minutes", "number"),
            ),
            default_lookback_days=7,
            default_page_limit=25,
        ),
        StreamContract(
            stream="recovery",
            record_type="recovery",
            description="WHOOP v2 recovery scores, HRV, resting HR, and SpO2.",
            fields=(
                FieldSpec("cycle_id", "integer", required=True),
                FieldSpec("recovery_score", "number"),
                FieldSpec("resting_hr_bpm", "number"),
                FieldSpec("hrv_rmssd_milli", "number"),
                FieldSpec("spo2_percentage", "number"),
            ),
            default_lookback_days=7,
            default_page_limit=25,
        ),
        StreamContract(
            stream="sleep",
            record_type="sleep",
            description=(
                "WHOOP v2 sleep sessions with duration, performance, efficiency, "
                "stage minutes, and respiratory rate."
            ),
            fields=(
                FieldSpec("cycle_id", "integer"),
                FieldSpec("nap", "boolean"),
                FieldSpec("duration_min", "number"),
                FieldSpec("asleep_min", "number"),
                FieldSpec("in_bed_min", "number"),
                FieldSpec("awake_min", "number"),
                FieldSpec("light_sleep_min", "number"),
                FieldSpec("slow_wave_sleep_min", "number"),
                FieldSpec("rem_sleep_min", "number"),
                FieldSpec("sleep_cycle_count", "integer"),
                FieldSpec("disturbance_count", "integer"),
                FieldSpec("respiratory_rate", "number"),
                FieldSpec("sleep_performance_pct", "number"),
                FieldSpec("sleep_efficiency_pct", "number"),
                FieldSpec("sleep_consistency_pct", "number"),
            ),
            default_lookback_days=7,
            default_page_limit=25,
        ),
    ),
    default_pull=PullConfig(
        streams=("workouts", "cycles", "recovery", "sleep"),
        poll_schedule="every 15m",
        lookback_days=7,
        page_limit=25,
    ),
)

_SPOTIFY_COMMON = ("id", "name", "uri", "external_urls", "artists", "album", "type", "duration_ms")

SPOTIFY_DATA_CONTRACT = DataContract(
    plugin_id="spotify",
    version="2.0.0",
    description="Default Spotify Web API v1 data schemas and non-secret pull config.",
    streams=(
        StreamContract(
            stream="recently_played",
            record_type="listening_event",
            description="Recently played Spotify tracks with artist, album, duration, and context.",
            fields=(
                FieldSpec("track_id", "string", required=True),
                FieldSpec("track_name", "string", required=True),
                FieldSpec("artists", "array"),
                FieldSpec("album", "string"),
                FieldSpec("duration_ms", "integer"),
                FieldSpec("context_type", "string"),
                FieldSpec("played_at", "datetime", required=True),
            ),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="saved_episodes",
            record_type="podcast_episode",
            description="Saved Spotify podcast episodes with show name, duration, and progress.",
            fields=(
                FieldSpec("episode_id", "string", required=True),
                FieldSpec("name", "string", required=True),
                FieldSpec("show_name", "string"),
                FieldSpec("duration_ms", "integer"),
                FieldSpec("fully_played", "boolean"),
                FieldSpec("resume_position_ms", "integer"),
                FieldSpec("added_at", "datetime", required=True),
            ),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="profile",
            record_type="spotify_profile",
            description="Authenticated Spotify user profile snapshot.",
            fields=_fields(("id", "display_name", "uri", "external_urls", "country", "product", "email"), required=("id",)),
            default_lookback_days=1,
            default_page_limit=1,
        ),
        StreamContract(
            stream="saved_tracks",
            record_type="spotify_saved_track",
            description="User's saved library tracks.",
            fields=_fields(_SPOTIFY_COMMON + ("added_at",)),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="saved_albums",
            record_type="spotify_saved_album",
            description="User's saved library albums.",
            fields=_fields(_SPOTIFY_COMMON + ("added_at",)),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="playlists",
            record_type="spotify_playlist",
            description="User's playlists.",
            fields=_fields(("id", "name", "uri", "external_urls", "description", "public", "collaborative", "snapshot_id", "owner", "items", "tracks")),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="followed_artists",
            record_type="spotify_followed_artist",
            description="Artists followed by the user.",
            fields=_fields(_SPOTIFY_COMMON + ("genres",)),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="top_tracks",
            record_type="spotify_top_track",
            description="User's top tracks.",
            fields=_fields(_SPOTIFY_COMMON + ("rank", "time_range")),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="top_artists",
            record_type="spotify_top_artist",
            description="User's top artists.",
            fields=_fields(_SPOTIFY_COMMON + ("genres", "rank", "time_range")),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="playback",
            record_type="spotify_playback",
            description="Current Spotify playback state.",
            fields=_fields(("available", "is_playing", "progress_ms", "currently_playing_type", "item", "context", "device", "repeat_state", "shuffle_state")),
            default_lookback_days=1,
            default_page_limit=1,
        ),
        StreamContract(
            stream="saved_shows",
            record_type="spotify_saved_show",
            description="Podcast shows saved in the user's library.",
            fields=_fields(("id", "name", "uri", "external_urls", "type", "publisher", "description", "languages",
                            "media_type", "total_episodes", "explicit", "added_at")),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="saved_audiobooks",
            record_type="spotify_saved_audiobook",
            description="Audiobooks saved in the user's library.",
            fields=_fields(("id", "name", "uri", "external_urls", "type", "authors", "narrators", "publisher",
                            "description", "languages", "total_chapters", "edition", "explicit", "added_at")),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="playlist_items",
            record_type="spotify_playlist_item",
            description="Tracks and episodes in each playlist, keyed by playlist and position.",
            fields=(
                FieldSpec("playlist_id", "string", required=True),
                FieldSpec("playlist_snapshot_id", "string"),
                FieldSpec("position", "integer", required=True),
                FieldSpec("added_at", "datetime"),
                FieldSpec("added_by", "string"),
                FieldSpec("is_local", "boolean"),
                FieldSpec("item_type", "string"),
                FieldSpec("item_id", "string"),
                FieldSpec("item", "object"),
            ),
            default_lookback_days=7,
            default_page_limit=50,
        ),
        StreamContract(
            stream="queue",
            record_type="spotify_queue",
            description="The currently playing item and the user's upcoming queue.",
            fields=_fields(("currently_playing", "queue")),
            default_lookback_days=1,
            default_page_limit=1,
        ),
        StreamContract(
            stream="devices",
            record_type="spotify_devices",
            description="The user's available Spotify Connect devices.",
            fields=_fields(("devices",)),
            default_lookback_days=1,
            default_page_limit=1,
        ),
    ),
    default_pull=PullConfig(
        streams=("profile", "recently_played"),
        poll_schedule="every 1m",
        lookback_days=7,
        page_limit=50,
        options={"scope_preset": "all"},
    ),
)

_CONTRACTS: Dict[str, DataContract] = {}
_DEFAULT_CONTRACTS_LOADED: bool = False


def _ensure_default_contracts() -> None:
    global _DEFAULT_CONTRACTS_LOADED
    if _DEFAULT_CONTRACTS_LOADED:
        return
    _DEFAULT_CONTRACTS_LOADED = True
    for contract in (WHOOP_DATA_CONTRACT, SPOTIFY_DATA_CONTRACT):
        _CONTRACTS.setdefault(contract.plugin_id, contract)


def register_data_contract(contract: DataContract, *, replace: bool = False) -> DataContract:
    """Register a ``DataContract`` for a plugin ID."""
    if not isinstance(contract, DataContract):
        raise TypeError("contract must be a DataContract instance")
    _ensure_default_contracts()
    if contract.plugin_id in _CONTRACTS and not replace:
        raise ValueError(
            f"data contract for {contract.plugin_id!r} already registered (pass replace=True to override)"
        )
    _CONTRACTS[contract.plugin_id] = contract
    return contract


def get_data_contract(plugin_id: str) -> DataContract:
    """Return the registered ``DataContract`` for ``plugin_id`` or raise ``KeyError``."""
    _ensure_default_contracts()
    if plugin_id not in _CONTRACTS:
        known = ", ".join(sorted(_CONTRACTS)) or "(none)"
        raise KeyError(f"no data contract registered for {plugin_id!r}; known: {known}")
    return _CONTRACTS[plugin_id]


def list_data_contracts() -> List[DataContract]:
    """Return all registered data contracts sorted by ``plugin_id``."""
    _ensure_default_contracts()
    return [_CONTRACTS[pid] for pid in sorted(_CONTRACTS)]


class HookRegistry:
    """Safe registry for custom pull and transform extension hooks.

    Hooks extend records without mutating default ``DataContract`` schemas.
    """

    def __init__(self) -> None:
        self._pull_hooks: Dict[str, Dict[str, PullHook]] = {}
        self._transform_hooks: Dict[str, Dict[str, TransformHook]] = {}

    def register_pull_hook(
        self,
        plugin_id: str,
        name: str,
        fn: PullHook,
        *,
        replace: bool = False,
    ) -> None:
        pid = plugin_id.strip()
        hname = name.strip()
        if not pid or not hname:
            raise ValueError("plugin_id and hook name must be non-empty")
        if not callable(fn):
            raise TypeError("pull hook must be callable")
        bucket = self._pull_hooks.setdefault(pid, {})
        if hname in bucket and not replace:
            raise ValueError(f"pull hook {hname!r} already registered for {pid!r}")
        bucket[hname] = fn

    def register_transform_hook(
        self,
        plugin_id: str,
        name: str,
        fn: TransformHook,
        *,
        replace: bool = False,
    ) -> None:
        pid = plugin_id.strip()
        hname = name.strip()
        if not pid or not hname:
            raise ValueError("plugin_id and hook name must be non-empty")
        if not callable(fn):
            raise TypeError("transform hook must be callable")
        bucket = self._transform_hooks.setdefault(pid, {})
        if hname in bucket and not replace:
            raise ValueError(f"transform hook {hname!r} already registered for {pid!r}")
        bucket[hname] = fn

    def unregister_hook(self, plugin_id: str, name: str) -> bool:
        removed = False
        if plugin_id in self._pull_hooks and name in self._pull_hooks[plugin_id]:
            del self._pull_hooks[plugin_id][name]
            removed = True
        if plugin_id in self._transform_hooks and name in self._transform_hooks[plugin_id]:
            del self._transform_hooks[plugin_id][name]
            removed = True
        return removed

    def clear(self, plugin_id: Optional[str] = None) -> None:
        if plugin_id is None:
            self._pull_hooks.clear()
            self._transform_hooks.clear()
        else:
            self._pull_hooks.pop(plugin_id, None)
            self._transform_hooks.pop(plugin_id, None)

    def list_hooks(self, plugin_id: Optional[str] = None) -> Dict[str, Dict[str, List[str]]]:
        pids = [plugin_id] if plugin_id else sorted(set(self._pull_hooks) | set(self._transform_hooks))
        return {
            pid: {
                "pull": list(self._pull_hooks.get(pid, {}).keys()),
                "transform": list(self._transform_hooks.get(pid, {}).keys()),
            }
            for pid in pids
        }

    def apply(
        self,
        plugin_id: str,
        records: Sequence[PluginRecord],
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
        contract: Optional[DataContract] = None,
    ) -> List[PluginRecord]:
        """Run pull hooks (additive) then transform hooks, validating against ``contract``."""
        out: List[PluginRecord] = list(records)
        for hook_name, pull_fn in self._pull_hooks.get(plugin_id, {}).items():
            extra = pull_fn(config, env, since, cursor or {})
            for rec in extra:
                if not isinstance(rec, PluginRecord):
                    raise TypeError(
                        f"pull hook {hook_name!r} for {plugin_id!r} must yield PluginRecord instances"
                    )
                if rec.plugin_id != plugin_id:
                    raise ValueError(
                        f"pull hook {hook_name!r} emitted record for wrong plugin_id {rec.plugin_id!r}"
                    )
                out.append(rec)

        transforms = list(self._transform_hooks.get(plugin_id, {}).items())
        if transforms:
            transformed: List[PluginRecord] = []
            for rec in out:
                cur: Optional[PluginRecord] = rec
                for hook_name, xform_fn in transforms:
                    if cur is None:
                        break
                    cur = xform_fn(cur, config)
                    if cur is not None:
                        if not isinstance(cur, PluginRecord):
                            raise TypeError(
                                f"transform hook {hook_name!r} must return PluginRecord or None"
                            )
                        if cur.plugin_id != plugin_id:
                            raise ValueError(
                                f"transform hook {hook_name!r} altered plugin_id to {cur.plugin_id!r}"
                            )
                if cur is not None:
                    transformed.append(cur)
            out = transformed

        eff_contract = contract
        if eff_contract is None:
            _ensure_default_contracts()
            eff_contract = _CONTRACTS.get(plugin_id)
        if eff_contract is not None:
            for rec in out:
                eff_contract.validate_record(rec)
        return out


_DEFAULT_HOOK_REGISTRY = HookRegistry()


def default_hook_registry() -> HookRegistry:
    return _DEFAULT_HOOK_REGISTRY


def register_pull_hook(
    plugin_id: str,
    name: str,
    fn: PullHook,
    *,
    replace: bool = False,
) -> None:
    _DEFAULT_HOOK_REGISTRY.register_pull_hook(plugin_id, name, fn, replace=replace)


def register_transform_hook(
    plugin_id: str,
    name: str,
    fn: TransformHook,
    *,
    replace: bool = False,
) -> None:
    _DEFAULT_HOOK_REGISTRY.register_transform_hook(plugin_id, name, fn, replace=replace)


def unregister_hook(plugin_id: str, name: str) -> bool:
    return _DEFAULT_HOOK_REGISTRY.unregister_hook(plugin_id, name)


def list_hooks(plugin_id: Optional[str] = None) -> Dict[str, Dict[str, List[str]]]:
    return _DEFAULT_HOOK_REGISTRY.list_hooks(plugin_id)


def apply_hooks(
    plugin_id: str,
    records: Sequence[PluginRecord],
    config: PluginConfig,
    env: Mapping[str, str],
    *,
    since: Optional[datetime] = None,
    cursor: Optional[Mapping[str, Any]] = None,
    contract: Optional[DataContract] = None,
) -> List[PluginRecord]:
    return _DEFAULT_HOOK_REGISTRY.apply(
        plugin_id,
        records,
        config,
        env,
        since=since,
        cursor=cursor,
        contract=contract,
    )

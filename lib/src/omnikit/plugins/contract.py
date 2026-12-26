"""Shared plugin contract for Omni OS and standalone Atma.

Defines immutable manifests, configuration, health-check results, canonical UTC
telemetry records, JSONL serialization helpers, and the ``Plugin`` protocol.
Zero hard third-party dependencies.

Secrets rule: manifests declare environment variable *names* only
(``OMNI_PLUGIN_<ID>_*``), loaded at runtime via ``core/bin/omni-svc`` from
``~/.config/omni/*.env``. Secret values must never appear in manifests,
configs, options, database rows, logs, or responses.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Tuple, runtime_checkable

AUTH_KINDS: Tuple[str, ...] = ("oauth2", "api_key", "local_export", "none")
HEALTH_STATUSES: Tuple[str, ...] = (
    "ok",
    "auth_missing",
    "auth_expired",
    "rate_limited",
    "unreachable",
    "error",
)
# ``auth_missing`` means the plugin was never connected. Sync skips it instead of
# recording a failure. ``auth_expired`` stays a failure: credentials were present
# and the provider rejected them.
UNCONFIGURED_HEALTH_STATUSES = frozenset({"auth_missing"})
NOT_CONFIGURED_STATUS = "not_configured"
NOT_CONFIGURED_REASON = "not configured"
PLUGIN_SYNC_LOGGER = "omni.plugin_sync"
CANONICAL_RECORD_TYPES: Tuple[str, ...] = ("workout", "daily_hr", "recovery", "sleep")

_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_FORBIDDEN_OPTION_EXACT = frozenset({
    "access_token",
    "refresh_token",
    "client_secret",
    "api_key",
    "secret",
    "password",
    "passwd",
    "token",
    "private_key",
    "authorization",
    "auth_header",
})
_FORBIDDEN_OPTION_SUFFIXES = (
    "_token",
    "_secret",
    "_password",
    "_passwd",
    "_api_key",
    "_private_key",
)


def validate_non_secret_options(options: Mapping[str, Any], *, where: str = "options") -> None:
    """Reject option keys that appear to hold raw secrets rather than config or env var names."""
    if not isinstance(options, Mapping):
        raise ValueError(f"{where} must be a mapping")
    for raw_key, value in options.items():
        if not isinstance(raw_key, str) or not raw_key:
            raise ValueError(f"{where}: option keys must be non-empty strings")
        key = raw_key.strip().lower()
        # Naming an env var (e.g. token_env) is allowed; storing a secret value is forbidden.
        if not key.endswith("_env"):
            if key in _FORBIDDEN_OPTION_EXACT or key.endswith(_FORBIDDEN_OPTION_SUFFIXES):
                raise ValueError(
                    f"{where}.{raw_key}: secrets must not be stored in plugin options; "
                    "pass credentials via OMNI_PLUGIN_<ID>_* environment variables (omni-svc)"
                )
        if isinstance(value, Mapping):
            validate_non_secret_options(value, where=f"{where}.{raw_key}")


def ensure_utc(value: Any) -> datetime:
    """Parse a ``datetime`` or ISO-8601 string into a timezone-aware UTC ``datetime``."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("timestamp string must not be empty")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"invalid ISO-8601 timestamp: {value!r}") from exc
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    raise TypeError(f"expected datetime or ISO-8601 str, got {type(value).__name__}")


def format_utc(value: datetime) -> str:
    """Format a datetime as canonical ISO-8601 UTC ending in ``Z``."""
    dt = ensure_utc(value)
    return dt.isoformat().replace("+00:00", "Z")


def is_unconfigured_health(status: Optional[str]) -> bool:
    """True when health means no credentials / not connected, so sync should skip."""
    return (status or "").strip() in UNCONFIGURED_HEALTH_STATUSES


class _CurrentStdoutHandler(logging.Handler):
    """Write the unconfigured-skip line to whatever ``sys.stdout`` is right now.

    A scheduled sync captures stdout. Binding the handler to the stdout object
    from the first call would miss later redirects (tests) and would keep
    logging at the wrong stream after a CLI re-exec in the same process.
    """

    omni_unconfigured_skip = True

    def emit(self, record: logging.LogRecord) -> None:
        try:
            sys.stdout.write(self.format(record) + "\n")
            sys.stdout.flush()
        except Exception:
            self.handleError(record)


def log_unconfigured_skip(plugin_id: str) -> None:
    """Info line for a plugin that sync skipped because it is not connected.

    Callers emit this only when the plugin was not already ``not_configured``,
    so a scheduled tick does not repeat it.
    """
    logging.getLogger(PLUGIN_SYNC_LOGGER).info("%-16s skipped: not configured", plugin_id)


def enable_unconfigured_skip_logging() -> None:
    """Send the unconfigured-skip info line to the current stdout."""
    log = logging.getLogger(PLUGIN_SYNC_LOGGER)
    log.setLevel(logging.INFO)
    if any(getattr(handler, "omni_unconfigured_skip", False) for handler in log.handlers):
        return
    handler = _CurrentStdoutHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)


def compute_content_hash(
    *,
    plugin_id: str,
    stream: str,
    external_id: str,
    record_type: str,
    observed_at: datetime,
    ended_at: Optional[datetime],
    normalized: Mapping[str, Any],
) -> str:
    """Compute a deterministic ``sha256:<hex>`` digest for a canonical plugin record."""
    payload = {
        "plugin_id": plugin_id,
        "stream": stream,
        "external_id": external_id,
        "record_type": record_type,
        "observed_at": format_utc(observed_at),
        "ended_at": format_utc(ended_at) if ended_at is not None else None,
        "normalized": normalized,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class AuthSpec:
    """Declares how a plugin authenticates, naming env vars only (never values)."""

    kind: str
    env_vars: Tuple[str, ...] = ()
    optional_env_vars: Tuple[str, ...] = ()
    refresh_supported: bool = False
    scopes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in AUTH_KINDS:
            raise ValueError(f"auth.kind must be one of {AUTH_KINDS}, got {self.kind!r}")
        env_vars = tuple(self.env_vars)
        optional_env_vars = tuple(self.optional_env_vars)
        scopes = tuple(self.scopes)
        for name in env_vars + optional_env_vars:
            if not isinstance(name, str) or not _ENV_VAR_RE.match(name):
                raise ValueError(f"invalid env var name {name!r}; must match {_ENV_VAR_RE.pattern}")
        object.__setattr__(self, "env_vars", env_vars)
        object.__setattr__(self, "optional_env_vars", optional_env_vars)
        object.__setattr__(self, "scopes", scopes)

    def missing_env_vars(self, env: Mapping[str, str]) -> List[str]:
        """Return required env var names that are absent or blank in ``env``."""
        return [name for name in self.env_vars if not str(env.get(name, "")).strip()]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "env_vars": list(self.env_vars),
            "optional_env_vars": list(self.optional_env_vars),
            "refresh_supported": self.refresh_supported,
            "scopes": list(self.scopes),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AuthSpec":
        return cls(
            kind=str(data["kind"]),
            env_vars=tuple(data.get("env_vars") or ()),
            optional_env_vars=tuple(data.get("optional_env_vars") or ()),
            refresh_supported=bool(data.get("refresh_supported", False)),
            scopes=tuple(data.get("scopes") or ()),
        )


@dataclass(frozen=True)
class StreamSpec:
    """One named data stream exposed by a plugin."""

    name: str
    record_type: str
    description: str = ""
    default_enabled: bool = True

    def __post_init__(self) -> None:
        if not self.name or not isinstance(self.name, str):
            raise ValueError("stream name must be a non-empty string")
        if not self.record_type or not isinstance(self.record_type, str):
            raise ValueError("stream record_type must be a non-empty string")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "record_type": self.record_type,
            "description": self.description,
            "default_enabled": self.default_enabled,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StreamSpec":
        return cls(
            name=str(data["name"]),
            record_type=str(data["record_type"]),
            description=str(data.get("description") or ""),
            default_enabled=bool(data.get("default_enabled", True)),
        )


@dataclass(frozen=True)
class AtmaCompatSpec:
    """Declares whether and how a plugin's canonical records feed Atma / Dokim."""

    compatible: bool = False
    dokim_sources: Tuple[str, ...] = ()
    signal_types: Tuple[str, ...] = ()
    suggested_subtrees: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "dokim_sources", tuple(self.dokim_sources))
        object.__setattr__(self, "signal_types", tuple(self.signal_types))
        object.__setattr__(self, "suggested_subtrees", tuple(self.suggested_subtrees))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "compatible": self.compatible,
            "dokim_sources": list(self.dokim_sources),
            "signal_types": list(self.signal_types),
            "suggested_subtrees": list(self.suggested_subtrees),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AtmaCompatSpec":
        return cls(
            compatible=bool(data.get("compatible", False)),
            dokim_sources=tuple(data.get("dokim_sources") or ()),
            signal_types=tuple(data.get("signal_types") or ()),
            suggested_subtrees=tuple(data.get("suggested_subtrees") or ()),
        )


@dataclass(frozen=True)
class PluginManifest:
    """Immutable metadata describing a plugin's identity, auth, streams, and Atma compatibility."""

    id: str
    version: str
    display_name: str
    description: str
    auth: AuthSpec
    streams: Tuple[StreamSpec, ...]
    capabilities: Tuple[str, ...] = ("pull", "health_check")
    default_schedule: str = "every 1h"
    atma_compat: AtmaCompatSpec = field(default_factory=AtmaCompatSpec)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _PLUGIN_ID_RE.match(self.id):
            raise ValueError(f"invalid plugin id {self.id!r}; must match {_PLUGIN_ID_RE.pattern}")
        if not self.version or not isinstance(self.version, str):
            raise ValueError("manifest version must be a non-empty string")
        if not self.display_name or not isinstance(self.display_name, str):
            raise ValueError("manifest display_name must be a non-empty string")
        streams = tuple(self.streams)
        if not streams:
            raise ValueError("manifest must declare at least one stream")
        names = [s.name for s in streams]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate stream names in manifest {self.id!r}: {names}")
        object.__setattr__(self, "streams", streams)
        object.__setattr__(self, "capabilities", tuple(self.capabilities))

    def stream_names(self) -> Tuple[str, ...]:
        return tuple(s.name for s in self.streams)

    def default_streams(self) -> Tuple[str, ...]:
        return tuple(s.name for s in self.streams if s.default_enabled)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "display_name": self.display_name,
            "description": self.description,
            "auth": self.auth.to_dict(),
            "streams": [s.to_dict() for s in self.streams],
            "capabilities": list(self.capabilities),
            "default_schedule": self.default_schedule,
            "atma_compat": self.atma_compat.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PluginManifest":
        return cls(
            id=str(data["id"]),
            version=str(data["version"]),
            display_name=str(data["display_name"]),
            description=str(data.get("description") or ""),
            auth=AuthSpec.from_dict(data["auth"]),
            streams=tuple(StreamSpec.from_dict(s) for s in data["streams"]),
            capabilities=tuple(data.get("capabilities") or ("pull", "health_check")),
            default_schedule=str(data.get("default_schedule") or "every 1h"),
            atma_compat=AtmaCompatSpec.from_dict(data.get("atma_compat") or {}),
        )


@dataclass
class PluginConfig:
    """Non-secret runtime configuration for one plugin instance."""

    plugin_id: str
    enabled: bool = False
    streams: Tuple[str, ...] = ()
    poll_schedule: str = "every 1h"
    storage: Dict[str, Any] = field(default_factory=lambda: {"kind": "omni_db"})
    consumers: Tuple[str, ...] = ()
    options: Dict[str, Any] = field(default_factory=dict)
    cursor: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.plugin_id, str) or not _PLUGIN_ID_RE.match(self.plugin_id):
            raise ValueError(f"invalid plugin_id {self.plugin_id!r}")
        self.streams = tuple(self.streams) if not isinstance(self.streams, str) else (self.streams,)
        self.consumers = tuple(self.consumers) if not isinstance(self.consumers, str) else (self.consumers,)
        self.storage = dict(self.storage or {"kind": "omni_db"})
        self.options = dict(self.options or {})
        self.cursor = dict(self.cursor or {})
        validate_non_secret_options(self.options, where=f"plugin[{self.plugin_id}].options")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "enabled": self.enabled,
            "streams": list(self.streams),
            "poll_schedule": self.poll_schedule,
            "storage": dict(self.storage),
            "consumers": list(self.consumers),
            "options": dict(self.options),
            "cursor": dict(self.cursor),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PluginConfig":
        return cls(
            plugin_id=str(data["plugin_id"]),
            enabled=bool(data.get("enabled", False)),
            streams=tuple(data.get("streams") or ()),
            poll_schedule=str(data.get("poll_schedule") or "every 1h"),
            storage=dict(data.get("storage") or data.get("storage_config") or {"kind": "omni_db"}),
            consumers=tuple(data.get("consumers") or ()),
            options=dict(data.get("options") or {}),
            cursor=dict(data.get("cursor") or {}),
        )


@dataclass(frozen=True)
class HealthResult:
    """Outcome of a plugin's ``health_check()`` call."""

    ok: bool
    status: str
    latency_ms: int = 0
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    detail: str = ""
    account_hint: Optional[str] = None

    def __post_init__(self) -> None:
        if self.status not in HEALTH_STATUSES:
            raise ValueError(f"health status must be one of {HEALTH_STATUSES}, got {self.status!r}")
        if self.ok and self.status != "ok":
            raise ValueError("HealthResult(ok=True) must have status='ok'")
        object.__setattr__(self, "checked_at", ensure_utc(self.checked_at))
        object.__setattr__(self, "latency_ms", max(0, int(self.latency_ms)))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "latency_ms": self.latency_ms,
            "checked_at": format_utc(self.checked_at),
            "detail": self.detail,
            "account_hint": self.account_hint,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HealthResult":
        return cls(
            ok=bool(data["ok"]),
            status=str(data["status"]),
            latency_ms=int(data.get("latency_ms", 0)),
            checked_at=ensure_utc(data["checked_at"]) if data.get("checked_at") else datetime.now(timezone.utc),
            detail=str(data.get("detail") or ""),
            account_hint=data.get("account_hint"),
        )


@dataclass(frozen=True)
class PluginRecord:
    """Canonical UTC telemetry/data record emitted by any plugin provider."""

    plugin_id: str
    stream: str
    external_id: str
    record_type: str
    observed_at: datetime
    ended_at: Optional[datetime] = None
    normalized: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)
    content_hash: str = ""

    def __post_init__(self) -> None:
        if not self.plugin_id or not _PLUGIN_ID_RE.match(self.plugin_id):
            raise ValueError(f"invalid plugin_id {self.plugin_id!r}")
        if not self.stream:
            raise ValueError("PluginRecord.stream must be non-empty")
        if not self.external_id:
            raise ValueError("PluginRecord.external_id must be non-empty")
        if not self.record_type:
            raise ValueError("PluginRecord.record_type must be non-empty")
        obs = ensure_utc(self.observed_at)
        end = ensure_utc(self.ended_at) if self.ended_at is not None else None
        norm = dict(self.normalized or {})
        raw = dict(self.raw or {})
        digest = self.content_hash or compute_content_hash(
            plugin_id=self.plugin_id,
            stream=self.stream,
            external_id=self.external_id,
            record_type=self.record_type,
            observed_at=obs,
            ended_at=end,
            normalized=norm,
        )
        object.__setattr__(self, "observed_at", obs)
        object.__setattr__(self, "ended_at", end)
        object.__setattr__(self, "normalized", norm)
        object.__setattr__(self, "raw", raw)
        object.__setattr__(self, "content_hash", digest)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "stream": self.stream,
            "external_id": self.external_id,
            "record_type": self.record_type,
            "observed_at": format_utc(self.observed_at),
            "ended_at": format_utc(self.ended_at) if self.ended_at is not None else None,
            "normalized": self.normalized,
            "raw": self.raw,
            "content_hash": self.content_hash,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PluginRecord":
        return cls(
            plugin_id=str(data["plugin_id"]),
            stream=str(data["stream"]),
            external_id=str(data["external_id"]),
            record_type=str(data["record_type"]),
            observed_at=ensure_utc(data["observed_at"]),
            ended_at=ensure_utc(data["ended_at"]) if data.get("ended_at") is not None else None,
            normalized=dict(data.get("normalized") or {}),
            raw=dict(data.get("raw") or {}),
            content_hash=str(data.get("content_hash") or ""),
        )


@dataclass
class SyncResult:
    """Outcome of a plugin's ``pull()`` call."""

    plugin_id: str
    ok: bool = True
    records: List[PluginRecord] = field(default_factory=list)
    next_cursor: Dict[str, Any] = field(default_factory=dict)
    counts: Dict[str, int] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    ended_at: Optional[datetime] = None
    # A failed pull sets this when the provider told us to stay away (HTTP 429 Retry-After):
    # core then skips polls until it has passed instead of retrying every schedule tick.
    retry_after_s: Optional[int] = None

    def __post_init__(self) -> None:
        self.started_at = ensure_utc(self.started_at)
        if self.retry_after_s is not None:
            self.retry_after_s = max(0, int(self.retry_after_s))
        if self.ended_at is not None:
            self.ended_at = ensure_utc(self.ended_at)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "ok": self.ok,
            "record_count": len(self.records),
            "next_cursor": dict(self.next_cursor),
            "counts": dict(self.counts),
            "errors": list(self.errors),
            "started_at": format_utc(self.started_at),
            "ended_at": format_utc(self.ended_at) if self.ended_at is not None else None,
            "retry_after_s": self.retry_after_s,
        }


@runtime_checkable
class Plugin(Protocol):
    """Protocol implemented by every Omni OS / Atma data plugin provider."""

    def manifest(self) -> PluginManifest: ...

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult: ...

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult: ...


def records_to_jsonl(records: Iterable[PluginRecord]) -> str:
    """Serialize canonical ``PluginRecord`` objects to newline-delimited JSON (JSONL)."""
    lines = [
        json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":"), default=str)
        for record in records
    ]
    return ("\n".join(lines) + "\n") if lines else ""


def records_from_jsonl(text: str) -> List[PluginRecord]:
    """Deserialize newline-delimited JSON (JSONL) into canonical ``PluginRecord`` objects."""
    out: List[PluginRecord] = []
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON on line {line_no}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"line {line_no}: expected JSON object, got {type(obj).__name__}")
        try:
            out.append(PluginRecord.from_dict(obj))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"line {line_no}: invalid PluginRecord: {exc}") from exc
    return out

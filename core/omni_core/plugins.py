"""Omni OS Core plugin runtime: enable, configure, health-check, sync, and Atma migration.

Stores plugin configs, canonical records, and sync run history in Omni's own Postgres
database (``OMNI_DATABASE_URL``, schema ``plugins``). Never accesses ``ATMA_DATABASE_URL``
directly: when ``"atma"`` is listed as a consumer for an Atma-compatible plugin, canonical
JSONL records are piped to ``atma/bin/atma plugin ingest`` and ``atma/bin/atma dokim run``.

Any other consumer names a registry domain that declares ``consume`` (see ``registry.Domain``).
Core pipes the same JSONL to that command in the domain's workdir. It never imports domain code
or reads a domain's database: the domain owns what it does with the records.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from omnikit.plugins import HealthResult, Plugin, PluginConfig, PluginRecord, RecordSink

from . import ledger as ledger_mod
from . import schedule as schedule_mod
from .ledger import CONNECT_TIMEOUT_S, Ledger, LedgerError, safe_connect_reason

CORE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = CORE_DIR.parent
DEFAULT_ATMA_BIN = REPO_ROOT / "atma" / "bin" / "atma"

STORAGE_KINDS = ("omni_db", "postgres", "jsonl", "composite")
_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _sdk():
    """Import ``omnikit.plugins`` lazily, falling back to this checkout's ``lib/src``."""
    try:
        import omnikit.plugins as sdk
        return sdk
    except ModuleNotFoundError:
        lib_src = str(REPO_ROOT / "lib" / "src")
        if lib_src not in sys.path:
            sys.path.insert(0, lib_src)
        import importlib
        importlib.invalidate_caches()
        # Clear any previously cached omnikit package from another checkout if it lacked plugins.
        if "omnikit" in sys.modules and not hasattr(sys.modules["omnikit"], "plugins"):
            existing_path = getattr(sys.modules["omnikit"], "__path__", None)
            our_pkg = str(REPO_ROOT / "lib" / "src" / "omnikit")
            if existing_path is not None and our_pkg not in existing_path:
                existing_path.insert(0, our_pkg)
        import omnikit.plugins as sdk
        return sdk


class PluginCoreError(RuntimeError):
    """Plugin configuration, storage, sync, or Atma handoff error."""


@dataclass(frozen=True)
class CommandResult:
    """Result of an external CLI invocation (e.g. ``atma/bin/atma``)."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


CommandRunner = Callable[..., CommandResult]   # (argv, input_text, cwd, timeout_s, env=None)

# What a domain consumer always sees of core's environment. Core runs under omni-svc with every
# machine secret loaded; a domain gets only these plus the names it declares in `consume_env`.
CONSUMER_BASE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR")


def _default_command_runner(
    argv: Sequence[str],
    input_text: Optional[str] = None,
    cwd: Optional[Path] = None,
    timeout_s: int = 120,
    env: Optional[Mapping[str, str]] = None,
) -> CommandResult:
    try:
        proc = subprocess.run(
            list(argv),
            input=input_text,
            capture_output=True,
            text=True,
            cwd=str(cwd) if cwd else None,
            timeout=timeout_s,
            check=False,
            env=dict(env) if env is not None else None,
        )
        return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except OSError as exc:
        return CommandResult(returncode=127, stdout="", stderr=f"could not run {argv[0]}: {exc}")
    except subprocess.TimeoutExpired:
        return CommandResult(returncode=124, stdout="", stderr=f"command timed out after {timeout_s}s")


def validate_storage_config(storage: Mapping[str, Any], *, _depth: int = 0) -> Dict[str, Any]:
    """Validate a plugin ``storage_config`` dict and reject raw credentials."""
    if not isinstance(storage, Mapping):
        raise PluginCoreError("storage config must be a mapping")
    if _depth > 3:
        raise PluginCoreError("composite storage config nesting too deep")
    kind = storage.get("kind")
    if kind not in STORAGE_KINDS:
        raise PluginCoreError(f"storage.kind must be one of {STORAGE_KINDS}, got {kind!r}")

    if "dsn" in storage or "password" in storage or "url" in storage:
        raise PluginCoreError(
            "storage config must not embed raw DSNs or passwords; use dsn_env to reference an env var name"
        )

    if kind == "omni_db":
        return {"kind": "omni_db"}

    if kind == "jsonl":
        path = storage.get("path")
        if not isinstance(path, str) or not path.strip():
            raise PluginCoreError("jsonl storage requires a non-empty `path`")
        return {
            "kind": "jsonl",
            "path": path.strip(),
            "dedupe": bool(storage.get("dedupe", True)),
        }

    if kind == "postgres":
        schema = str(storage.get("schema") or "plugins")
        table = str(storage.get("table") or "records")
        if not _IDENT_RE.match(schema):
            raise PluginCoreError(f"invalid postgres schema {schema!r}")
        if not _IDENT_RE.match(table):
            raise PluginCoreError(f"invalid postgres table {table!r}")
        out: Dict[str, Any] = {"kind": "postgres", "schema": schema, "table": table}
        dsn_env = storage.get("dsn_env")
        if dsn_env is not None:
            if not isinstance(dsn_env, str) or not _ENV_VAR_RE.match(dsn_env):
                raise PluginCoreError(f"postgres storage.dsn_env must be a valid env var name, got {dsn_env!r}")
            out["dsn_env"] = dsn_env
        return out

    # composite
    targets = storage.get("targets")
    if not isinstance(targets, list) or not targets:
        raise PluginCoreError("composite storage requires a non-empty `targets` list")
    validated_targets = [validate_storage_config(t, _depth=_depth + 1) for t in targets]
    return {"kind": "composite", "targets": validated_targets}


def build_sink(
    storage_config: Mapping[str, Any],
    *,
    dsn_url: str,
    env: Optional[Mapping[str, str]] = None,
) -> RecordSink:
    """Instantiate a ``RecordSink`` from a validated ``storage_config``."""
    cfg = validate_storage_config(storage_config)
    env_map = os.environ if env is None else env
    kind = cfg["kind"]

    sdk = _sdk()
    if kind == "omni_db":
        return sdk.PostgresSink(dsn_url, schema="plugins", table="records", versioned=True)
    if kind == "jsonl":
        return sdk.JsonlDumpSink(cfg["path"], dedupe=cfg.get("dedupe", True))
    if kind == "postgres":
        dsn_env = cfg.get("dsn_env")
        target_dsn = str(env_map.get(dsn_env, "")).strip() if dsn_env else dsn_url
        if not target_dsn:
            raise PluginCoreError(f"postgres sink env var {dsn_env!r} is not set")
        return sdk.PostgresSink(target_dsn, schema=cfg["schema"], table=cfg["table"])
    if kind == "composite":
        sinks = [build_sink(t, dsn_url=dsn_url, env=env_map) for t in cfg["targets"]]
        return sdk.CompositeSink(sinks)
    raise PluginCoreError(f"unsupported storage kind: {kind!r}")


def _validate_schedule(expr: str) -> str:
    if not isinstance(expr, str) or not expr.strip():
        raise PluginCoreError("poll_schedule must be a non-empty schedule string")
    try:
        schedule_mod.to_launchd(expr)
    except schedule_mod.ScheduleError as exc:
        raise PluginCoreError(f"invalid poll_schedule {expr!r}: {exc}") from exc
    return expr.strip()


def _validate_streams(plugin: Plugin, streams: Sequence[str]) -> Tuple[str, ...]:
    valid = set(plugin.manifest().stream_names())
    cleaned = tuple(s.strip() for s in streams if str(s).strip())
    if not cleaned:
        raise PluginCoreError(f"plugin {plugin.manifest().id!r}: at least one stream must be enabled")
    unknown = [s for s in cleaned if s not in valid]
    if unknown:
        raise PluginCoreError(
            f"plugin {plugin.manifest().id!r}: unknown stream(s) {unknown}; valid: {sorted(valid)}"
        )
    return cleaned


def _row_to_config_dict(row: Sequence[Any]) -> Dict[str, Any]:
    (
        plugin_id,
        enabled,
        streams,
        poll_schedule,
        storage_config,
        consumers,
        options,
        cursor,
        atma_compat,
        last_health_ok,
        last_health_status,
        last_health_detail,
        last_health_at,
        last_sync_status,
        last_sync_at,
        blocked_until,
        blocked_reason,
    ) = row
    return {
        "plugin_id": plugin_id,
        "enabled": bool(enabled),
        "streams": list(streams or []),
        "poll_schedule": poll_schedule,
        "storage": dict(storage_config or {"kind": "omni_db"}),
        "consumers": list(consumers or []),
        "options": dict(options or {}),
        "cursor": dict(cursor or {}),
        "atma_compat": dict(atma_compat or {}),
        "last_health_ok": last_health_ok,
        "last_health_status": last_health_status,
        "last_health_detail": last_health_detail,
        "last_health_at": _sdk().format_utc(last_health_at) if last_health_at else None,
        "last_sync_status": last_sync_status,
        "last_sync_at": _sdk().format_utc(last_sync_at) if last_sync_at else None,
        "blocked_until": _sdk().format_utc(blocked_until) if blocked_until else None,
        "blocked_reason": blocked_reason,
    }


_CONFIG_SELECT = (
    "select plugin_id, enabled, streams, poll_schedule, storage_config, consumers, "
    "options, cursor, atma_compat, last_health_ok, last_health_status, "
    "last_health_detail, last_health_at, last_sync_status, last_sync_at, "
    "blocked_until, blocked_reason "
    "from plugins.configs"
)

# A provider's Retry-After is honored, but a bad header cannot park a plugin for good.
MAX_COOLDOWN_S = 2 * 24 * 3600
# An enabled plugin is stale after this many missed schedule intervals, and never sooner than the floor.
STALE_FACTOR = 3
STALE_MIN_S = 600


class PluginManager:
    """Manages plugin configs, health checks, sync runs, sinks, and Atma handoffs in Omni DB."""

    def __init__(
        self,
        dsn_url: Optional[str] = None,
        *,
        env: Optional[Mapping[str, str]] = None,
        command_runner: Optional[CommandRunner] = None,
        atma_bin: Optional[Path] = None,
        repo_root: Optional[Path] = None,
        domains: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self._env: Mapping[str, str] = os.environ if env is None else env
        # Registry domains (name -> registry.Domain); loaded lazily from registry.yaml when needed.
        self._domains: Optional[Dict[str, Any]] = dict(domains) if domains is not None else None
        self._domains_error: Optional[str] = None
        self._dsn_override = dsn_url
        self._command_runner: CommandRunner = command_runner or _default_command_runner
        self._repo_root = Path(repo_root) if repo_root else REPO_ROOT
        if atma_bin is not None:
            self._atma_bin = Path(atma_bin)
        else:
            env_bin = str(self._env.get("OMNI_ATMA_BIN", "")).strip()
            self._atma_bin = Path(env_bin).expanduser() if env_bin else (self._repo_root / "atma" / "bin" / "atma")

    def _dsn(self) -> str:
        if self._dsn_override:
            return self._dsn_override
        try:
            return ledger_mod.dsn(dict(self._env))
        except LedgerError as exc:
            raise PluginCoreError(str(exc)) from exc

    def _connect(self):
        import psycopg2

        dsn_url = self._dsn()
        try:
            conn = psycopg2.connect(dsn_url, connect_timeout=CONNECT_TIMEOUT_S)
        except psycopg2.Error as exc:
            raise PluginCoreError(
                f"cannot connect to omni DB: {safe_connect_reason(exc, dsn_url)}"
            ) from None
        conn.autocommit = True
        return conn

    def _query(self, sql: str, args=None, *, fetch: bool = False):
        import psycopg2

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall() if fetch else None
        except psycopg2.Error as exc:
            msg = str(exc).strip().splitlines()[0]
            if 'relation "plugins.' in msg or 'schema "plugins"' in msg:
                raise PluginCoreError(
                    f"plugin tables missing ({msg}); run `omni migrate` first"
                ) from exc
            raise PluginCoreError(f"plugin DB query failed: {msg}") from exc
        finally:
            conn.close()

    def _resolve_plugin(self, plugin_id: str) -> Plugin:
        try:
            return _sdk().get_plugin(plugin_id)
        except KeyError as exc:
            raise PluginCoreError(str(exc)) from exc

    def _load_db_config(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        rows = self._query(f"{_CONFIG_SELECT} where plugin_id = %s", (plugin_id,), fetch=True)
        return _row_to_config_dict(rows[0]) if rows else None

    def get_config(self, plugin_id: str) -> PluginConfig:
        plugin = self._resolve_plugin(plugin_id)
        manifest = plugin.manifest()
        row = self._load_db_config(plugin_id)
        sdk = _sdk()
        if row is None:
            default_consumers = ("atma",) if manifest.atma_compat.compatible else ()
            return sdk.PluginConfig(
                plugin_id=plugin_id,
                enabled=False,
                streams=manifest.default_streams(),
                poll_schedule=manifest.default_schedule,
                storage={"kind": "omni_db"},
                consumers=default_consumers,
                options={},
                cursor={},
            )
        return sdk.PluginConfig(
            plugin_id=plugin_id,
            enabled=row["enabled"],
            streams=tuple(row["streams"] or manifest.default_streams()),
            poll_schedule=row["poll_schedule"] or manifest.default_schedule,
            storage=row["storage"] or {"kind": "omni_db"},
            consumers=tuple(row["consumers"]),
            options=row["options"],
            cursor=row["cursor"],
        )

    def _upsert_config(
        self,
        plugin_id: str,
        *,
        enabled: bool,
        streams: Sequence[str],
        poll_schedule: str,
        storage: Mapping[str, Any],
        consumers: Sequence[str],
        options: Mapping[str, Any],
        cursor: Mapping[str, Any],
        atma_compat: Mapping[str, Any],
    ) -> Dict[str, Any]:
        rows = self._query(
            "insert into plugins.configs ("
            "  plugin_id, enabled, streams, poll_schedule, storage_config, consumers, "
            "  options, cursor, atma_compat, updated_at"
            ") values (%s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s::jsonb, %s::jsonb, now()) "
            "on conflict (plugin_id) do update set "
            "  enabled = excluded.enabled, "
            "  streams = excluded.streams, "
            "  poll_schedule = excluded.poll_schedule, "
            "  storage_config = excluded.storage_config, "
            "  consumers = excluded.consumers, "
            "  options = excluded.options, "
            "  cursor = excluded.cursor, "
            "  atma_compat = excluded.atma_compat, "
            "  updated_at = now() "
            "returning plugin_id, enabled, streams, poll_schedule, storage_config, consumers, "
            "  options, cursor, atma_compat, last_health_ok, last_health_status, "
            "  last_health_detail, last_health_at, last_sync_status, last_sync_at, "
            "  blocked_until, blocked_reason",
            (
                plugin_id,
                bool(enabled),
                list(streams),
                poll_schedule,
                json.dumps(dict(storage), sort_keys=True),
                list(consumers),
                json.dumps(dict(options), sort_keys=True),
                json.dumps(dict(cursor), sort_keys=True),
                json.dumps(dict(atma_compat), sort_keys=True),
            ),
            fetch=True,
        )
        return _row_to_config_dict(rows[0])

    def list_plugins(self, *, atma_only: bool = False) -> List[Dict[str, Any]]:
        """List all registered plugins merged with their persisted DB configuration."""
        rows = self._query(f"{_CONFIG_SELECT} order by plugin_id", fetch=True)
        by_id = {r[0]: _row_to_config_dict(r) for r in rows}
        freshness = self.staleness()
        out: List[Dict[str, Any]] = []

        for plugin in _sdk().list_plugins(atma_compatible_only=atma_only):
            manifest = plugin.manifest()
            saved = by_id.pop(manifest.id, None)
            missing_env = manifest.auth.missing_env_vars(self._env)
            out.append({
                "plugin_id": manifest.id,
                "display_name": manifest.display_name,
                "version": manifest.version,
                "description": manifest.description,
                "registered": True,
                "enabled": saved["enabled"] if saved else False,
                "streams": saved["streams"] if saved else list(manifest.default_streams()),
                "poll_schedule": saved["poll_schedule"] if saved else manifest.default_schedule,
                "storage": saved["storage"] if saved else {"kind": "omni_db"},
                "consumers": saved["consumers"] if saved else (["atma"] if manifest.atma_compat.compatible else []),
                "options": saved["options"] if saved else {},
                "auth": {
                    "kind": manifest.auth.kind,
                    "env_vars": list(manifest.auth.env_vars),
                    "optional_env_vars": list(manifest.auth.optional_env_vars),
                    "configured": len(missing_env) == 0,
                    "missing_env_vars": missing_env,
                },
                "atma_compat": manifest.atma_compat.to_dict(),
                "last_health_ok": saved["last_health_ok"] if saved else None,
                "last_health_status": saved["last_health_status"] if saved else None,
                "last_health_at": saved["last_health_at"] if saved else None,
                "last_sync_status": saved["last_sync_status"] if saved else None,
                "last_sync_at": saved["last_sync_at"] if saved else None,
                "blocked_until": saved["blocked_until"] if saved else None,
                "blocked_reason": saved["blocked_reason"] if saved else None,
                **freshness.get(manifest.id, {"paused": False, "stale": False, "last_ok_at": None}),
            })

        if not atma_only:
            for pid, saved in sorted(by_id.items()):
                out.append({**saved, "registered": False,
                            **freshness.get(pid, {"paused": False, "stale": False, "last_ok_at": None})})
        return out

    def cooldown(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        """The active cooldown for ``plugin_id``, or None when polling is allowed."""
        rows = self._query(
            "select blocked_until, blocked_reason from plugins.configs "
            "where plugin_id = %s and blocked_until > now()",
            (plugin_id,),
            fetch=True,
        )
        if not rows:
            return None
        return {
            "blocked_until": _sdk().format_utc(rows[0][0]),
            "reason": rows[0][1] or "provider asked us to wait",
        }

    def staleness(self) -> Dict[str, Dict[str, Any]]:
        """Per configured plugin: is it paused, when did a sync last succeed, and is it overdue.

        A plugin is stale when it is enabled and nothing has synced ok for ``STALE_FACTOR`` schedule
        intervals (at least ``STALE_MIN_S``); ``options.stale_after_s`` overrides that. A plugin that
        never synced is measured from when its config was created.
        """
        rows = self._query(
            "select c.plugin_id, c.enabled, c.poll_schedule, c.options, c.created_at, "
            "  (select max(r.ended_at) from plugins.sync_runs r "
            "   where r.plugin_id = c.plugin_id and r.status = 'ok'), "
            "  coalesce(c.blocked_until > now(), false), now() "
            "from plugins.configs c",
            fetch=True,
        )
        out: Dict[str, Dict[str, Any]] = {}
        for pid, enabled, schedule, options, created_at, last_ok, paused, now in rows:
            try:
                interval = schedule_mod.interval_s(schedule)
            except schedule_mod.ScheduleError:
                interval = 24 * 3600
            override = (options or {}).get("stale_after_s")
            after = int(override) if isinstance(override, int) and override > 0 else max(STALE_MIN_S, STALE_FACTOR * interval)
            age = int((now - (last_ok or created_at)).total_seconds())
            out[pid] = {
                "paused": bool(paused),
                "last_ok_at": _sdk().format_utc(last_ok) if last_ok else None,
                "stale_after_s": after,
                "stale": bool(enabled and age > after),
            }
        return out

    def get_data_contract(self, plugin_id: str) -> Dict[str, Any]:
        """Return the declarative data contract and registered hook names for ``plugin_id``."""
        sdk = _sdk()
        try:
            contract = sdk.get_data_contract(plugin_id)
        except KeyError as exc:
            raise PluginCoreError(str(exc)) from exc
        return {
            **contract.to_dict(),
            "hooks": sdk.list_hooks(plugin_id).get(plugin_id, {"pull": [], "transform": []}),
        }

    def list_data_contracts(self) -> List[Dict[str, Any]]:
        """Return all registered plugin data contracts (separate from auth/connection state)."""
        sdk = _sdk()
        hooks = sdk.list_hooks()
        return [
            {
                **c.to_dict(),
                "hooks": hooks.get(c.plugin_id, {"pull": [], "transform": []}),
            }
            for c in sdk.list_data_contracts()
        ]

    def enable(
        self,
        plugin_id: str,
        *,
        streams: Optional[Sequence[str]] = None,
        poll_schedule: Optional[str] = None,
        storage: Optional[Mapping[str, Any]] = None,
        consumers: Optional[Sequence[str]] = None,
        options: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        plugin = self._resolve_plugin(plugin_id)
        manifest = plugin.manifest()
        current = self.get_config(plugin_id)

        eff_streams = _validate_streams(plugin, streams) if streams is not None else current.streams
        eff_schedule = _validate_schedule(poll_schedule) if poll_schedule is not None else current.poll_schedule
        eff_storage = validate_storage_config(storage) if storage is not None else validate_storage_config(current.storage)
        eff_consumers = self._check_consumers(consumers) if consumers is not None else current.consumers
        eff_options = dict(current.options)
        if options is not None:
            try:
                _sdk().validate_non_secret_options(options, where=f"plugin[{plugin_id}].options")
            except ValueError as exc:
                raise PluginCoreError(str(exc)) from exc
            eff_options.update(options)

        if hasattr(plugin, "validate_config"):
            plugin.validate_config(_sdk().PluginConfig(plugin_id, streams=eff_streams,
                                   options=eff_options, consumers=eff_consumers))
        return self._upsert_config(
            plugin_id,
            enabled=True,
            streams=eff_streams,
            poll_schedule=eff_schedule,
            storage=eff_storage,
            consumers=eff_consumers,
            options=eff_options,
            cursor=current.cursor,
            atma_compat=manifest.atma_compat.to_dict(),
        )

    def disable(self, plugin_id: str) -> Dict[str, Any]:
        plugin = self._resolve_plugin(plugin_id)
        manifest = plugin.manifest()
        current = self.get_config(plugin_id)
        return self._upsert_config(
            plugin_id,
            enabled=False,
            streams=current.streams,
            poll_schedule=current.poll_schedule,
            storage=current.storage,
            consumers=current.consumers,
            options=current.options,
            cursor=current.cursor,
            atma_compat=manifest.atma_compat.to_dict(),
        )

    def configure(
        self,
        plugin_id: str,
        *,
        streams: Optional[Sequence[str]] = None,
        poll_schedule: Optional[str] = None,
        storage: Optional[Mapping[str, Any]] = None,
        consumers: Optional[Sequence[str]] = None,
        options: Optional[Mapping[str, Any]] = None,
        replace_options: bool = False,
    ) -> Dict[str, Any]:
        plugin = self._resolve_plugin(plugin_id)
        manifest = plugin.manifest()
        current = self.get_config(plugin_id)

        eff_streams = _validate_streams(plugin, streams) if streams is not None else current.streams
        eff_schedule = _validate_schedule(poll_schedule) if poll_schedule is not None else current.poll_schedule
        eff_storage = validate_storage_config(storage) if storage is not None else validate_storage_config(current.storage)
        eff_consumers = self._check_consumers(consumers) if consumers is not None else current.consumers

        if options is not None:
            try:
                _sdk().validate_non_secret_options(options, where=f"plugin[{plugin_id}].options")
            except ValueError as exc:
                raise PluginCoreError(str(exc)) from exc
            eff_options = dict(options) if replace_options else {**current.options, **options}
        else:
            eff_options = dict(current.options)

        if hasattr(plugin, "validate_config"):
            plugin.validate_config(_sdk().PluginConfig(plugin_id, streams=eff_streams,
                                   options=eff_options, consumers=eff_consumers))
        return self._upsert_config(
            plugin_id,
            enabled=current.enabled,
            streams=eff_streams,
            poll_schedule=eff_schedule,
            storage=eff_storage,
            consumers=eff_consumers,
            options=eff_options,
            cursor=current.cursor,
            atma_compat=manifest.atma_compat.to_dict(),
        )

    def health(self, plugin_id: str, *, ignore_cooldown: bool = False) -> HealthResult:
        plugin = self._resolve_plugin(plugin_id)
        if not ignore_cooldown:
            hold = self.cooldown(plugin_id)
            if hold:
                # A probe would spend the quota the provider told us to leave alone.
                return _sdk().HealthResult(
                    ok=False,
                    status="rate_limited",
                    detail=f"paused until {hold['blocked_until']}: {hold['reason']}",
                )
        manifest = plugin.manifest()
        config = self.get_config(plugin_id)
        result = plugin.health_check(config, self._env)

        # Persist health snapshot (create row if not present yet, without enabling it).
        if self._load_db_config(plugin_id) is None:
            self._upsert_config(
                plugin_id,
                enabled=config.enabled,
                streams=config.streams,
                poll_schedule=config.poll_schedule,
                storage=config.storage,
                consumers=config.consumers,
                options=config.options,
                cursor=config.cursor,
                atma_compat=manifest.atma_compat.to_dict(),
            )
        self._query(
            "update plugins.configs set "
            "  last_health_ok = %s, last_health_status = %s, last_health_detail = %s, "
            "  last_health_at = %s, updated_at = now() "
            "where plugin_id = %s",
            (result.ok, result.status, result.detail, result.checked_at, plugin_id),
        )
        if "atma" in config.consumers and manifest.atma_compat.compatible:
            self._propagate_atma_health(plugin_id, result.status, result.detail, result.checked_at)
        return result

    def health_all(self, *, enabled_only: bool = True) -> Dict[str, HealthResult]:
        """Run health checks across configured plugins and propagate status to Atma."""
        if enabled_only:
            rows = self._query("select plugin_id from plugins.configs where enabled = true order by plugin_id", fetch=True)
            targets = [row[0] for row in rows]
        else:
            targets = [item["id"] for item in self.list_plugins()]
        return {pid: self.health(pid) for pid in targets}

    def _propagate_atma_health(
        self,
        plugin_id: str,
        status: str,
        detail: Optional[str],
        checked_at: Optional[datetime] = None,
        *,
        sync_status: Optional[str] = None,
        config: Optional[PluginConfig] = None,
    ) -> Optional[Dict[str, Any]]:
        """Best-effort propagation of plugin health status to Atma via ``atma plugin health-report``.

        With ``sync_status``, Atma's app also shows the plugin as connected and managed by Omni. Only
        the status goes to Atma, never a record: that needs the ``atma`` consumer.
        """
        cmd = [
            str(self._atma_bin),
            "plugin",
            "health-report",
            "--provider",
            plugin_id,
            "--status",
            status,
            "--managed-by",
            "omni",
        ]
        if detail:
            cmd.extend(["--detail", detail[:500]])
        if checked_at is not None:
            cmd.extend(["--checked-at", _sdk().format_utc(checked_at)])
        if sync_status is not None:
            cmd.extend(["--sync-status", sync_status])
        if config is not None:
            if config.streams:
                cmd.extend(["--streams", ",".join(config.streams)])
            if config.poll_schedule:
                cmd.extend(["--poll-schedule", config.poll_schedule])
        try:
            res = self._command_runner(cmd, None, self._repo_root, 30)
            return {"returncode": res.returncode, "stdout": res.stdout[:200], "stderr": res.stderr[:200]}
        except Exception as exc:  # noqa: BLE001
            return {"returncode": -1, "stderr": str(exc)}

    def _start_sync_run(self, plugin_id: str) -> int:
        rows = self._query(
            "insert into plugins.sync_runs (plugin_id, status) values (%s, 'running') returning id",
            (plugin_id,),
            fetch=True,
        )
        return int(rows[0][0])

    def _finish_sync_run(
        self,
        run_id: int,
        *,
        status: str,
        records_fetched: int = 0,
        records_inserted: int = 0,
        records_updated: int = 0,
        records_skipped: int = 0,
        sink_summary: Optional[Mapping[str, Any]] = None,
        consumer_results: Optional[Mapping[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        self._query(
            "update plugins.sync_runs set "
            "  status = %s, ended_at = now(), records_fetched = %s, records_inserted = %s, "
            "  records_updated = %s, records_skipped = %s, sink_summary = %s::jsonb, "
            "  consumer_results = %s::jsonb, error = %s "
            "where id = %s",
            (
                status,
                records_fetched,
                records_inserted,
                records_updated,
                records_skipped,
                json.dumps(dict(sink_summary or {}), sort_keys=True),
                json.dumps(dict(consumer_results or {}), sort_keys=True),
                error,
                run_id,
            ),
        )

    def _registry_domains(self) -> Dict[str, Any]:
        if self._domains is None:
            from . import registry as registry_mod
            try:
                self._domains = dict(registry_mod.load().domains)
            except registry_mod.RegistryError as exc:
                self._domains, self._domains_error = {}, str(exc)
        return self._domains

    def domain_consumers(self) -> Dict[str, Any]:
        """Registry domains that accept plugin records (declare ``consume``)."""
        return {name: d for name, d in self._registry_domains().items() if getattr(d, "consume", None)}

    def _check_consumers(self, consumers: Sequence[str]) -> Tuple[str, ...]:
        known = self.domain_consumers()
        out = []
        for name in consumers:
            if not isinstance(name, str) or not name.strip():
                raise PluginCoreError("consumer names must be non-empty strings")
            name = name.strip()
            if name != "atma" and name not in known:
                hint = f" ({self._domains_error})" if self._domains_error else ""
                raise PluginCoreError(
                    f"unknown consumer {name!r}: not 'atma' and no registry domain with `consume`{hint}; "
                    f"known: {', '.join(['atma', *sorted(known)])}"
                )
            if name not in out:
                out.append(name)
        return tuple(out)

    def _dispatch_domain_consumer(
        self,
        domain_name: str,
        plugin_id: str,
        records: Sequence[PluginRecord],
    ) -> Tuple[bool, Dict[str, Any]]:
        domain = self.domain_consumers().get(domain_name)
        if domain is None:
            hint = f": {self._domains_error}" if self._domains_error else ""
            return False, {"error": f"no registry domain {domain_name!r} with `consume`{hint}"}
        if not records:
            return True, {"skipped": "no records"}
        # Resolve once: the child already runs in workdir, so a relative path must not be joined twice.
        workdir = Path(domain.workdir).expanduser().resolve()
        argv = list(domain.consume)
        if "/" in argv[0] or argv[0].startswith("~"):
            head = Path(argv[0]).expanduser()
            argv[0] = str(head if head.is_absolute() else workdir / head)
        argv += ["--provider", plugin_id]
        names = CONSUMER_BASE_ENV + tuple(getattr(domain, "consume_env", ()) or ())
        child_env = {k: os.environ[k] for k in names if k in os.environ}
        res = self._command_runner(argv, _sdk().records_to_jsonl(records), workdir, 120, env=child_env)
        return res.returncode == 0, {
            "ingest": {
                "cmd": argv,
                "returncode": res.returncode,
                "stdout": res.stdout[:500],
                "stderr": res.stderr[:500],
            }
        }

    def _dispatch_atma_consumer(
        self,
        plugin_id: str,
        records: Sequence[PluginRecord],
        *,
        run_dokim: bool,
    ) -> Tuple[bool, Dict[str, Any]]:
        jsonl_payload = _sdk().records_to_jsonl(records)
        ingest_cmd = [
            str(self._atma_bin),
            "plugin",
            "ingest",
            "--provider",
            plugin_id,
            "--managed-by",
            "omni",
        ]
        ingest_res = self._command_runner(ingest_cmd, jsonl_payload, self._repo_root, 120)
        outcome: Dict[str, Any] = {
            "ingest": {
                "cmd": ingest_cmd,
                "returncode": ingest_res.returncode,
                "stdout": ingest_res.stdout[:500],
                "stderr": ingest_res.stderr[:500],
            }
        }
        if ingest_res.returncode != 0:
            return False, outcome

        if run_dokim:
            dokim_cmd = [str(self._atma_bin), "dokim", "run", "--provider", plugin_id]
            dokim_res = self._command_runner(dokim_cmd, None, self._repo_root, 120)
            outcome["dokim"] = {
                "cmd": dokim_cmd,
                "returncode": dokim_res.returncode,
                "stdout": dokim_res.stdout[:500],
                "stderr": dokim_res.stderr[:500],
            }
            if dokim_res.returncode != 0:
                return False, outcome
        return True, outcome

    def _skip_unconfigured(
        self,
        plugin_id: str,
        *,
        config: Any,
        manifest: Any,
        health_res: Any,
        sync_run_id: Optional[int],
        core_ledger: Optional[Ledger],
        core_run_id: Optional[int],
        dry_run: bool,
    ) -> Dict[str, Any]:
        """Record a plugin with no credentials as not configured, not as a failed sync.

        The info line is emitted only the first time (and on an explicit dry run).
        A later scheduled tick stays quiet and still returns ok so the job can exit 0.
        """
        sdk = _sdk()
        detail = health_res.detail or sdk.NOT_CONFIGURED_REASON
        already = False
        if not dry_run:
            prev = self._query(
                "select last_sync_status from plugins.configs where plugin_id = %s",
                (plugin_id,),
                fetch=True,
            )
            already = bool(prev) and prev[0][0] == sdk.NOT_CONFIGURED_STATUS
            if sync_run_id is not None:
                # Opened before pull. The status check only allows running/ok/failed,
                # and a not-configured skip is neither a data sync nor a failure.
                self._query(
                    "delete from plugins.sync_runs where id = %s and status = 'running'",
                    (sync_run_id,),
                )
            self._query(
                "update plugins.configs set "
                "  last_health_ok = false, last_health_status = %s, last_health_detail = %s, "
                "  last_health_at = %s, last_sync_status = %s, updated_at = now() "
                "where plugin_id = %s",
                (
                    sdk.NOT_CONFIGURED_STATUS,
                    detail,
                    health_res.checked_at,
                    sdk.NOT_CONFIGURED_STATUS,
                    plugin_id,
                ),
            )
            if "atma" in config.consumers and manifest.atma_compat.compatible:
                self._propagate_atma_health(
                    plugin_id, sdk.NOT_CONFIGURED_STATUS, detail, health_res.checked_at
                )
            if core_ledger is not None and core_run_id is not None:
                core_ledger.finish(
                    core_run_id,
                    status="ok",
                    exit_code=0,
                    reason="skipped: not configured",
                    cost_usd=None,
                    cost_source="none",
                    tokens_in=None,
                    tokens_out=None,
                    model=None,
                )
        announce = bool(dry_run or not already)
        if announce:
            sdk.log_unconfigured_skip(plugin_id)
        return {
            "ok": True,
            "skipped": True,
            "plugin_id": plugin_id,
            "reason": sdk.NOT_CONFIGURED_REASON,
            "status": sdk.NOT_CONFIGURED_STATUS,
            "health_status": sdk.NOT_CONFIGURED_STATUS,
            "sync_run_id": None,
            "records_fetched": 0,
            "errors": [],
            "announce": announce,
        }

    def sync(
        self,
        plugin_id: str,
        *,
        since: Optional[datetime] = None,
        dry_run: bool = False,
        run_dokim: bool = True,
        record_core_run: bool = False,
        ignore_cooldown: bool = False,
    ) -> Dict[str, Any]:
        """Pull records from ``plugin_id``, write to configured sink(s), and notify consumers.

        While the provider's cooldown is active this makes no request and records no run; the result
        carries ``paused`` so the caller can tell a deliberate wait from a failure.

        A plugin whose health is ``auth_missing`` (no credentials / not connected) is skipped as
        ``not_configured`` and does not count as a failure. A pull that errors when credentials
        are present still fails.
        """
        plugin = self._resolve_plugin(plugin_id)
        manifest = plugin.manifest()
        config = self.get_config(plugin_id)

        if not ignore_cooldown:
            hold = self.cooldown(plugin_id)
            if hold:
                return {
                    "ok": True,
                    "paused": True,
                    "plugin_id": plugin_id,
                    "sync_run_id": None,
                    "records_fetched": 0,
                    "errors": [],
                    "blocked_until": hold["blocked_until"],
                    "reason": hold["reason"],
                }

        if self._load_db_config(plugin_id) is None and not dry_run:
            self._upsert_config(
                plugin_id,
                enabled=config.enabled,
                streams=config.streams,
                poll_schedule=config.poll_schedule,
                storage=config.storage,
                consumers=config.consumers,
                options=config.options,
                cursor=config.cursor,
                atma_compat=manifest.atma_compat.to_dict(),
            )

        sync_run_id: Optional[int] = None if dry_run else self._start_sync_run(plugin_id)
        core_run_id: Optional[int] = None
        core_ledger: Optional[Ledger] = None
        if record_core_run and not dry_run:
            core_ledger = Ledger(self._dsn())
            core_run_id = core_ledger.start(
                job=f"plugin:{plugin_id}",
                domain="core",
                harness="script",
                model=None,
                registry_sha="plugin",
                log_path=None,
            )

        try:
            pull_res = plugin.pull(config, self._env, since=since, cursor=config.cursor)
        except Exception as exc:  # noqa: BLE001
            pull_res = _sdk().SyncResult(
                plugin_id=plugin_id,
                ok=False,
                errors=[f"plugin pull raised {type(exc).__name__}: {exc}"],
            )
        if not pull_res.ok:
            err_msg = "; ".join(pull_res.errors) or "plugin pull failed"
            wait_s = min(int(pull_res.retry_after_s or 0), MAX_COOLDOWN_S)
            if wait_s > 0:
                # The provider asked us to wait. Another request, even a health probe, spends the
                # quota it is protecting, so report the failure from the pull itself.
                h_ok, h_status, h_detail = False, "rate_limited", err_msg
                h_checked_at = datetime.now(timezone.utc)
            else:
                health_res = plugin.health_check(config, self._env)
                if _sdk().is_unconfigured_health(health_res.status):
                    return self._skip_unconfigured(
                        plugin_id,
                        config=config,
                        manifest=manifest,
                        health_res=health_res,
                        sync_run_id=sync_run_id,
                        core_ledger=core_ledger,
                        core_run_id=core_run_id,
                        dry_run=dry_run,
                    )
                h_ok = False
                h_status = health_res.status if not health_res.ok else "degraded"
                h_detail = health_res.detail if not health_res.ok else err_msg
                h_checked_at = health_res.checked_at
            self._query(
                "update plugins.configs set "
                "  last_health_ok = %s, last_health_status = %s, last_health_detail = %s, "
                "  last_health_at = %s, updated_at = now() "
                "where plugin_id = %s",
                (h_ok, h_status, h_detail, h_checked_at, plugin_id),
            )
            if wait_s > 0 and sync_run_id is not None:
                self._query(
                    "update plugins.configs set blocked_until = now() + %s * interval '1 second', "
                    "  blocked_reason = %s where plugin_id = %s",
                    (wait_s, err_msg[:500], plugin_id),
                )
            if not dry_run:
                self._propagate_atma_health(
                    plugin_id, h_status, h_detail, h_checked_at, sync_status="failed", config=config
                )
            if sync_run_id is not None:
                self._finish_sync_run(sync_run_id, status="failed", error=err_msg)
                self._query(
                    "update plugins.configs set last_sync_status = 'failed', last_sync_at = now(), "
                    "updated_at = now() where plugin_id = %s",
                    (plugin_id,),
                )
            if core_ledger is not None and core_run_id is not None:
                core_ledger.finish(
                    core_run_id,
                    status="failed",
                    exit_code=1,
                    reason=err_msg,
                    cost_usd=None,
                    cost_source="none",
                    tokens_in=None,
                    tokens_out=None,
                    model=None,
                )
            return {
                "ok": False,
                "plugin_id": plugin_id,
                "sync_run_id": sync_run_id,
                "records_fetched": 0,
                "errors": list(pull_res.errors),
            }

        try:
            records_to_write = _sdk().apply_hooks(
                plugin_id,
                pull_res.records,
                config,
                self._env,
                since=since,
                cursor=config.cursor,
            )
        except Exception as exc:  # noqa: BLE001
            err_msg = f"extension hook failed: {exc}"
            if sync_run_id is not None:
                self._finish_sync_run(sync_run_id, status="failed", error=err_msg)
            raise PluginCoreError(err_msg) from exc

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "plugin_id": plugin_id,
                "records_fetched": len(records_to_write),
                "counts": dict(pull_res.counts),
                "next_cursor": dict(pull_res.next_cursor),
            }

        try:
            sink = build_sink(config.storage, dsn_url=self._dsn(), env=self._env)
            sink_result = sink.write(records_to_write, sync_version=sync_run_id)
            retention_deleted = 0
            if plugin_id == "spotify" and config.options.get("retention_days"):
                from omnikit.plugins.retention import prune_records
                now = datetime.now(timezone.utc)
                cutoffs = {stream: now - timedelta(days=days)
                           for stream, days in config.options["retention_days"].items() if days is not None}
                retention_deleted = prune_records(sink, plugin_id, cutoffs)
        except Exception as exc:  # noqa: BLE001
            err_msg = f"sink write failed: {exc}"
            if sync_run_id is not None:
                self._finish_sync_run(
                    sync_run_id,
                    status="failed",
                    records_fetched=len(pull_res.records),
                    error=err_msg,
                )
                self._query(
                    "update plugins.configs set last_sync_status = 'failed', last_sync_at = now(), "
                    "updated_at = now() where plugin_id = %s",
                    (plugin_id,),
                )
            if core_ledger is not None and core_run_id is not None:
                core_ledger.finish(
                    core_run_id,
                    status="failed",
                    exit_code=1,
                    reason=err_msg,
                    cost_usd=None,
                    cost_source="none",
                    tokens_in=None,
                    tokens_out=None,
                    model=None,
                )
            raise PluginCoreError(err_msg) from exc

        consumer_results: Dict[str, Any] = {}
        consumers_ok = True
        consumer_err: Optional[str] = None

        # A slower, older poll may reach this point after a newer poll already committed.
        # Detect that and neither re-dispatch its stale records downstream nor move the
        # cursor backward. The newer sync owns the current cursor and consumer handoff.
        superseded = False
        if sync_run_id is not None:
            ver_rows = self._query(
                "select cursor_version from plugins.configs where plugin_id = %s",
                (plugin_id,),
                fetch=True,
            )
            current_cursor_version = int(ver_rows[0][0]) if ver_rows else 0
            superseded = sync_run_id <= current_cursor_version

        if not superseded and "atma" in config.consumers and manifest.atma_compat.compatible:
            atma_ok, atma_detail = self._dispatch_atma_consumer(
                plugin_id,
                records_to_write,
                run_dokim=run_dokim,
            )
            consumer_results["atma"] = atma_detail
            if not atma_ok:
                consumers_ok = False
                consumer_err = "atma consumer handoff failed"

        if not superseded:
            failed_domains = []
            for name in config.consumers:
                if name == "atma":
                    continue
                ok, detail = self._dispatch_domain_consumer(name, plugin_id, records_to_write)
                consumer_results[name] = detail
                if not ok:
                    failed_domains.append(name)
            if failed_domains:
                consumers_ok = False
                msg = f"{', '.join(failed_domains)} consumer handoff failed"
                consumer_err = f"{consumer_err}; {msg}" if consumer_err else msg

        final_status = "ok" if consumers_ok else "failed"
        self._finish_sync_run(
            sync_run_id,
            status=final_status,
            records_fetched=len(records_to_write),
            records_inserted=sink_result.inserted,
            records_updated=sink_result.updated,
            records_skipped=sink_result.skipped,
            sink_summary={**sink_result.to_dict(), "retention_deleted": retention_deleted, "superseded": superseded},
            consumer_results=consumer_results,
            error=consumer_err,
        )
        if superseded:
            # A newer sync already advanced the cursor and status; leave them untouched.
            pass
        elif consumers_ok:
            now_ts = datetime.now(timezone.utc)
            self._query(
                "update plugins.configs set cursor = %s::jsonb, cursor_version = %s, "
                "last_sync_status = 'ok', blocked_until = null, blocked_reason = null, "
                "last_sync_at = now(), last_health_ok = true, last_health_status = 'ok', "
                "last_health_detail = 'sync succeeded', last_health_at = %s, updated_at = now() "
                "where plugin_id = %s and %s > cursor_version",
                (json.dumps(pull_res.next_cursor, sort_keys=True), sync_run_id, now_ts, plugin_id, sync_run_id),
            )
            # The atma consumer already updates its own status. Tell the app about the others, but
            # only when the poll moved: a scheduler tick with no stream due proves nothing new.
            if "atma" not in config.consumers and (
                pull_res.records or dict(pull_res.next_cursor or {}) != dict(config.cursor or {})
            ):
                self._propagate_atma_health(
                    plugin_id, "ok", "sync succeeded", now_ts, sync_status="ok", config=config
                )
        else:
            self._query(
                "update plugins.configs set last_sync_status = 'failed', "
                "last_sync_at = now(), updated_at = now() where plugin_id = %s",
                (plugin_id,),
            )
            if "atma" not in config.consumers:
                self._propagate_atma_health(
                    plugin_id, "error", consumer_err, sync_status="failed", config=config
                )

        if core_ledger is not None and core_run_id is not None:
            core_ledger.finish(
                core_run_id,
                status=final_status,
                exit_code=0 if consumers_ok else 1,
                reason=consumer_err,
                cost_usd=None,
                cost_source="none",
                tokens_in=None,
                tokens_out=None,
                model=None,
            )

        return {
            "ok": consumers_ok,
            "plugin_id": plugin_id,
            "sync_run_id": sync_run_id,
            "core_run_id": core_run_id,
            "records_fetched": len(pull_res.records),
            "counts": dict(pull_res.counts),
            "sink": sink_result.to_dict(),
            "consumers": consumer_results,
            "error": consumer_err,
        }

    def sync_all(
        self,
        *,
        since: Optional[datetime] = None,
        dry_run: bool = False,
        run_dokim: bool = True,
        record_core_run: bool = False,
        ignore_cooldown: bool = False,
    ) -> List[Dict[str, Any]]:
        rows = self._query(
            "select plugin_id from plugins.configs where enabled = true order by plugin_id",
            fetch=True,
        )
        return [
            self.sync(
                row[0],
                since=since,
                dry_run=dry_run,
                run_dokim=run_dokim,
                record_core_run=record_core_run,
                ignore_cooldown=ignore_cooldown,
            )
            for row in rows
        ]

    def list_sync_runs(self, plugin_id: Optional[str] = None, *, limit: int = 20) -> List[Dict[str, Any]]:
        if plugin_id:
            rows = self._query(
                "select id, plugin_id, status, started_at, ended_at, records_fetched, "
                "records_inserted, records_updated, records_skipped, sink_summary, consumer_results, error "
                "from plugins.sync_runs where plugin_id = %s order by started_at desc limit %s",
                (plugin_id, int(limit)),
                fetch=True,
            )
        else:
            rows = self._query(
                "select id, plugin_id, status, started_at, ended_at, records_fetched, "
                "records_inserted, records_updated, records_skipped, sink_summary, consumer_results, error "
                "from plugins.sync_runs order by started_at desc limit %s",
                (int(limit),),
                fetch=True,
            )
        return [
            {
                "id": r[0],
                "plugin_id": r[1],
                "status": r[2],
                "started_at": _sdk().format_utc(r[3]) if r[3] else None,
                "ended_at": _sdk().format_utc(r[4]) if r[4] else None,
                "records_fetched": r[5],
                "records_inserted": r[6],
                "records_updated": r[7],
                "records_skipped": r[8],
                "sink_summary": r[9] or {},
                "consumer_results": r[10] or {},
                "error": r[11],
            }
            for r in rows
        ]

    def migrate_from_atma(
        self,
        *,
        dry_run: bool = False,
        providers: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Migrate standalone Atma plugins into Omni OS via Atma's CLI export + handoff.

        Never touches ``ATMA_DATABASE_URL`` directly:
        1. Runs ``atma/bin/atma plugin export --json`` to fetch standalone configs & records.
        2. Idempotently imports configs into ``plugins.configs`` (with ``consumers=['atma']``)
           and historical records into ``plugins.records``.
        3. Runs ``atma/bin/atma plugin handoff --provider <id> --managed-by omni`` for each
           migrated provider so standalone Atma stops double-polling.
        """
        export_cmd = [str(self._atma_bin), "plugin", "export", "--json"]
        export_res = self._command_runner(export_cmd, None, self._repo_root, 120)
        if export_res.returncode != 0:
            raise PluginCoreError(
                f"atma plugin export failed (exit {export_res.returncode}): {export_res.stderr.strip()}"
            )

        try:
            payload = json.loads(export_res.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise PluginCoreError(f"atma plugin export returned invalid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise PluginCoreError("atma plugin export JSON must be an object")

        raw_configs = payload.get("configs") or []
        raw_records = payload.get("records") or []
        if not isinstance(raw_configs, list):
            raise PluginCoreError("atma plugin export `configs` must be a list")

        sdk = _sdk()
        if isinstance(raw_records, str):
            parsed_records = sdk.records_from_jsonl(raw_records)
        elif isinstance(raw_records, list):
            parsed_records = [sdk.PluginRecord.from_dict(r) for r in raw_records]
        else:
            raise PluginCoreError("atma plugin export `records` must be a list or JSONL string")

        filter_set = set(providers) if providers else None
        configs = [
            c for c in raw_configs
            if isinstance(c, dict) and (filter_set is None or c.get("plugin_id") in filter_set)
        ]
        records = [
            r for r in parsed_records
            if filter_set is None or r.plugin_id in filter_set
        ]

        provider_ids = sorted({str(c["plugin_id"]) for c in configs if c.get("plugin_id")})

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "providers": provider_ids,
                "configs_to_migrate": len(configs),
                "records_to_migrate": len(records),
            }

        migrated_configs: List[str] = []
        for cfg in configs:
            pid = str(cfg["plugin_id"])
            plugin = self._resolve_plugin(pid)
            manifest = plugin.manifest()
            streams = tuple(cfg.get("streams") or manifest.default_streams())
            _validate_streams(plugin, streams)
            poll_schedule = _validate_schedule(str(cfg.get("poll_schedule") or manifest.default_schedule))
            options = dict(cfg.get("options") or {})
            try:
                sdk.validate_non_secret_options(options, where=f"migrate[{pid}].options")
            except ValueError as exc:
                raise PluginCoreError(str(exc)) from exc
            cursor = dict(cfg.get("cursor") or {})
            consumers = list(cfg.get("consumers") or [])
            if "atma" not in consumers and manifest.atma_compat.compatible:
                consumers.append("atma")

            self._upsert_config(
                pid,
                enabled=bool(cfg.get("enabled", True)),
                streams=streams,
                poll_schedule=poll_schedule,
                storage={"kind": "omni_db"},
                consumers=consumers,
                options=options,
                cursor=cursor,
                atma_compat=manifest.atma_compat.to_dict(),
            )
            if cfg.get("last_health_status") is not None:
                checked_at = sdk.ensure_utc(cfg["last_health_at"]) if cfg.get("last_health_at") else datetime.now(timezone.utc)
                self._query(
                    "update plugins.configs set last_health_ok = %s, last_health_status = %s, "
                    "last_health_detail = %s, last_health_at = %s where plugin_id = %s",
                    (
                        cfg.get("last_health_ok"),
                        cfg.get("last_health_status"),
                        cfg.get("last_health_detail"),
                        checked_at,
                        pid,
                    ),
                )
            migrated_configs.append(pid)

        sink_result = sdk.PostgresSink(self._dsn(), schema="plugins", table="records").write(records)

        handoffs: Dict[str, Any] = {}
        all_ok = True
        for pid in migrated_configs:
            handoff_cmd = [
                str(self._atma_bin),
                "plugin",
                "handoff",
                "--provider",
                pid,
                "--managed-by",
                "omni",
            ]
            res = self._command_runner(handoff_cmd, None, self._repo_root, 60)
            handoffs[pid] = {
                "cmd": handoff_cmd,
                "returncode": res.returncode,
                "stdout": res.stdout[:500],
                "stderr": res.stderr[:500],
            }
            if res.returncode != 0:
                all_ok = False

        return {
            "ok": all_ok,
            "dry_run": False,
            "providers": migrated_configs,
            "configs_migrated": len(migrated_configs),
            "records_inserted": sink_result.inserted,
            "records_updated": sink_result.updated,
            "records_skipped": sink_result.skipped,
            "handoffs": handoffs,
        }


# ---------------------------------------------------------------------------
# CLI wiring for `omni plugin ...`
# ---------------------------------------------------------------------------

def _parse_kv_options(pairs: Optional[Sequence[str]]) -> Optional[Dict[str, Any]]:
    if not pairs:
        return None
    out: Dict[str, Any] = {}
    for item in pairs:
        if "=" not in item:
            raise PluginCoreError(f"invalid --option {item!r}: expected KEY=VALUE")
        key, raw_val = item.split("=", 1)
        key = key.strip()
        val_str = raw_val.strip()
        try:
            val: Any = json.loads(val_str)
        except json.JSONDecodeError:
            val = val_str
        out[key] = val
    return out


def _parse_storage_args(opts: argparse.Namespace) -> Optional[Dict[str, Any]]:
    if getattr(opts, "storage_json", None):
        try:
            parsed = json.loads(opts.storage_json)
        except json.JSONDecodeError as exc:
            raise PluginCoreError(f"invalid --storage-json: {exc}") from exc
        return validate_storage_config(parsed)
    kind = getattr(opts, "storage_kind", None)
    if not kind:
        return None
    cfg: Dict[str, Any] = {"kind": kind}
    if kind == "jsonl":
        if not getattr(opts, "storage_path", None):
            raise PluginCoreError("--storage-kind jsonl requires --storage-path")
        cfg["path"] = opts.storage_path
    elif kind == "postgres":
        if getattr(opts, "storage_schema", None):
            cfg["schema"] = opts.storage_schema
        if getattr(opts, "storage_dsn_env", None):
            cfg["dsn_env"] = opts.storage_dsn_env
    return validate_storage_config(cfg)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="plugin_cmd", required=True)

    auth_p = sub.add_parser("auth", help="authorize an OAuth2 plugin interactively (whoop, google_drive, spotify)")
    auth_p.add_argument("plugin_id", help="OAuth2 provider ID (e.g. whoop, google_drive, spotify)")
    auth_p.add_argument("--client-id", help="OAuth2 client ID (else from env / plugins.env)")
    auth_p.add_argument("--client-secret", help="OAuth2 client secret (else from env / plugins.env)")
    auth_p.add_argument("--redirect-uri", help="Loopback redirect URI override")
    auth_p.add_argument("--scopes", help="Space- or comma-separated scopes override")
    auth_p.add_argument("--token-file", help="Private .env file to persist tokens into (default: ~/.config/omni/plugins.env)")
    auth_p.add_argument("--timeout", type=int, default=300)
    auth_p.add_argument("--no-browser", action="store_true", help="Print URL without opening browser")
    auth_p.add_argument("--manual", action="store_true", help="Paste callback URL or authorization code manually")
    auth_p.add_argument("--json", dest="as_json", action="store_true")

    connect_p = sub.add_parser("connect", help="connect Spotify with OAuth PKCE")
    connect_p.add_argument("plugin_id", choices=["spotify"])
    connect_p.add_argument("--client-id")
    connect_p.add_argument("--scope-preset", choices=["history", "read", "all"])
    connect_p.add_argument("--scopes", help="explicit space- or comma-separated scopes, overriding preset")
    connect_p.add_argument("--settings", help="non-secret Spotify PluginConfig JSON file")
    connect_p.add_argument("--credentials-file", help="private .env token file")
    connect_p.add_argument("--redirect-uri", default="http://127.0.0.1:8768/spotify/callback")
    connect_p.add_argument("--timeout", type=int, default=300)
    connect_p.add_argument("--no-browser", action="store_true")
    connect_p.add_argument("--enable", action="store_true", help="enable this config in Omni DB after consent")
    for name in ("connection", "disconnect"):
        p = sub.add_parser(name, help="show or clear local Spotify authorization")
        p.add_argument("plugin_id", choices=["spotify"])
        p.add_argument("--credentials-file")
    watch_p = sub.add_parser("watch", help="run Spotify polling in the foreground until interrupted")
    watch_p.add_argument("plugin_id", choices=["spotify"])
    watch_p.add_argument("--cycles", type=int, help="stop after this many cycles (default: until interrupted)")

    list_p = sub.add_parser("list", help="list registered plugins and their status")
    list_p.add_argument("--atma-only", action="store_true", help="only show Atma-compatible plugins")
    list_p.add_argument("--check", action="store_true",
                        help="exit 1 when an enabled plugin is paused by a rate limit or has stale data")
    list_p.add_argument("--json", dest="as_json", action="store_true")

    for name, help_text in (
        ("enable", "enable a plugin and save its configuration"),
        ("config", "update a plugin's streams, schedule, storage sink, consumers, or options"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("plugin_id")
        p.add_argument("--streams", help="comma-separated stream names")
        p.add_argument("--schedule", help="poll schedule (e.g. 'every 30m' or '07:00')")
        p.add_argument("--storage-kind", choices=["omni_db", "postgres", "jsonl"])
        p.add_argument("--storage-path", help="path for jsonl sink")
        p.add_argument("--storage-schema", help="schema for postgres sink")
        p.add_argument("--storage-dsn-env", help="env var name holding DSN for postgres sink")
        p.add_argument("--storage-json", help="full storage config JSON (supports composite sinks)")
        p.add_argument("--consumers", help="comma-separated consumers: 'atma' or registry domains with "
                                           "`consume` (e.g. 'raga'); empty string clears")
        p.add_argument("--option", action="append", help="non-secret option KEY=VALUE (repeatable)")
        p.add_argument("--json", dest="as_json", action="store_true")

    disable_p = sub.add_parser("disable", help="disable a plugin")
    disable_p.add_argument("plugin_id")
    disable_p.add_argument("--json", dest="as_json", action="store_true")

    health_p = sub.add_parser("health", help="run health check for one plugin or all enabled plugins")
    health_p.add_argument("plugin_id", nargs="?")
    health_p.add_argument("--all", dest="all_plugins", action="store_true")
    health_p.add_argument("--ignore-cooldown", action="store_true",
                          help="probe the provider even while it asked us to wait")
    health_p.add_argument("--json", dest="as_json", action="store_true")

    sync_p = sub.add_parser("sync", help="pull records from one plugin or all enabled plugins")
    sync_p.add_argument("plugin_id", nargs="?")
    sync_p.add_argument("--all", dest="all_plugins", action="store_true")
    sync_p.add_argument("--since", help="ISO-8601 UTC start timestamp")
    sync_p.add_argument("--dry-run", action="store_true")
    sync_p.add_argument("--ignore-cooldown", action="store_true",
                        help="sync even while the provider asked us to wait (a success clears the cooldown)")
    sync_p.add_argument("--no-dokim", action="store_true", help="skip triggering `atma dokim run`")
    sync_p.add_argument("--ledger-run", action="store_true", help="also record a row in core.runs")
    sync_p.add_argument("--json", dest="as_json", action="store_true")

    mig_p = sub.add_parser(
        "migrate-from-atma",
        help="migrate standalone Atma plugin configs & records into Omni OS",
    )
    mig_p.add_argument("--dry-run", action="store_true")
    mig_p.add_argument("--provider", action="append", dest="providers", help="filter to specific provider ID")
    mig_p.add_argument("--json", dest="as_json", action="store_true")

    contract_p = sub.add_parser(
        "contract",
        help="inspect plugin data contracts and registered extension hooks",
    )
    contract_p.add_argument("plugin_id", nargs="?")
    contract_p.add_argument("--json", dest="as_json", action="store_true")


def run(opts: argparse.Namespace, *, manager: Optional[PluginManager] = None) -> int:
    mgr = manager or PluginManager()
    cmd = opts.plugin_cmd
    as_json = bool(getattr(opts, "as_json", False))

    try:
        if cmd == "auth":
            from omnikit.plugins.oauth2 import run_interactive_oauth2_flow

            scopes = (
                [s for s in opts.scopes.replace(",", " ").split() if s]
                if getattr(opts, "scopes", None)
                else None
            )
            summary = run_interactive_oauth2_flow(
                opts.plugin_id,
                mgr._env,
                client_id=getattr(opts, "client_id", None),
                client_secret=getattr(opts, "client_secret", None),
                redirect_uri=getattr(opts, "redirect_uri", None),
                scopes=scopes,
                token_file=getattr(opts, "token_file", None),
                no_browser=bool(getattr(opts, "no_browser", False)),
                manual=bool(getattr(opts, "manual", False)),
                timeout_s=int(getattr(opts, "timeout", 300)),
            )
            if as_json:
                print(json.dumps(summary, indent=2))
            else:
                print(
                    f"{summary['plugin_id']}: authorized; tokens saved to {summary['token_file']} (mode 0600)"
                )
            return 0
        if cmd in ("connect", "connection", "disconnect", "watch"):
            from . import spotify_connect
            from omnikit.plugins.providers.spotify_auth import SpotifyAuthError
            if cmd == "connect":
                return spotify_connect.connect(opts, mgr)
            if cmd == "watch":
                return spotify_connect.watch(opts, mgr)
            return spotify_connect.connection_status(opts, mgr)
        if cmd == "list":
            items = mgr.list_plugins(atma_only=opts.atma_only)
            if as_json:
                print(json.dumps(items, indent=2))
            else:
                for item in items:
                    state = "enabled" if item.get("enabled") else "disabled"
                    auth_ok = "auth:ok" if item.get("auth", {}).get("configured") else "auth:missing"
                    health = item.get("last_health_status") or "-"
                    notes = ""
                    if item.get("paused"):
                        notes += f"  PAUSED until {item.get('blocked_until')}"
                    if item.get("stale"):
                        notes += f"  STALE (last ok sync {item.get('last_ok_at') or 'never'})"
                    print(
                        f"{item['plugin_id']:<16} {state:<9} {auth_ok:<13} "
                        f"health:{health:<13} schedule:{item.get('poll_schedule', '-')}{notes}"
                    )
            if getattr(opts, "check", False):
                return 1 if any(i.get("enabled") and (i.get("paused") or i.get("stale")) for i in items) else 0
            return 0

        if cmd in ("enable", "config"):
            streams = [s.strip() for s in opts.streams.split(",") if s.strip()] if opts.streams else None
            consumers = None
            if opts.consumers is not None:
                consumers = [c.strip() for c in opts.consumers.split(",") if c.strip()]
            storage = _parse_storage_args(opts)
            options = _parse_kv_options(opts.option)
            fn = mgr.enable if cmd == "enable" else mgr.configure
            res = fn(
                opts.plugin_id,
                streams=streams,
                poll_schedule=opts.schedule,
                storage=storage,
                consumers=consumers,
                options=options,
            )
            if as_json:
                print(json.dumps(res, indent=2))
            else:
                print(
                    f"{res['plugin_id']}: enabled={res['enabled']} streams={','.join(res['streams'])} "
                    f"schedule={res['poll_schedule']!r} storage={res['storage'].get('kind')} "
                    f"consumers={','.join(res['consumers']) or '-'}"
                )
            return 0

        if cmd == "disable":
            res = mgr.disable(opts.plugin_id)
            if as_json:
                print(json.dumps(res, indent=2))
            else:
                print(f"{res['plugin_id']}: disabled")
            return 0

        if cmd == "health":
            if opts.all_plugins or not opts.plugin_id:
                targets = [item["plugin_id"] for item in mgr.list_plugins() if item.get("registered")]
            else:
                targets = [opts.plugin_id]
            ignore = bool(getattr(opts, "ignore_cooldown", False))
            results = {pid: mgr.health(pid, ignore_cooldown=ignore) for pid in targets}
            if as_json:
                print(json.dumps({pid: r.to_dict() for pid, r in results.items()}, indent=2))
            else:
                for pid, r in results.items():
                    hint = f" ({r.account_hint})" if r.account_hint else ""
                    print(f"{pid:<16} {r.status:<14} {r.latency_ms:>4}ms  {r.detail}{hint}")
            return 0 if all(r.ok for r in results.values()) else 1

        if cmd == "sync":
            if not as_json:
                _sdk().enable_unconfigured_skip_logging()
            since_dt = None
            if opts.since:
                try:
                    since_dt = _sdk().ensure_utc(opts.since)
                except (ValueError, TypeError) as exc:
                    raise PluginCoreError(f"invalid --since timestamp {opts.since!r}: {exc}") from exc
            if opts.all_plugins or not opts.plugin_id:
                results_list = mgr.sync_all(
                    since=since_dt,
                    dry_run=opts.dry_run,
                    run_dokim=not opts.no_dokim,
                    record_core_run=opts.ledger_run,
                    ignore_cooldown=bool(getattr(opts, "ignore_cooldown", False)),
                )
            else:
                results_list = [
                    mgr.sync(
                        opts.plugin_id,
                        since=since_dt,
                        dry_run=opts.dry_run,
                        run_dokim=not opts.no_dokim,
                        record_core_run=opts.ledger_run,
                        ignore_cooldown=bool(getattr(opts, "ignore_cooldown", False)),
                    )
                ]
            if as_json:
                print(json.dumps(results_list, indent=2))
            else:
                for r in results_list:
                    if r.get("paused"):
                        print(f"{r['plugin_id']:<16} paused   until {r['blocked_until']} ({r['reason']})")
                        continue
                    if r.get("skipped"):
                        # not_configured is logged once at info inside the sync.
                        if r.get("status") != "not_configured":
                            print(f"{r['plugin_id']:<16} skipped  ({r.get('reason', '')})")
                        continue
                    status = "ok" if r.get("ok") else "failed"
                    fetched = r.get("records_fetched", 0)
                    print(f"{r['plugin_id']:<16} {status:<8} fetched={fetched}")
            return 0 if all(r.get("ok") for r in results_list) else 1

        if cmd == "migrate-from-atma":
            summary = mgr.migrate_from_atma(dry_run=opts.dry_run, providers=opts.providers)
            if as_json:
                print(json.dumps(summary, indent=2))
            else:
                mode = "dry-run" if summary.get("dry_run") else "migrated"
                print(f"migrate-from-atma ({mode}): providers={','.join(summary.get('providers') or []) or '(none)'}")
            return 0 if summary.get("ok") else 1

        if cmd == "contract":
            if opts.plugin_id:
                data: Any = mgr.get_data_contract(opts.plugin_id)
                items_c = [data]
            else:
                items_c = mgr.list_data_contracts()
                data = items_c
            if as_json:
                print(json.dumps(data, indent=2))
            else:
                for c in items_c:
                    streams = ",".join(s["stream"] for s in c["streams"])
                    sched = c["default_pull"]["poll_schedule"]
                    print(f"{c['plugin_id']:<16} v{c['version']:<8} streams={streams} schedule={sched!r}")
            return 0

        raise PluginCoreError(f"unknown plugin command {cmd!r}")
    except RuntimeError as exc:
        print(f"omni plugin: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except (PluginCoreError, ValueError, OSError) as exc:
        print(f"omni plugin: {exc}", file=sys.stderr)
        return 2

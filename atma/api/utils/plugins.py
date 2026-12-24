"""Standalone Atma plugin runtime & Omni OS CLI handoff layer (OMNI-128).

Stores per-owner plugin configs (`public.plugin_configs`), canonical telemetry records
(`public.plugin_records`), and sync runs (`public.plugin_sync_runs`) in the Atma Postgres
database. Never imports from `core/` and never stores secrets in the database.

Supports two operating modes seamlessly:
- Standalone Atma (`managed_by = 'atma'`): Atma polls providers directly via `omnikit.plugins`.
- Omni OS full suite (`managed_by = 'omni'`): Omni Core polls providers and pipes canonical JSONL
  records into `atma plugin ingest --provider <id> --managed-by omni`. Standalone sync skips
  Omni-managed providers unless `force=True` to avoid double-polling.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from utils.db import Database, db as default_db

REPO_ROOT = Path(__file__).resolve().parents[3]
MANAGED_BY_VALUES = ("atma", "omni")

# A sync older than this no longer proves that the plugin works. The slowest schedule the app offers
# is once a day, so this allows one missed run.
SYNC_FRESH_FOR = timedelta(hours=48)


def _sdk():
    """Import ``omnikit.plugins``, falling back to this checkout's ``lib/src``."""
    try:
        import omnikit.plugins as sdk
        return sdk
    except ModuleNotFoundError:
        lib_src = str(REPO_ROOT / "lib" / "src")
        if lib_src not in sys.path:
            sys.path.insert(0, lib_src)
        importlib.invalidate_caches()
        if "omnikit" in sys.modules and not hasattr(sys.modules["omnikit"], "plugins"):
            existing_path = getattr(sys.modules["omnikit"], "__path__", None)
            our_pkg = str(REPO_ROOT / "lib" / "src" / "omnikit")
            if existing_path is not None and our_pkg not in existing_path:
                existing_path.insert(0, our_pkg)
        import omnikit.plugins as sdk
        return sdk


def _db(database: Optional[Database]) -> Database:
    return default_db if database is None else database


def _env_map(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def _resolve_plugin(plugin_id: str):
    pid = (plugin_id or "").strip()
    if not pid:
        raise ValueError("plugin_id must be a non-empty string")
    try:
        return _sdk().get_plugin(pid)
    except KeyError as exc:
        raise LookupError(str(exc)) from exc


def _validate_managed_by(managed_by: str) -> str:
    val = (managed_by or "").strip().lower()
    if val not in MANAGED_BY_VALUES:
        raise ValueError(f"managed_by must be one of {MANAGED_BY_VALUES}, got {managed_by!r}")
    return val


def _validate_streams(plugin, streams: Sequence[str]) -> List[str]:
    valid = set(plugin.manifest().stream_names())
    cleaned = [str(s).strip() for s in streams if str(s).strip()]
    if not cleaned:
        raise ValueError(f"plugin {plugin.manifest().id!r}: at least one stream must be enabled")
    unknown = [s for s in cleaned if s not in valid]
    if unknown:
        raise ValueError(
            f"plugin {plugin.manifest().id!r}: unknown stream(s) {unknown}; valid: {sorted(valid)}"
        )
    return cleaned


def _validate_options(plugin_id: str, options: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(options, Mapping):
        raise ValueError("options must be a mapping")
    _sdk().validate_non_secret_options(options, where=f"plugin[{plugin_id}].options")
    return dict(options)


def _load_row(database: Database, owner_id: int, plugin_id: str) -> Optional[Dict[str, Any]]:
    rows = database.query(
        "SELECT owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, "
        "streams, poll_schedule, options, cursor, last_health_status, last_health_detail, "
        "last_health_at, last_sync_status, last_sync_at, last_sync_error, created_at, updated_at "
        "FROM public.plugin_configs WHERE owner_id = %s AND plugin_id = %s",
        (int(owner_id), plugin_id),
    )
    return rows[0] if rows else None


def _upsert_row(
    database: Database,
    *,
    owner_id: int,
    plugin_id: str,
    enabled: bool,
    managed_by: str,
    dokim_registered: bool,
    atma_compat: Mapping[str, Any],
    streams: Sequence[str],
    poll_schedule: Optional[str],
    options: Mapping[str, Any],
    cursor: Mapping[str, Any],
) -> Dict[str, Any]:
    rows = database.query(
        "INSERT INTO public.plugin_configs ("
        "  owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, "
        "  streams, poll_schedule, options, cursor, updated_at"
        ") VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, NOW()) "
        "ON CONFLICT (owner_id, plugin_id) DO UPDATE SET "
        "  enabled = EXCLUDED.enabled, "
        "  managed_by = EXCLUDED.managed_by, "
        "  dokim_registered = EXCLUDED.dokim_registered, "
        "  atma_compat = EXCLUDED.atma_compat, "
        "  streams = EXCLUDED.streams, "
        "  poll_schedule = EXCLUDED.poll_schedule, "
        "  options = EXCLUDED.options, "
        "  cursor = EXCLUDED.cursor, "
        "  updated_at = NOW() "
        "RETURNING owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, "
        "  streams, poll_schedule, options, cursor, last_health_status, last_health_detail, "
        "  last_health_at, last_sync_status, last_sync_at, last_sync_error, created_at, updated_at",
        (
            int(owner_id),
            plugin_id,
            bool(enabled),
            managed_by,
            bool(dokim_registered),
            json.dumps(dict(atma_compat), sort_keys=True),
            list(streams),
            poll_schedule,
            json.dumps(dict(options), sort_keys=True),
            json.dumps(dict(cursor), sort_keys=True),
        ),
    )
    return rows[0]


def _build_sdk_config(plugin, row: Optional[Dict[str, Any]]):
    sdk = _sdk()
    manifest = plugin.manifest()
    consumers = ("atma",) if manifest.atma_compat.compatible else ()
    if row is None:
        return sdk.PluginConfig(
            plugin_id=manifest.id,
            enabled=False,
            streams=manifest.default_streams(),
            poll_schedule=manifest.default_schedule,
            storage={"kind": "atma_db"},
            consumers=consumers,
            options={},
            cursor={},
        )
    return sdk.PluginConfig(
        plugin_id=manifest.id,
        enabled=bool(row["enabled"]),
        streams=tuple(row.get("streams") or manifest.default_streams()),
        poll_schedule=row.get("poll_schedule") or manifest.default_schedule,
        storage={"kind": "atma_db"},
        consumers=consumers,
        options=dict(row.get("options") or {}),
        cursor=dict(row.get("cursor") or {}),
    )


def _upsert_records(
    database: Database,
    owner_id: int,
    records: Sequence[Any],
    sync_version: Optional[int] = None,
) -> Tuple[int, int, int]:
    """Upsert canonical PluginRecords into ``public.plugin_records``.

    Returns ``(inserted, updated, skipped)``. When ``sync_version`` is provided (the id of
    the sync run that produced ``records``) a slower, older poll cannot overwrite a row a
    newer sync already advanced.
    """
    inserted = 0
    updated = 0
    skipped = 0
    if not records:
        return inserted, updated, skipped

    versioned = sync_version is not None
    if versioned:
        columns = (
            "owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, "
            "normalized, raw, content_hash, sync_version, ingested_at"
        )
        placeholders = "%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, NOW()"
        version_guard = " AND EXCLUDED.sync_version > public.plugin_records.sync_version"
        set_version = "sync_version = EXCLUDED.sync_version, "
    else:
        columns = (
            "owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, "
            "normalized, raw, content_hash, ingested_at"
        )
        placeholders = "%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, NOW()"
        version_guard = ""
        set_version = ""

    sql = (
        f"INSERT INTO public.plugin_records ({columns}) VALUES ({placeholders}) "
        "ON CONFLICT (owner_id, plugin_id, external_id) DO UPDATE SET "
        "  stream = EXCLUDED.stream, "
        "  record_type = EXCLUDED.record_type, "
        "  observed_at = EXCLUDED.observed_at, "
        "  ended_at = EXCLUDED.ended_at, "
        "  normalized = EXCLUDED.normalized, "
        "  raw = EXCLUDED.raw, "
        "  content_hash = EXCLUDED.content_hash, "
        f"  {set_version}"
        "  ingested_at = NOW() "
        "WHERE public.plugin_records.content_hash IS DISTINCT FROM EXCLUDED.content_hash "
        f"{version_guard} "
        "RETURNING (xmax = 0) AS inserted"
    )
    with database.cursor() as cur:
        for rec in records:
            params = (
                int(owner_id),
                rec.plugin_id,
                rec.stream,
                rec.external_id,
                rec.record_type,
                rec.observed_at,
                rec.ended_at,
                json.dumps(rec.normalized, sort_keys=True, default=str),
                json.dumps(rec.raw, sort_keys=True, default=str),
                rec.content_hash,
            )
            if versioned:
                params += (sync_version,)
            cur.execute(sql, params)
            row = cur.fetchone()
            if row is None:
                skipped += 1
            elif row["inserted"]:
                inserted += 1
            else:
                updated += 1
    return inserted, updated, skipped


def _start_sync_run(database: Database, owner_id: int, plugin_id: str, managed_by: str) -> int:
    rows = database.query(
        "INSERT INTO public.plugin_sync_runs (owner_id, plugin_id, managed_by, status) "
        "VALUES (%s, %s, %s, 'running') RETURNING id",
        (int(owner_id), plugin_id, managed_by),
    )
    return int(rows[0]["id"])


def _finish_sync_run(
    database: Database,
    run_id: int,
    *,
    status: str,
    records_pulled: int = 0,
    records_upserted: int = 0,
    error: Optional[str] = None,
) -> None:
    database.query(
        "UPDATE public.plugin_sync_runs SET "
        "  status = %s, ended_at = NOW(), records_pulled = %s, records_upserted = %s, error = %s "
        "WHERE id = %s",
        (status, int(records_pulled), int(records_upserted), error, int(run_id)),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def list_plugin_configs(
    owner_id: int = 1,
    *,
    atma_only: bool = False,
    env: Optional[Mapping[str, str]] = None,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    """List registered plugins merged with persisted per-owner DB state (never leaks secrets)."""
    conn = _db(database)
    env_vars = _env_map(env)
    saved_rows = conn.query(
        "SELECT owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, "
        "streams, poll_schedule, options, cursor, last_health_status, last_health_detail, "
        "last_health_at, last_sync_status, last_sync_at, last_sync_error "
        "FROM public.plugin_configs WHERE owner_id = %s ORDER BY plugin_id",
        (int(owner_id),),
    )
    by_id = {r["plugin_id"]: r for r in saved_rows}
    out: List[Dict[str, Any]] = []

    for plugin in _sdk().list_plugins(atma_compatible_only=atma_only):
        manifest = plugin.manifest()
        saved = by_id.pop(manifest.id, None)
        missing_env = manifest.auth.missing_env_vars(env_vars)
        out.append({
            "plugin_id": manifest.id,
            "display_name": manifest.display_name,
            "version": manifest.version,
            "description": manifest.description,
            "registered": True,
            "enabled": bool(saved["enabled"]) if saved else False,
            "managed_by": saved["managed_by"] if saved else "atma",
            "dokim_registered": bool(saved["dokim_registered"]) if saved else False,
            "streams": list(saved["streams"]) if saved and saved.get("streams") else list(manifest.default_streams()),
            "poll_schedule": (saved.get("poll_schedule") if saved else None) or manifest.default_schedule,
            "options": dict(saved["options"]) if saved and saved.get("options") else {},
            "auth": {
                "kind": manifest.auth.kind,
                "env_vars": list(manifest.auth.env_vars),
                "optional_env_vars": list(manifest.auth.optional_env_vars),
                "configured": len(missing_env) == 0 or _synced_elsewhere(saved),
                "missing_env_vars": missing_env,
            },
            "atma_compat": manifest.atma_compat.to_dict(),
            "last_health_status": saved["last_health_status"] if saved else None,
            "last_health_detail": saved["last_health_detail"] if saved else None,
            "last_health_at": saved["last_health_at"] if saved else None,
            "last_sync_status": saved["last_sync_status"] if saved else None,
            "last_sync_at": saved["last_sync_at"] if saved else None,
            "last_sync_error": saved["last_sync_error"] if saved else None,
        })

    if not atma_only:
        for pid, saved in sorted(by_id.items()):
            if (saved.get("atma_compat") or {}).get("local"):
                continue  # Atma's own evidence, such as exams: no account, settings or sync to show
            out.append({
                "plugin_id": pid,
                "display_name": pid,
                "version": "unknown",
                "description": "",
                "registered": False,
                "enabled": bool(saved["enabled"]),
                "managed_by": saved["managed_by"],
                "dokim_registered": bool(saved["dokim_registered"]),
                "streams": list(saved.get("streams") or []),
                "poll_schedule": saved.get("poll_schedule"),
                "options": dict(saved.get("options") or {}),
                "auth": {
                    "kind": "none",
                    "env_vars": [],
                    "optional_env_vars": [],
                    "configured": False,
                    "missing_env_vars": [],
                },
                "atma_compat": dict(saved.get("atma_compat") or {}),
                "last_health_status": saved["last_health_status"],
                "last_health_detail": saved["last_health_detail"],
                "last_health_at": saved["last_health_at"],
                "last_sync_status": saved["last_sync_status"],
                "last_sync_at": saved["last_sync_at"],
                "last_sync_error": saved["last_sync_error"],
            })
    return out


def get_plugin_config(
    plugin_id: str,
    owner_id: int = 1,
    *,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    row = _load_row(conn, owner_id, manifest.id)
    if row is not None:
        return row
    return {
        "owner_id": int(owner_id),
        "plugin_id": manifest.id,
        "enabled": False,
        "managed_by": "atma",
        "dokim_registered": False,
        "atma_compat": manifest.atma_compat.to_dict(),
        "streams": list(manifest.default_streams()),
        "poll_schedule": manifest.default_schedule,
        "options": {},
        "cursor": {},
        "last_health_status": None,
        "last_health_detail": None,
        "last_health_at": None,
        "last_sync_status": None,
        "last_sync_at": None,
        "last_sync_error": None,
    }


def enable_plugin(
    plugin_id: str,
    owner_id: int = 1,
    *,
    streams: Optional[Sequence[str]] = None,
    poll_schedule: Optional[str] = None,
    options: Optional[Mapping[str, Any]] = None,
    managed_by: Optional[str] = None,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Enable a plugin for ``owner_id`` and auto-register Dokim compatibility."""
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    existing = _load_row(conn, owner_id, manifest.id)

    eff_streams = (
        _validate_streams(plugin, streams)
        if streams is not None
        else list((existing.get("streams") if existing else None) or manifest.default_streams())
    )
    eff_schedule = (
        poll_schedule.strip()
        if poll_schedule is not None and poll_schedule.strip()
        else ((existing.get("poll_schedule") if existing else None) or manifest.default_schedule)
    )
    eff_managed_by = (
        _validate_managed_by(managed_by)
        if managed_by is not None
        else (existing["managed_by"] if existing else "atma")
    )
    eff_options = dict(existing.get("options") or {}) if existing else {}
    if options is not None:
        eff_options.update(_validate_options(manifest.id, options))

    return _upsert_row(
        conn,
        owner_id=owner_id,
        plugin_id=manifest.id,
        enabled=True,
        managed_by=eff_managed_by,
        dokim_registered=bool(manifest.atma_compat.compatible),
        atma_compat=manifest.atma_compat.to_dict(),
        streams=eff_streams,
        poll_schedule=eff_schedule,
        options=eff_options,
        cursor=dict(existing.get("cursor") or {}) if existing else {},
    )


def disable_plugin(
    plugin_id: str,
    owner_id: int = 1,
    *,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    existing = _load_row(conn, owner_id, manifest.id)

    return _upsert_row(
        conn,
        owner_id=owner_id,
        plugin_id=manifest.id,
        enabled=False,
        managed_by=existing["managed_by"] if existing else "atma",
        dokim_registered=bool(existing["dokim_registered"]) if existing else False,
        atma_compat=manifest.atma_compat.to_dict(),
        streams=list((existing.get("streams") if existing else None) or manifest.default_streams()),
        poll_schedule=(existing.get("poll_schedule") if existing else None) or manifest.default_schedule,
        options=dict(existing.get("options") or {}) if existing else {},
        cursor=dict(existing.get("cursor") or {}) if existing else {},
    )


def configure_plugin(
    plugin_id: str,
    owner_id: int = 1,
    *,
    streams: Optional[Sequence[str]] = None,
    poll_schedule: Optional[str] = None,
    options: Optional[Mapping[str, Any]] = None,
    replace_options: bool = False,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Update streams, poll_schedule, and/or non-secret options for ``plugin_id``."""
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    existing = _load_row(conn, owner_id, manifest.id)

    eff_streams = (
        _validate_streams(plugin, streams)
        if streams is not None
        else list((existing.get("streams") if existing else None) or manifest.default_streams())
    )
    eff_schedule = (
        poll_schedule.strip()
        if poll_schedule is not None and poll_schedule.strip()
        else ((existing.get("poll_schedule") if existing else None) or manifest.default_schedule)
    )
    if options is not None:
        validated = _validate_options(manifest.id, options)
        eff_options = validated if replace_options else {**(dict(existing.get("options") or {}) if existing else {}), **validated}
    else:
        eff_options = dict(existing.get("options") or {}) if existing else {}

    return _upsert_row(
        conn,
        owner_id=owner_id,
        plugin_id=manifest.id,
        enabled=bool(existing["enabled"]) if existing else False,
        managed_by=existing["managed_by"] if existing else "atma",
        dokim_registered=bool(existing["dokim_registered"]) if existing else bool(manifest.atma_compat.compatible),
        atma_compat=manifest.atma_compat.to_dict(),
        streams=eff_streams,
        poll_schedule=eff_schedule,
        options=eff_options,
        cursor=dict(existing.get("cursor") or {}) if existing else {},
    )


def auth_plugin(
    plugin_id: str,
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    scopes: Optional[Sequence[str]] = None,
    token_file: Optional[str] = None,
    no_browser: bool = False,
    manual: bool = False,
    timeout_s: int = 300,
    env: Optional[Mapping[str, str]] = None,
    browser_open=None,
    input_fn=None,
    transport=None,
) -> Dict[str, Any]:
    """Run interactive OAuth2 authorization for ``plugin_id`` and persist tokens atomically (0600)."""
    from omnikit.plugins.oauth2 import run_interactive_oauth2_flow

    kwargs: Dict[str, Any] = {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "scopes": scopes,
        "token_file": token_file,
        "no_browser": no_browser,
        "manual": manual,
        "timeout_s": timeout_s,
        "transport": transport,
    }
    if browser_open is not None:
        kwargs["browser_open"] = browser_open
    if input_fn is not None:
        kwargs["input_fn"] = input_fn
    return run_interactive_oauth2_flow(plugin_id, _env_map(env), **kwargs)


def _synced_elsewhere(row: Optional[Mapping[str, Any]]) -> bool:
    """True when another process holds this plugin's credentials and has synced it.

    The sync job and the bridge are separate processes. Only the sync job loads ``plugins.env``, so
    "no credentials here" says nothing about a plugin that job is syncing. A sync that itself found
    no credentials records ``not_configured`` and does not count.
    """
    return bool(row and row.get("last_sync_at") and row.get("last_sync_status") in ("ok", "failed"))


def _health_from_sync(row: Mapping[str, Any]):
    """The health a plugin's last sync proves, for a process that cannot check it live."""
    sdk = _sdk()
    synced = sdk.ensure_utc(row["last_sync_at"])
    if row["last_sync_status"] == "failed":
        stored = row.get("last_health_status")
        status = stored if stored in sdk.HEALTH_STATUSES and stored != "ok" else "error"
        if sdk.is_unconfigured_health(status):
            status = "error"
        return sdk.HealthResult(
            ok=False, status=status, checked_at=synced,
            detail=str(row.get("last_sync_error") or "the last sync failed")[:500],
        )
    if datetime.now(timezone.utc) - synced > SYNC_FRESH_FOR:
        return sdk.HealthResult(
            ok=False, status="error", checked_at=synced,
            detail=f"no sync since {sdk.format_utc(synced)}; check the sync job",
        )
    return sdk.HealthResult(ok=True, status="ok", checked_at=synced, detail="sync succeeded")


def _stored_health(plugin_id: str, row: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Map a ``plugin_configs`` row onto the health snapshot shape. No I/O."""
    status = row.get("last_health_status") if row else None
    detail = row.get("last_health_detail") if row else None
    checked = row.get("last_health_at") if row else None
    if not status:
        return {
            "plugin_id": plugin_id,
            "ok": False,
            "status": "unchecked",
            "detail": "No health check has been recorded",
            "checked_at": None,
        }
    sdk = _sdk()
    return {
        "plugin_id": plugin_id,
        "ok": status == "ok",
        "status": status,
        "detail": detail,
        "checked_at": sdk.format_utc(sdk.ensure_utc(checked)) if checked else None,
    }


def read_plugin_health(
    plugin_id: str,
    owner_id: int = 1,
    *,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Return the stored health snapshot for one plugin.

    Reads ``public.plugin_configs`` only. Does not call ``health_check`` or ``pull``,
    and does not insert or update a row. A plugin that has never been checked comes
    back with ``status`` ``unchecked`` and ``checked_at`` null. A live check that
    persists a snapshot is ``check_plugin_health``.
    """
    conn = _db(database)
    pid = (plugin_id or "").strip()
    if not pid:
        raise ValueError("plugin_id must be a non-empty string")
    try:
        manifest_id = _resolve_plugin(pid).manifest().id
    except LookupError:
        saved = _load_row(conn, owner_id, pid)
        if saved is None:
            raise
        return _stored_health(saved["plugin_id"], saved)
    return _stored_health(manifest_id, _load_row(conn, owner_id, manifest_id))


def enable_unconfigured_skip_logging() -> None:
    """Send the one-time ``skipped: not configured`` info line to stdout."""
    _sdk().enable_unconfigured_skip_logging()


def _skip_unconfigured(
    conn: Database,
    *,
    owner_id: int,
    plugin_id: str,
    existing: Optional[Mapping[str, Any]],
    health_res: Any,
    sync_run_id: Optional[int],
    dry_run: bool,
) -> Dict[str, Any]:
    """Record a plugin with no credentials as not configured, not as a failed sync.

    The info line is emitted only the first time (and on an explicit dry run).
    A later scheduled tick stays quiet and still returns ok so the job can exit 0.
    """
    sdk = _sdk()
    already = bool(existing and existing.get("last_sync_status") == sdk.NOT_CONFIGURED_STATUS)
    detail = health_res.detail or sdk.NOT_CONFIGURED_REASON
    if not dry_run:
        if sync_run_id is not None:
            # The run was opened before pull. Drop it: the status check only
            # allows running/ok/failed, and a not-configured skip is neither ok data
            # nor a failure.
            conn.query(
                "DELETE FROM public.plugin_sync_runs WHERE id = %s AND status = 'running'",
                (int(sync_run_id),),
            )
        conn.query(
            "UPDATE public.plugin_configs SET "
            "  last_sync_status = %s, last_sync_error = NULL, "
            "  last_health_status = %s, last_health_detail = %s, last_health_at = %s, "
            "  updated_at = NOW() "
            "WHERE owner_id = %s AND plugin_id = %s",
            (
                sdk.NOT_CONFIGURED_STATUS,
                sdk.NOT_CONFIGURED_STATUS,
                detail,
                health_res.checked_at,
                int(owner_id),
                plugin_id,
            ),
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
        "records_pulled": 0,
        "records_upserted": 0,
        "announce": announce,
    }


def check_plugin_health(
    plugin_id: str,
    owner_id: int = 1,
    *,
    env: Optional[Mapping[str, str]] = None,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Run ``plugin.health_check()`` and persist the non-secret snapshot in ``public.plugin_configs``.

    The bridge usually has no plugin credentials. When this process cannot check a plugin that the
    sync job is running, the answer comes from the last sync instead of a false ``auth_missing``.
    """
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    existing = _load_row(conn, owner_id, manifest.id)
    cfg = _build_sdk_config(plugin, existing)
    result = plugin.health_check(cfg, _env_map(env))
    if _sdk().is_unconfigured_health(result.status) and _synced_elsewhere(existing):
        result = _health_from_sync(existing)

    if existing is None:
        _upsert_row(
            conn,
            owner_id=owner_id,
            plugin_id=manifest.id,
            enabled=False,
            managed_by="atma",
            dokim_registered=False,
            atma_compat=manifest.atma_compat.to_dict(),
            streams=list(manifest.default_streams()),
            poll_schedule=manifest.default_schedule,
            options={},
            cursor={},
        )
    conn.query(
        "UPDATE public.plugin_configs SET "
        "  last_health_status = %s, last_health_detail = %s, last_health_at = %s, updated_at = NOW() "
        "WHERE owner_id = %s AND plugin_id = %s",
        (result.status, result.detail, result.checked_at, int(owner_id), manifest.id),
    )
    return {"plugin_id": manifest.id, **result.to_dict()}


def report_plugin_health(
    plugin_id: str,
    *,
    status: str,
    detail: Optional[str] = None,
    checked_at: Optional[Any] = None,
    owner_id: int = 1,
    managed_by: str = "omni",
    sync_status: Optional[str] = None,
    streams: Optional[Sequence[str]] = None,
    poll_schedule: Optional[str] = None,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Persist a propagated plugin health snapshot (e.g. from Omni Core) into ``public.plugin_configs``.

    ``sync_status`` (``ok`` or ``failed``) says that the sender polls this plugin itself. The row then
    shows it as enabled and managed by the sender, with the sender's streams and schedule, even when
    its records never come to Atma. A plugin that Atma is polling keeps its own settings.
    """
    if sync_status is not None and sync_status not in ("ok", "failed"):
        raise ValueError("sync_status must be 'ok' or 'failed'")
    sdk = _sdk()
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    clean_status = (status or "").strip()
    if not clean_status:
        raise ValueError("status must be a non-empty string")
    eff_managed_by = _validate_managed_by(managed_by)
    ts = sdk.ensure_utc(checked_at) if checked_at else datetime.now(timezone.utc)

    existing = _load_row(conn, owner_id, manifest.id)
    if existing is None:
        _upsert_row(
            conn,
            owner_id=owner_id,
            plugin_id=manifest.id,
            enabled=False,
            managed_by=eff_managed_by,
            dokim_registered=bool(manifest.atma_compat.compatible),
            atma_compat=manifest.atma_compat.to_dict(),
            streams=list(manifest.default_streams()),
            poll_schedule=manifest.default_schedule,
            options={},
            cursor={},
        )
    conn.query(
        "UPDATE public.plugin_configs SET "
        "  last_health_status = %s, last_health_detail = %s, last_health_at = %s, updated_at = NOW() "
        "WHERE owner_id = %s AND plugin_id = %s",
        (clean_status, detail, ts, int(owner_id), manifest.id),
    )
    atma_polls = bool(existing and existing["enabled"] and existing["managed_by"] == "atma")
    if sync_status is not None and not (atma_polls and eff_managed_by == "omni"):
        conn.query(
            "UPDATE public.plugin_configs SET enabled = TRUE, managed_by = %s, "
            "  streams = COALESCE(%s, streams), poll_schedule = COALESCE(%s, poll_schedule), "
            "  last_sync_status = %s, last_sync_at = %s, last_sync_error = %s "
            "WHERE owner_id = %s AND plugin_id = %s",
            (
                eff_managed_by,
                list(streams) if streams else None,
                poll_schedule or None,
                sync_status,
                ts,
                None if sync_status == "ok" else detail,
                int(owner_id),
                manifest.id,
            ),
        )
    return {
        "ok": clean_status == "ok",
        "plugin_id": manifest.id,
        "status": clean_status,
        "detail": detail,
        "checked_at": sdk.format_utc(ts),
    }


def sync_plugin(
    plugin_id: str,
    owner_id: int = 1,
    *,
    since: Optional[Any] = None,
    force: bool = False,
    dry_run: bool = False,
    run_dokim: bool = False,
    env: Optional[Mapping[str, str]] = None,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Pull records from ``plugin_id`` in standalone Atma mode and upsert into ``public.plugin_records``.

    Skips Omni-managed plugins (``managed_by == 'omni'``) unless ``force=True``.
    A plugin whose health is ``auth_missing`` (no credentials / not connected) is
    skipped as ``not_configured`` and does not count as a failure. A pull that
    errors when credentials are present still fails.
    Wraps ``plugin.pull()`` in ``try/except`` so ``public.plugin_sync_runs`` never stays ``running``.
    Preserves existing ``cursor`` when a poll returns 0 records.
    """
    sdk = _sdk()
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    existing = _load_row(conn, owner_id, manifest.id)

    if existing is not None and existing["managed_by"] == "omni" and not force:
        return {
            "ok": True,
            "skipped": True,
            "plugin_id": manifest.id,
            "managed_by": "omni",
            "reason": "plugin is managed by omni (pass force=True to override)",
            "records_pulled": 0,
            "records_upserted": 0,
        }

    since_dt: Optional[datetime] = sdk.ensure_utc(since) if since is not None else None
    cfg = _build_sdk_config(plugin, existing)
    prior_cursor = dict(cfg.cursor)

    if existing is None and not dry_run:
        existing = _upsert_row(
            conn,
            owner_id=owner_id,
            plugin_id=manifest.id,
            enabled=False,
            managed_by="atma",
            dokim_registered=bool(manifest.atma_compat.compatible),
            atma_compat=manifest.atma_compat.to_dict(),
            streams=list(cfg.streams),
            poll_schedule=cfg.poll_schedule,
            options=cfg.options,
            cursor=prior_cursor,
        )

    managed_by = existing["managed_by"] if existing else "atma"
    sync_run_id: Optional[int] = None if dry_run else _start_sync_run(conn, owner_id, manifest.id, managed_by)

    try:
        pull_res = plugin.pull(cfg, _env_map(env), since=since_dt, cursor=prior_cursor)
    except Exception as exc:  # noqa: BLE001
        pull_res = sdk.SyncResult(
            plugin_id=manifest.id,
            ok=False,
            errors=[f"plugin pull raised {type(exc).__name__}: {exc}"],
        )

    if not pull_res.ok:
        err_msg = "; ".join(pull_res.errors) or "plugin pull failed"
        health_res = plugin.health_check(cfg, _env_map(env))
        if _sdk().is_unconfigured_health(health_res.status):
            return _skip_unconfigured(
                conn,
                owner_id=owner_id,
                plugin_id=manifest.id,
                existing=existing,
                health_res=health_res,
                sync_run_id=sync_run_id,
                dry_run=dry_run,
            )
        health_status = health_res.status if not health_res.ok else "degraded"
        health_detail = health_res.detail if not health_res.ok else err_msg
        if sync_run_id is not None:
            _finish_sync_run(conn, sync_run_id, status="failed", error=err_msg)
            conn.query(
                "UPDATE public.plugin_configs SET "
                "  last_sync_status = 'failed', last_sync_at = NOW(), last_sync_error = %s, "
                "  last_health_status = %s, last_health_detail = %s, last_health_at = %s, "
                "  updated_at = NOW() "
                "WHERE owner_id = %s AND plugin_id = %s",
                (err_msg, health_status, health_detail, health_res.checked_at, int(owner_id), manifest.id),
            )
        return {
            "ok": False,
            "plugin_id": manifest.id,
            "sync_run_id": sync_run_id,
            "records_pulled": 0,
            "records_upserted": 0,
            "errors": list(pull_res.errors),
            "health_status": health_status,
        }

    try:
        records_to_write = sdk.apply_hooks(
            manifest.id,
            pull_res.records,
            cfg,
            _env_map(env),
            since=since_dt,
            cursor=prior_cursor,
        )
    except Exception as exc:  # noqa: BLE001
        err_msg = f"extension hook failed: {exc}"
        if sync_run_id is not None:
            _finish_sync_run(conn, sync_run_id, status="failed", error=err_msg)
            conn.query(
                "UPDATE public.plugin_configs SET "
                "  last_sync_status = 'failed', last_sync_at = NOW(), last_sync_error = %s, updated_at = NOW() "
                "WHERE owner_id = %s AND plugin_id = %s",
                (err_msg, int(owner_id), manifest.id),
            )
        return {
            "ok": False,
            "plugin_id": manifest.id,
            "sync_run_id": sync_run_id,
            "records_pulled": 0,
            "records_upserted": 0,
            "errors": [err_msg],
        }

    # Preserve prior cursor on empty poll so in-progress workouts/delayed exports are never skipped.
    next_cursor = dict(pull_res.next_cursor or {})
    if not records_to_write:
        if "last_sync_at" in prior_cursor:
            next_cursor["last_sync_at"] = prior_cursor["last_sync_at"]
        else:
            next_cursor.pop("last_sync_at", None)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "plugin_id": manifest.id,
            "records_pulled": len(records_to_write),
            "counts": dict(pull_res.counts),
            "next_cursor": next_cursor,
        }

    try:
        inserted, updated, skipped = _upsert_records(conn, owner_id, records_to_write, sync_version=sync_run_id)
    except Exception as exc:  # noqa: BLE001
        err_msg = f"record upsert failed: {exc}"
        _finish_sync_run(
            conn,
            sync_run_id,
            status="failed",
            records_pulled=len(records_to_write),
            error=err_msg,
        )
        conn.query(
            "UPDATE public.plugin_configs SET "
            "  last_sync_status = 'failed', last_sync_at = NOW(), last_sync_error = %s, updated_at = NOW() "
            "WHERE owner_id = %s AND plugin_id = %s",
            (err_msg, int(owner_id), manifest.id),
        )
        raise

    upserted = inserted + updated
    _finish_sync_run(
        conn,
        sync_run_id,
        status="ok",
        records_pulled=len(records_to_write),
        records_upserted=upserted,
    )
    conn.query(
        "UPDATE public.plugin_configs SET "
        "  cursor = %s::jsonb, cursor_version = %s, last_sync_status = 'ok', last_sync_at = NOW(), "
        "  last_sync_error = NULL, last_health_status = 'ok', last_health_detail = 'sync succeeded', "
        "  last_health_at = NOW(), updated_at = NOW() "
        "WHERE owner_id = %s AND plugin_id = %s AND %s > cursor_version",
        (json.dumps(next_cursor, sort_keys=True), int(sync_run_id), int(owner_id), manifest.id, int(sync_run_id)),
    )
    out = {
        "ok": True,
        "plugin_id": manifest.id,
        "sync_run_id": sync_run_id,
        "records_pulled": len(pull_res.records),
        "records_upserted": upserted,
        "records_inserted": inserted,
        "records_updated": updated,
        "records_skipped": skipped,
        "counts": dict(pull_res.counts),
        "next_cursor": next_cursor,
    }
    if run_dokim and manifest.atma_compat.compatible:
        from utils import dokim_runner

        out["dokim"] = dokim_runner.run_dokim_checks(
            conn,
            owner_id=owner_id,
            provider_id=manifest.id,
            force_due=True,
        )
    return out


def sync_all_plugins(
    owner_id: int = 1,
    *,
    since: Optional[Any] = None,
    force: bool = False,
    dry_run: bool = False,
    run_dokim: bool = False,
    env: Optional[Mapping[str, str]] = None,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    """Sync all enabled plugins for ``owner_id`` (skipping ``managed_by='omni'`` unless ``force=True``).

    Local providers (``atma_compat.local``, such as level exams) have nothing to sync.
    """
    conn = _db(database)
    rows = conn.query(
        "SELECT plugin_id FROM public.plugin_configs "
        "WHERE owner_id = %s AND enabled = TRUE "
        "AND NOT coalesce((atma_compat->>'local')::boolean, FALSE) ORDER BY plugin_id",
        (int(owner_id),),
    )
    return [
        sync_plugin(
            r["plugin_id"],
            owner_id=owner_id,
            since=since,
            force=force,
            dry_run=dry_run,
            run_dokim=run_dokim,
            env=env,
            database=conn,
        )
        for r in rows
    ]


def ingest_plugin_records(
    plugin_id: str,
    jsonl_text: str,
    owner_id: int = 1,
    *,
    managed_by: str = "omni",
    run_dokim: bool = False,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Ingest canonical JSONL ``PluginRecord`` lines (e.g. piped from ``omni plugin sync``).

    Upserts records into ``public.plugin_records``, records a ``public.plugin_sync_runs`` row,
    and updates ``public.plugin_configs`` with ``managed_by``, ``dokim_registered``,
    ``atma_compat``, and ``last_sync_*``.
    """
    sdk = _sdk()
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    eff_managed_by = _validate_managed_by(managed_by)

    records = sdk.records_from_jsonl(jsonl_text or "")
    mismatched = sorted({r.plugin_id for r in records if r.plugin_id != manifest.id})
    if mismatched:
        raise ValueError(
            f"JSONL contains records for {mismatched}, expected provider {manifest.id!r}"
        )

    existing = _load_row(conn, owner_id, manifest.id)
    _upsert_row(
        conn,
        owner_id=owner_id,
        plugin_id=manifest.id,
        enabled=True,
        managed_by=eff_managed_by,
        dokim_registered=bool(manifest.atma_compat.compatible),
        atma_compat=manifest.atma_compat.to_dict(),
        streams=list((existing.get("streams") if existing else None) or manifest.default_streams()),
        poll_schedule=(existing.get("poll_schedule") if existing else None) or manifest.default_schedule,
        options=dict(existing.get("options") or {}) if existing else {},
        cursor=dict(existing.get("cursor") or {}) if existing else {},
    )

    run_id = _start_sync_run(conn, owner_id, manifest.id, eff_managed_by)
    try:
        inserted, updated, skipped = _upsert_records(conn, owner_id, records)
    except Exception as exc:  # noqa: BLE001
        err_msg = f"ingest failed: {exc}"
        _finish_sync_run(conn, run_id, status="failed", records_pulled=len(records), error=err_msg)
        conn.query(
            "UPDATE public.plugin_configs SET "
            "  last_sync_status = 'failed', last_sync_at = NOW(), last_sync_error = %s, updated_at = NOW() "
            "WHERE owner_id = %s AND plugin_id = %s",
            (err_msg, int(owner_id), manifest.id),
        )
        raise

    upserted = inserted + updated
    _finish_sync_run(
        conn,
        run_id,
        status="ok",
        records_pulled=len(records),
        records_upserted=upserted,
    )
    conn.query(
        "UPDATE public.plugin_configs SET "
        "  last_sync_status = 'ok', last_sync_at = NOW(), last_sync_error = NULL, "
        "  last_health_status = 'ok', last_health_detail = 'sync succeeded', last_health_at = NOW(), "
        "  updated_at = NOW() "
        "WHERE owner_id = %s AND plugin_id = %s",
        (int(owner_id), manifest.id),
    )
    out = {
        "ok": True,
        "plugin_id": manifest.id,
        "managed_by": eff_managed_by,
        "sync_run_id": run_id,
        "records_pulled": len(records),
        "records_upserted": upserted,
        "records_inserted": inserted,
        "records_updated": updated,
        "records_skipped": skipped,
    }
    if run_dokim and manifest.atma_compat.compatible:
        from utils import dokim_runner

        out["dokim"] = dokim_runner.run_dokim_checks(
            conn,
            owner_id=owner_id,
            provider_id=manifest.id,
            force_due=True,
        )
    return out


def export_plugins_json(
    owner_id: int = 1,
    *,
    plugin_id: Optional[str] = None,
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Export configs & canonical records in the exact JSON contract expected by ``omni plugin migrate-from-atma``."""
    sdk = _sdk()
    conn = _db(database)

    cfg_params: List[Any] = [int(owner_id)]
    cfg_where = "WHERE owner_id = %s"
    if plugin_id:
        cfg_where += " AND plugin_id = %s"
        cfg_params.append(plugin_id.strip())

    cfg_rows = conn.query(
        "SELECT plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams, "
        "poll_schedule, options, cursor, last_health_status, last_health_detail, last_health_at, "
        "last_sync_status, last_sync_at "
        f"FROM public.plugin_configs {cfg_where} ORDER BY plugin_id",
        cfg_params,
    )
    from . import dokim_signals

    configs: List[Dict[str, Any]] = []
    for row in cfg_rows:
        health_status = row["last_health_status"]
        health_state = dokim_signals.classify_health_state(health_status)
        configs.append({
            "plugin_id": row["plugin_id"],
            "enabled": bool(row["enabled"]),
            "managed_by": row["managed_by"],
            "dokim_registered": bool(row["dokim_registered"]),
            "atma_compat": dict(row.get("atma_compat") or {}),
            "streams": list(row.get("streams") or []),
            "poll_schedule": row.get("poll_schedule"),
            "options": dict(row.get("options") or {}),
            "cursor": dict(row.get("cursor") or {}),
            "last_health_ok": (health_status == "ok") if health_status is not None else None,
            "last_health_status": health_status,
            "health_state": health_state,
            "last_health_detail": row.get("last_health_detail"),
            "last_health_at": sdk.format_utc(sdk.ensure_utc(row["last_health_at"])) if row.get("last_health_at") else None,
            "last_sync_status": row.get("last_sync_status"),
            "last_sync_at": sdk.format_utc(sdk.ensure_utc(row["last_sync_at"])) if row.get("last_sync_at") else None,
        })

    rec_rows = conn.query(
        "SELECT plugin_id, stream, external_id, record_type, observed_at, ended_at, "
        "normalized, raw, content_hash "
        f"FROM public.plugin_records {cfg_where} ORDER BY plugin_id, observed_at ASC, id ASC",
        cfg_params,
    )
    records: List[Dict[str, Any]] = []
    for row in rec_rows:
        records.append({
            "plugin_id": row["plugin_id"],
            "stream": row["stream"],
            "external_id": row["external_id"],
            "record_type": row["record_type"],
            "observed_at": sdk.format_utc(sdk.ensure_utc(row["observed_at"])),
            "ended_at": sdk.format_utc(sdk.ensure_utc(row["ended_at"])) if row.get("ended_at") else None,
            "normalized": dict(row.get("normalized") or {}),
            "raw": dict(row.get("raw") or {}),
            "content_hash": row["content_hash"],
        })

    return {"configs": configs, "records": records}


def handoff_plugin(
    plugin_id: str,
    owner_id: int = 1,
    *,
    managed_by: str = "omni",
    database: Optional[Database] = None,
) -> Dict[str, Any]:
    """Transfer polling ownership of ``plugin_id`` (e.g. ``managed_by='omni'``) cleanly."""
    conn = _db(database)
    plugin = _resolve_plugin(plugin_id)
    manifest = plugin.manifest()
    eff_managed_by = _validate_managed_by(managed_by)
    existing = _load_row(conn, owner_id, manifest.id)

    return _upsert_row(
        conn,
        owner_id=owner_id,
        plugin_id=manifest.id,
        enabled=bool(existing["enabled"]) if existing else True,
        managed_by=eff_managed_by,
        dokim_registered=bool(existing["dokim_registered"]) if existing else bool(manifest.atma_compat.compatible),
        atma_compat=manifest.atma_compat.to_dict(),
        streams=list((existing.get("streams") if existing else None) or manifest.default_streams()),
        poll_schedule=(existing.get("poll_schedule") if existing else None) or manifest.default_schedule,
        options=dict(existing.get("options") or {}) if existing else {},
        cursor=dict(existing.get("cursor") or {}) if existing else {},
    )


def list_plugin_records(
    plugin_id: str,
    owner_id: int = 1,
    *,
    record_type: Optional[str] = None,
    stream: Optional[str] = None,
    since: Optional[Any] = None,
    limit: int = 50,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    """List normalized plugin records for ``owner_id`` and ``plugin_id``, newest first.

    ``stream`` matches the provider stream name (for example ``cycles`` or ``workouts``),
    which is not the same column as ``record_type``.
    """
    sdk = _sdk()
    conn = _db(database)
    pid = (plugin_id or "").strip()
    if not pid:
        raise ValueError("plugin_id must be a non-empty string")
    if limit < 1 or limit > 200:
        raise ValueError("limit must be between 1 and 200")

    clauses = ["owner_id = %s", "plugin_id = %s"]
    params: List[Any] = [int(owner_id), pid]
    if record_type is not None and record_type.strip():
        clauses.append("record_type = %s")
        params.append(record_type.strip())
    if stream is not None:
        cleaned = str(stream).strip()
        if not cleaned:
            raise ValueError("stream must be a non-empty string")
        clauses.append("stream = %s")
        params.append(cleaned)
    if since is not None:
        clauses.append("observed_at >= %s")
        params.append(sdk.ensure_utc(since))
    params.append(int(limit))

    rows = conn.query(
        "SELECT id, owner_id, plugin_id, stream, external_id, record_type, observed_at, "
        "ended_at, normalized, content_hash, ingested_at "
        f"FROM public.plugin_records WHERE {' AND '.join(clauses)} "
        "ORDER BY observed_at DESC, id DESC LIMIT %s",
        params,
    )
    return rows


def list_sync_runs(
    plugin_id: Optional[str] = None,
    owner_id: int = 1,
    *,
    limit: int = 20,
    database: Optional[Database] = None,
) -> List[Dict[str, Any]]:
    conn = _db(database)
    if plugin_id:
        return conn.query(
            "SELECT id, owner_id, plugin_id, managed_by, started_at, ended_at, status, "
            "records_pulled, records_upserted, error "
            "FROM public.plugin_sync_runs WHERE owner_id = %s AND plugin_id = %s "
            "ORDER BY started_at DESC, id DESC LIMIT %s",
            (int(owner_id), plugin_id.strip(), int(limit)),
        )
    return conn.query(
        "SELECT id, owner_id, plugin_id, managed_by, started_at, ended_at, status, "
        "records_pulled, records_upserted, error "
        "FROM public.plugin_sync_runs WHERE owner_id = %s "
        "ORDER BY started_at DESC, id DESC LIMIT %s",
        (int(owner_id), int(limit)),
    )


def get_plugin_data_contract(plugin_id: str) -> Dict[str, Any]:
    """Return the declarative data contract and registered hooks for ``plugin_id``."""
    sdk = _sdk()
    pid = (plugin_id or "").strip()
    if not pid:
        raise ValueError("plugin_id must be a non-empty string")
    try:
        contract = sdk.get_data_contract(pid)
    except KeyError as exc:
        raise LookupError(str(exc)) from exc
    return {
        **contract.to_dict(),
        "hooks": sdk.list_hooks(pid).get(pid, {"pull": [], "transform": []}),
    }


def list_plugin_data_contracts() -> List[Dict[str, Any]]:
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

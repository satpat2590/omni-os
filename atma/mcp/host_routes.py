"""Unified Omni Host Gateway REST endpoints under ``/api/host/*``.

Evolves the Atma bridge so remote Web and Desktop clients connect to one URL
with one owner sign-in and manage both Atma (``/api/*``) and Omni Core
(``/api/host/*``) plus discover installed domains such as Raga.

All Core and Raga integrations degrade gracefully when ``OMNI_DATABASE_URL``,
``RAGA_DATABASE_URL``, ``core/registry.yaml``, or local state files are unset
or unreachable. No secrets or raw API keys are ever returned or logged.
"""
from __future__ import annotations

import io
import json
import os
import platform as stdlib_platform
import re
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Mapping

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[2]
# The oldest desktop app this bridge's API still serves. Desktop builds carry VERSION (scripts/version_sync.py);
# builds before 0.0.12 were all labelled 0.1.0 and are not compared reliably.
MIN_DESKTOP_VERSION = "0.0.12"
HOST_API_VERSION = 1

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_JOB_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

_KNOWN_DOMAIN_META: dict[str, dict[str, Any]] = {
    "atma": {
        "name": "Atma",
        "description": "Personal growth, Soul Tree, Dharma, and habit verification",
        "builtin": True,
        "has_web_view": True,
        "desktop_bundle_id": None,
    },
    "raga": {
        "name": "Raga",
        "description": "Music studio, listening telemetry, and audio library",
        "builtin": False,
        "has_web_view": True,
        "desktop_bundle_id": "org.omnios.raga",
    },
    "bhasa": {
        "name": "Bhasa",
        "description": "Language and linguistics learning studio, FSRS drills, and diagnostics",
        "builtin": False,
        "has_web_view": True,
        "desktop_bundle_id": "org.omnios.bhasa",
        "app_url": "/domains/bhasa/",
    },
}

ClassifierMode = Literal["static", "local", "hybrid", "api"]


class HostLedgerQuery(BaseModel):
    """Query parameters for ``GET /api/host/ledger``."""

    model_config = ConfigDict(extra="forbid")
    limit: Annotated[int, Field(ge=1, le=100)] = 50


class HostDomainCreate(BaseModel):
    """Body of ``POST /api/host/domains``."""

    model_config = ConfigDict(extra="forbid")
    slug: Annotated[str, Field(min_length=1, max_length=40)]
    name: Annotated[str, Field(max_length=120)] | None = None
    path: Annotated[str, Field(max_length=500)] | None = None
    description: Annotated[str, Field(max_length=500)] | None = None


class HostClassifierUpdate(BaseModel):
    """Body of ``PATCH /api/host/classifier`` (settings plus optional write-only API key)."""

    model_config = ConfigDict(extra="forbid")
    mode: ClassifierMode | None = None
    provider: Annotated[str, Field(max_length=64)] | None = None
    endpoint: Annotated[str, Field(max_length=500)] | None = None
    model: Annotated[str, Field(max_length=200)] | None = None
    max_calls_per_pass: Annotated[int, Field(ge=1, le=100)] | None = None
    share_growth_context: bool | None = None
    api_key: Annotated[str, Field(max_length=4096)] | None = None
    clear_api_key: bool | None = None


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


HOST_REQUEST_MODELS = (HostDomainCreate, HostClassifierUpdate)

HOST_RESPONSE_SCHEMAS: dict[str, dict[str, Any]] = {
    "HostDomainSummary": {
        "type": "object",
        "required": ["slug", "name", "builtin", "has_web_view", "desktop_bundle_id", "status"],
        "properties": {
            "slug": {"type": "string"},
            "name": {"type": "string"},
            "builtin": {"type": "boolean"},
            "has_web_view": {"type": "boolean"},
            "desktop_bundle_id": _nullable({"type": "string"}),
            "app_url": _nullable({"type": "string"}),
            "app_mounted": {"type": "boolean"},
            "status": {"type": "string"},
        },
        "additionalProperties": True,
    },
    "HostCapabilities": {
        "type": "object",
        "required": [
            "api_version",
            "release",
            "commit",
            "min_desktop_version",
            "host_name",
            "host_platform",
            "capabilities",
            "installed_domains",
        ],
        "properties": {
            "api_version": {"type": "integer"},
            "release": _nullable({"type": "string"}),
            "commit": _nullable({"type": "string"}),
            "min_desktop_version": {"type": "string"},
            "host_name": {"type": "string"},
            "host_platform": {"type": "string"},
            "capabilities": {"type": "array", "items": {"type": "string"}},
            "installed_domains": {"type": "array", "items": _ref("HostDomainSummary")},
        },
        "additionalProperties": True,
    },
    "HostOverview": {
        "type": "object",
        "required": [
            "release",
            "commit",
            "web_build",
            "web_stale",
            "domains_count",
            "jobs_count",
            "plugins_enabled",
            "monthly_spend_usd",
            "recent_failures",
            "database_ok",
            "core_configured",
        ],
        "properties": {
            "release": _nullable({"type": "string"}),
            "commit": _nullable({"type": "string"}),
            "web_build": _nullable({"type": "string"}),
            "web_stale": _nullable({"type": "boolean"}),
            "domains_count": {"type": "integer"},
            "jobs_count": {"type": "integer"},
            "plugins_enabled": {"type": "integer"},
            "monthly_spend_usd": {"type": "number"},
            "recent_failures": {"type": "integer"},
            "database_ok": {"type": "boolean"},
            "core_configured": {"type": "boolean"},
        },
        "additionalProperties": True,
    },
    "HostDomain": {
        "type": "object",
        "required": [
            "slug",
            "name",
            "description",
            "builtin",
            "path",
            "job_count",
            "desktop_bundle_id",
            "status",
        ],
        "properties": {
            "slug": {"type": "string"},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "builtin": {"type": "boolean"},
            "path": {"type": "string"},
            "job_count": {"type": "integer"},
            "desktop_bundle_id": _nullable({"type": "string"}),
            "app_url": _nullable({"type": "string"}),
            "app_mounted": {"type": "boolean"},
            "status": {"type": "string"},
        },
        "additionalProperties": True,
    },
    "HostDomainRemoved": {
        "type": "object",
        "required": ["removed", "slug"],
        "properties": {
            "removed": {"type": "boolean"},
            "slug": {"type": "string"},
        },
    },
    "HostJob": {
        "type": "object",
        "required": [
            "name",
            "domain",
            "harness",
            "schedule",
            "monthly_usd",
            "enabled",
            "last_status",
            "last_run_at",
        ],
        "properties": {
            "name": {"type": "string"},
            "domain": {"type": "string"},
            "harness": {"type": "string"},
            "schedule": _nullable({"type": "string"}),
            "monthly_usd": _nullable({"type": "number"}),
            "enabled": {"type": "boolean"},
            "last_status": _nullable({"type": "string"}),
            "last_run_at": _nullable({"type": "string", "format": "date-time"}),
        },
        "additionalProperties": True,
    },
    "HostJobRunResult": {
        "type": "object",
        "required": ["name", "status"],
        "properties": {
            "name": {"type": "string"},
            "status": {"type": "string"},
            "run_id": _nullable({"type": "integer"}),
            "detail": _nullable({"type": "string"}),
        },
        "additionalProperties": True,
    },
    "HostLedgerEntry": {
        "type": "object",
        "required": [
            "id",
            "job_name",
            "domain",
            "status",
            "started_at",
            "finished_at",
            "duration_ms",
            "cost_usd",
            "summary",
        ],
        "properties": {
            "id": {"type": "integer"},
            "job_name": {"type": "string"},
            "domain": {"type": "string"},
            "status": {"type": "string"},
            "started_at": {"type": "string", "format": "date-time"},
            "finished_at": _nullable({"type": "string", "format": "date-time"}),
            "duration_ms": _nullable({"type": "integer"}),
            "cost_usd": _nullable({"type": "number"}),
            "summary": _nullable({"type": "string"}),
        },
        "additionalProperties": True,
    },
    "HostClassifierConfig": {
        "type": "object",
        "required": [
            "mode",
            "provider",
            "endpoint",
            "model",
            "max_calls_per_pass",
            "share_growth_context",
            "api_key_configured",
        ],
        "properties": {
            "mode": {"type": "string", "enum": ["static", "local", "hybrid", "api"]},
            "provider": {"type": "string"},
            "endpoint": {"type": "string"},
            "model": {"type": "string"},
            "max_calls_per_pass": {"type": "integer", "minimum": 1, "maximum": 100},
            "share_growth_context": {"type": "boolean"},
            "api_key_configured": {"type": "boolean"},
        },
        "additionalProperties": True,
    },
    "RagaRecentPlay": {
        "type": "object",
        "required": ["track_name", "artist_name", "played_at"],
        "properties": {
            "track_name": {"type": "string"},
            "artist_name": {"type": "string"},
            "played_at": {"type": "string", "format": "date-time"},
        },
        "additionalProperties": True,
    },
    "RagaTopArtist": {
        "type": "object",
        "required": ["name", "plays"],
        "properties": {
            "name": {"type": "string"},
            "plays": {"type": "integer"},
        },
        "additionalProperties": True,
    },
    "RagaSummary": {
        "type": "object",
        "required": [
            "available",
            "configured",
            "tracks_count",
            "recent_plays",
            "top_artists",
            "last_synced_at",
            "desktop_bundle_id",
        ],
        "properties": {
            "available": {"type": "boolean"},
            "configured": {"type": "boolean"},
            "tracks_count": {"type": "integer"},
            "recent_plays": {"type": "array", "items": _ref("RagaRecentPlay")},
            "top_artists": {"type": "array", "items": _ref("RagaTopArtist")},
            "last_synced_at": _nullable({"type": "string", "format": "date-time"}),
            "desktop_bundle_id": {"type": "string"},
        },
        "additionalProperties": True,
    },
    "BhasaSummary": {
        "type": "object",
        "required": [
            "available",
            "configured",
            "packs_count",
            "items_count",
            "due_count",
            "known_count",
            "active_pins_count",
            "sessions_count",
            "packs",
            "exam_readiness_hint",
            "last_session_at",
            "desktop_bundle_id",
            "app_url",
            "app_mounted",
        ],
        "properties": {
            "available": {"type": "boolean"},
            "configured": {"type": "boolean"},
            "packs_count": {"type": "integer"},
            "items_count": {"type": "integer"},
            "due_count": {"type": "integer"},
            "known_count": {"type": "integer"},
            "active_pins_count": {"type": "integer"},
            "sessions_count": {"type": "integer"},
            "packs": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "exam_readiness_hint": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "last_session_at": _nullable({"type": "string", "format": "date-time"}),
            "desktop_bundle_id": {"type": "string"},
            "app_url": _nullable({"type": "string"}),
            "app_mounted": {"type": "boolean"},
        },
        "additionalProperties": True,
    },
}


# ---------------------------------------------------------------- helpers


def _host_display_name(env: Mapping[str, str]) -> str:
    """Return a neutral, configurable host display name (never raw OS/mDNS hostname)."""
    return (env.get("OMNI_HOST_NAME") or "").strip() or "Omni Host"


def _host_platform() -> str:
    system = stdlib_platform.system().strip().lower()
    if system == "darwin":
        return "macos"
    if system in ("windows", "linux"):
        return system
    return system or "unknown"


def _effective_env(request: Request | None = None, env: Mapping[str, str] | None = None) -> dict[str, str]:
    merged = dict(os.environ)
    if request is not None:
        app_env = getattr(getattr(request.app, "state", None), "atma_env", None)
        if isinstance(app_env, Mapping):
            merged.update(app_env)
    if env is not None:
        merged.update(env)
    return merged


def _ensure_import_paths() -> None:
    for path in (ROOT / "core", ROOT / "lib" / "src", ROOT):
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)


def _state_dir(env: Mapping[str, str]) -> Path:
    explicit = (env.get("OMNI_HOST_STATE_DIR") or "").strip()
    return Path(explicit) if explicit else ROOT / ".omni-local"


def _domains_base_dir(env: Mapping[str, str]) -> Path:
    explicit = (env.get("OMNI_HOST_DOMAINS_ROOT") or "").strip()
    return Path(explicit).resolve() if explicit else ROOT.resolve()


def _registry_paths(env: Mapping[str, str]) -> tuple[Path | None, Path]:
    """Return ``(read_path, write_path)`` for the Omni core registry YAML."""
    explicit = (env.get("OMNI_HOST_REGISTRY_PATH") or env.get("OMNI_REGISTRY_PATH") or "").strip()
    if explicit:
        path = Path(explicit)
        return (path if path.is_file() else None), path
    real = ROOT / "core" / "registry.yaml"
    example = ROOT / "core" / "registry.example.yaml"
    if real.is_file():
        return real, real
    if example.is_file():
        return example, real
    return None, real


def _domain_meta_path(env: Mapping[str, str]) -> Path:
    explicit = (env.get("OMNI_HOST_DOMAIN_META_PATH") or "").strip()
    if explicit:
        return Path(explicit)
    reg_explicit = (env.get("OMNI_HOST_REGISTRY_PATH") or env.get("OMNI_REGISTRY_PATH") or "").strip()
    if reg_explicit:
        reg_path = Path(reg_explicit)
        return reg_path.with_name(reg_path.name + ".domains-meta.json")
    return _state_dir(env) / "host-domains.json"


def _classifier_config_path(env: Mapping[str, str]) -> Path:
    explicit = (env.get("OMNI_HOST_CLASSIFIER_CONFIG") or "").strip()
    if explicit:
        return Path(explicit)
    return _state_dir(env) / "classifier.json"


def _atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_domain_meta(env: Mapping[str, str]) -> dict[str, dict[str, str]]:
    path = _domain_meta_path(env)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for slug, item in raw.items():
        if isinstance(slug, str) and isinstance(item, dict):
            out[slug] = {
                "name": str(item.get("name") or ""),
                "description": str(item.get("description") or ""),
            }
    return out


def _save_domain_meta(env: Mapping[str, str], meta: dict[str, dict[str, str]]) -> None:
    _atomic_write_text(_domain_meta_path(env), json.dumps(meta, indent=2, sort_keys=True) + "\n")


def _load_core_registry(env: Mapping[str, str]):
    """Load the core registry via ``omni_core.registry.load``, or return ``(None, {})`` cleanly."""
    read_path, _ = _registry_paths(env)
    if read_path is None or not read_path.is_file():
        return None, {}
    raw_yaml: dict[str, Any] = {}
    try:
        parsed = yaml.safe_load(read_path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            raw_yaml = parsed
    except (OSError, yaml.YAMLError):
        return None, {}
    _ensure_import_paths()
    try:
        from omni_core import registry as core_registry

        return core_registry.load(read_path), raw_yaml
    except Exception:
        return None, raw_yaml


def _load_raw_registry_for_write(env: Mapping[str, str]) -> tuple[dict[str, Any], Path]:
    read_path, write_path = _registry_paths(env)
    raw: dict[str, Any] | None = None
    if read_path is not None and read_path.is_file():
        try:
            parsed = yaml.safe_load(read_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                raw = parsed
        except (OSError, yaml.YAMLError) as exc:
            raise ValueError(f"Core registry is unreadable: {exc}") from None
    if raw is None:
        raw = {
            "version": 1,
            "harnesses": {"script": {"kind": "script"}},
            "domains": {"atma": {"workdir": "atma"}},
            "jobs": {},
        }
    raw.setdefault("version", 1)
    if not isinstance(raw.get("harnesses"), dict) or not raw["harnesses"]:
        raw["harnesses"] = {"script": {"kind": "script"}}
    if not isinstance(raw.get("domains"), dict):
        raw["domains"] = {"atma": {"workdir": "atma"}}
    elif "atma" not in raw["domains"]:
        raw["domains"]["atma"] = {"workdir": "atma"}
    if raw.get("jobs") is None:
        raw["jobs"] = {}
    return raw, write_path


def _validate_and_save_registry(raw: dict[str, Any], write_path: Path) -> None:
    rendered = yaml.safe_dump(raw, sort_keys=False)
    _ensure_import_paths()
    from omni_core import registry as core_registry

    write_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=write_path.parent, prefix=f".{write_path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
        try:
            core_registry.load(Path(tmp_name))
        except Exception as exc:
            raise ValueError(f"Invalid registry update: {exc}") from None
        os.replace(tmp_name, write_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _validate_slug(raw_slug: str) -> str:
    slug = (raw_slug or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ValueError(
            "Domain slug must start with a lowercase letter and contain only lowercase letters, "
            "digits, underscores, or dashes (1-40 chars)."
        )
    return slug


def _validate_domain_path(raw_path: str | None, slug: str, env: Mapping[str, str]) -> str:
    """Validate and normalize a domain path without allowing path traversal or root escape."""
    base = _domains_base_dir(env)
    candidate = slug if raw_path is None or not str(raw_path).strip() else str(raw_path).strip()
    if "\x00" in candidate or "\\" in candidate:
        raise ValueError("Invalid domain path.")
    if candidate.startswith("~"):
        raise ValueError("Domain path must stay within the Omni checkout root.")
    path_obj = Path(candidate)
    if any(part == ".." for part in path_obj.parts):
        raise ValueError("Domain path must not contain '..' traversal segments.")
    resolved = (path_obj if path_obj.is_absolute() else (base / path_obj)).resolve()
    try:
        rel = resolved.relative_to(base)
    except ValueError:
        raise ValueError("Domain path must stay within the Omni checkout root.") from None
    rel_text = rel.as_posix()
    if not rel_text or rel_text == ".":
        raise ValueError("Domain path must point to a subdirectory inside the Omni checkout root.")
    return rel_text


def _ledger_connect(env: Mapping[str, str]):
    dsn = (env.get("OMNI_DATABASE_URL") or "").strip()
    if not dsn:
        return None
    import psycopg2

    try:
        conn = psycopg2.connect(dsn, connect_timeout=5)
        conn.autocommit = True
        return conn
    except Exception:
        return None


def _ledger_last_runs(env: Mapping[str, str]) -> tuple[bool, dict[str, tuple[str, str | None, float | None]]]:
    """Return ``(ledger_ok, {job_name: (status, reason, ended_epoch)})`` cleanly."""
    conn = _ledger_connect(env)
    if conn is None:
        return False, {}
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (job) job, status, reason, "
                "EXTRACT(EPOCH FROM COALESCE(ended_at, started_at))::float8 "
                "FROM core.runs ORDER BY job, started_at DESC, id DESC"
            )
            rows = cur.fetchall()
        return True, {job: (status, reason, ended) for job, status, reason, ended in rows}
    except Exception:
        return False, {}


def _ledger_overview_metrics(env: Mapping[str, str]) -> tuple[bool, float, int]:
    """Return ``(ledger_ok, monthly_spend_usd, recent_failures_24h)`` cleanly."""
    conn = _ledger_connect(env)
    if conn is None:
        return False, 0.0, 0
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(cost_usd), 0)::float8 "
                "FROM core.runs WHERE started_at >= date_trunc('month', now())"
            )
            monthly_spend = float(cur.fetchone()[0] or 0.0)
            cur.execute(
                "SELECT COUNT(*)::int FROM core.runs "
                "WHERE started_at >= now() - interval '24 hours' "
                "AND status IN ('failed', 'timeout')"
            )
            recent_failures = int(cur.fetchone()[0] or 0)
        return True, round(monthly_spend, 6), recent_failures
    except Exception:
        return False, 0.0, 0


def _ledger_entries(env: Mapping[str, str], limit: int) -> list[dict[str, Any]]:
    conn = _ledger_connect(env)
    if conn is None:
        return []
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT id, job, domain, status, started_at, ended_at, "
                "CASE WHEN ended_at IS NOT NULL "
                "     THEN GREATEST(0, (EXTRACT(EPOCH FROM (ended_at - started_at)) * 1000)::bigint) "
                "     ELSE NULL END AS duration_ms, "
                "cost_usd::float8, reason "
                "FROM core.runs "
                "ORDER BY started_at DESC, id DESC "
                "LIMIT %s",
                (int(limit),),
            )
            rows = cur.fetchall()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for run_id, job, domain, status, started_at, ended_at, duration_ms, cost_usd, reason in rows:
        out.append(
            {
                "id": int(run_id),
                "job_name": str(job),
                "domain": str(domain),
                "status": str(status),
                "started_at": _iso(started_at),
                "finished_at": _iso(ended_at),
                "duration_ms": int(duration_ms) if duration_ms is not None else None,
                "cost_usd": float(cost_usd) if cost_usd is not None else None,
                "summary": str(reason) if reason is not None else None,
            }
        )
    return out


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _domain_status(slug: str, workdir_str: str, env: Mapping[str, str]) -> str:
    if slug == "atma":
        return "active"
    if not workdir_str:
        return "unconfigured"
    raw = Path(workdir_str).expanduser()
    resolved = raw if raw.is_absolute() else (_domains_base_dir(env) / raw)
    return "active" if resolved.is_dir() else "configured"


def domain_web_dirs(env: Mapping[str, str] | None = None) -> dict[str, Path]:
    """Return ``{slug: dist_dir}`` for domains shipping a built frontend at ``<domain>/app/dist/``.

    Supports an explicit ``<SLUG_UPPER>_APP_DIR`` env override (e.g. ``BHASA_APP_DIR``).
    Never escapes ``_domains_base_dir(env)`` for relative registry paths.
    """
    eff = env if env is not None else os.environ
    base = _domains_base_dir(eff).resolve()
    candidates: dict[str, Path] = {}

    registry, raw_yaml = _load_core_registry(eff)
    raw_domains = raw_yaml.get("domains") if isinstance(raw_yaml.get("domains"), dict) else {}
    slug_paths: dict[str, str] = {}
    if registry is not None:
        for slug, dom in registry.domains.items():
            if slug != "atma":
                slug_paths[str(slug)] = str(dom.workdir)
    elif raw_domains:
        for slug, entry in raw_domains.items():
            if isinstance(slug, str) and slug != "atma":
                wd = entry.get("workdir") if isinstance(entry, dict) else None
                slug_paths[slug] = str(wd) if wd is not None else slug

    for slug, meta in _KNOWN_DOMAIN_META.items():
        if slug != "atma" and meta.get("app_url") and slug not in slug_paths:
            slug_paths[slug] = str(ROOT / slug)

    for slug, path_str in sorted(slug_paths.items()):
        if not _SLUG_RE.match(slug):
            continue
        env_key = f"{slug.upper().replace('-', '_')}_APP_DIR"
        explicit = (eff.get(env_key) or "").strip()
        if explicit:
            explicit_dir = Path(explicit)
            if (explicit_dir / "index.html").is_file():
                candidates[slug] = explicit_dir
            continue
        raw_path = Path(path_str)
        if raw_path.is_absolute():
            dist_dir = raw_path / "app" / "dist"
        else:
            resolved = (base / raw_path).resolve()
            try:
                resolved.relative_to(base)
            except ValueError:
                continue
            dist_dir = resolved / "app" / "dist"
        if (dist_dir / "index.html").is_file():
            candidates[slug] = dist_dir
    return candidates


def _build_domains(env: Mapping[str, str]) -> list[dict[str, Any]]:
    registry, raw_yaml = _load_core_registry(env)
    meta_store = _load_domain_meta(env)
    raw_domains = raw_yaml.get("domains") if isinstance(raw_yaml.get("domains"), dict) else {}
    mounted_dirs = domain_web_dirs(env)

    job_counts: dict[str, int] = {}
    if registry is not None:
        for job in registry.jobs.values():
            job_counts[job.domain] = job_counts.get(job.domain, 0) + 1

    slugs: list[str] = ["atma"]
    if registry is not None:
        for slug in sorted(registry.domains.keys()):
            if slug != "atma":
                slugs.append(slug)
    elif raw_domains:
        for slug in sorted(raw_domains.keys()):
            if isinstance(slug, str) and slug != "atma":
                slugs.append(slug)

    items: list[dict[str, Any]] = []
    for slug in slugs:
        known = _KNOWN_DOMAIN_META.get(slug, {})
        stored = meta_store.get(slug, {})
        raw_entry = raw_domains.get(slug) if isinstance(raw_domains.get(slug), dict) else {}
        if "workdir" in raw_entry and raw_entry["workdir"] is not None:
            path_str = str(raw_entry["workdir"])
        elif registry is not None and slug in registry.domains:
            path_str = str(registry.domains[slug].workdir)
        else:
            path_str = "atma" if slug == "atma" else slug

        default_name = known.get("name") or slug.replace("-", " ").replace("_", " ").title()
        name = stored.get("name") or default_name
        description = stored.get("description") or known.get("description") or ""
        builtin = bool(known.get("builtin", slug == "atma"))
        desktop_bundle_id = known.get("desktop_bundle_id")
        app_mounted = slug in mounted_dirs
        app_url = f"/domains/{slug}/" if app_mounted else known.get("app_url")
        has_web_view = bool(known.get("has_web_view", False) or app_mounted)
        status = _domain_status(slug, path_str, env)

        items.append(
            {
                "slug": slug,
                "name": name,
                "description": description,
                "builtin": builtin,
                "path": path_str,
                "job_count": int(job_counts.get(slug, 0)),
                "desktop_bundle_id": desktop_bundle_id,
                "app_url": app_url,
                "app_mounted": app_mounted,
                "has_web_view": has_web_view,
                "status": status,
            }
        )
    return items


def _classifier_settings():
    _ensure_import_paths()
    from omnikit import classifier_settings

    return classifier_settings


def _read_classifier_raw(env: Mapping[str, str]) -> dict[str, Any]:
    path = _classifier_config_path(env)
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_classifier_settings(env: Mapping[str, str]) -> dict[str, Any]:
    settings = _classifier_settings()
    path = _classifier_config_path(env)
    raw = _read_classifier_raw(env)
    normalized = settings.normalize(raw)
    if path.is_file() and settings.needs_migration(raw):
        settings.save(path, normalized)
        return settings.load(path, migrate=False)
    return normalized


def _public_classifier_config(raw: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    # scripts/classifier.py passes only the file's key to the provider; environment keys are not a fallback.
    return _classifier_settings().public_host(raw)


def _raga_fallback(*, configured: bool = False) -> dict[str, Any]:
    return {
        "available": False,
        "configured": configured,
        "tracks_count": 0,
        "recent_plays": [],
        "top_artists": [],
        "last_synced_at": None,
        "desktop_bundle_id": "org.omnios.raga",
    }


def _raga_summary(env: Mapping[str, str]) -> dict[str, Any]:
    explicit_raga = (env.get("RAGA_DATABASE_URL") or "").strip()
    omni_dsn = (env.get("OMNI_DATABASE_URL") or "").strip()
    dsn_url = explicit_raga or omni_dsn
    if not dsn_url:
        return _raga_fallback(configured=False)

    import psycopg2

    try:
        conn = psycopg2.connect(dsn_url, connect_timeout=5)
        conn.autocommit = True
    except Exception:
        return _raga_fallback(configured=bool(explicit_raga))

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT to_regclass('raga.plays'), to_regclass('raga.items'), "
                "to_regclass('raga.ingest_runs'), to_regclass('raga.audio')"
            )
            plays_tbl, items_tbl, ingest_tbl, audio_tbl = cur.fetchone()
            if plays_tbl is None or items_tbl is None:
                return _raga_fallback(configured=bool(explicit_raga))

            cur.execute("SELECT COUNT(*)::int FROM raga.items WHERE item_type = 'track'")
            tracks_count = int(cur.fetchone()[0] or 0)
            if tracks_count == 0 and audio_tbl is not None:
                cur.execute("SELECT COUNT(*)::int FROM raga.audio")
                tracks_count = int(cur.fetchone()[0] or 0)

            cur.execute(
                "SELECT COALESCE(i.name, p.item_id) AS track_name, "
                "       COALESCE(array_to_string(i.artist_names, ', '), '') AS artist_name, "
                "       p.played_at "
                "FROM raga.plays p "
                "LEFT JOIN raga.items i "
                "  ON i.provider = p.provider AND i.item_type = p.item_type AND i.item_id = p.item_id "
                "ORDER BY p.played_at DESC "
                "LIMIT 10"
            )
            recent_plays = [
                {
                    "track_name": str(track_name or ""),
                    "artist_name": str(artist_name or ""),
                    "played_at": _iso(played_at),
                }
                for track_name, artist_name, played_at in cur.fetchall()
            ]

            cur.execute(
                "SELECT artist_name, COUNT(*)::int AS plays "
                "FROM raga.plays p "
                "JOIN raga.items i "
                "  ON i.provider = p.provider AND i.item_type = p.item_type AND i.item_id = p.item_id "
                "CROSS JOIN LATERAL unnest(i.artist_names) AS artist_name "
                "WHERE artist_name IS NOT NULL AND artist_name <> '' "
                "GROUP BY artist_name "
                "ORDER BY plays DESC, artist_name ASC "
                "LIMIT 10"
            )
            top_artists = [
                {"name": str(name), "plays": int(plays)}
                for name, plays in cur.fetchall()
            ]

            last_synced_at = None
            if ingest_tbl is not None:
                cur.execute(
                    "SELECT MAX(COALESCE(finished_at, started_at)) "
                    "FROM raga.ingest_runs WHERE ok IS DISTINCT FROM false"
                )
                last_synced_at = cur.fetchone()[0]
            if last_synced_at is None:
                cur.execute("SELECT MAX(played_at) FROM raga.plays")
                last_synced_at = cur.fetchone()[0]

            return {
                "available": True,
                "configured": True,
                "tracks_count": tracks_count,
                "recent_plays": recent_plays,
                "top_artists": top_artists,
                "last_synced_at": _iso(last_synced_at),
                "desktop_bundle_id": "org.omnios.raga",
            }
    except Exception:
        return _raga_fallback(configured=bool(explicit_raga))


def _bhasa_fallback(*, configured: bool = False, app_mounted: bool = False) -> dict[str, Any]:
    return {
        "available": False,
        "configured": configured,
        "packs_count": 0,
        "items_count": 0,
        "due_count": 0,
        "known_count": 0,
        "active_pins_count": 0,
        "sessions_count": 0,
        "packs": [],
        "exam_readiness_hint": [],
        "last_session_at": None,
        "desktop_bundle_id": "org.omnios.bhasa",
        "app_url": "/domains/bhasa/",
        "app_mounted": app_mounted,
    }


def _bhasa_summary(env: Mapping[str, str], *, owner_id: int | str = "default") -> dict[str, Any]:
    mounted = "bhasa" in domain_web_dirs(env)
    explicit_bhasa = (env.get("BHASA_DATABASE_URL") or "").strip()
    omni_dsn = (env.get("OMNI_DATABASE_URL") or "").strip()
    dsn_url = explicit_bhasa or omni_dsn
    if not dsn_url:
        return _bhasa_fallback(configured=False, app_mounted=mounted)

    import psycopg2

    try:
        conn = psycopg2.connect(dsn_url, connect_timeout=5)
    except Exception:
        return _bhasa_fallback(configured=bool(explicit_bhasa), app_mounted=mounted)

    try:
        with closing(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT to_regclass('bhasa.packs'), to_regclass('bhasa.items'), "
                    "to_regclass('bhasa.fsrs_state'), to_regclass('bhasa.sessions'), "
                    "to_regclass('bhasa.focus_pins')"
                )
                packs_tbl, items_tbl, fsrs_tbl, sessions_tbl, pins_tbl = cur.fetchone()
                if packs_tbl is None or items_tbl is None:
                    return _bhasa_fallback(configured=bool(explicit_bhasa), app_mounted=mounted)

                cur.execute(
                    """
                    SELECT p.pack_id, p.locale, p.version, p.title,
                           COUNT(i.item_id)::int AS item_count
                    FROM bhasa.packs p
                    LEFT JOIN bhasa.items i ON i.pack_id = p.pack_id
                    GROUP BY p.pack_id
                    ORDER BY p.pack_id
                    """
                )
                packs_list = [
                    {
                        "pack_id": str(pack_id),
                        "locale": str(locale),
                        "version": str(version),
                        "title": str(title),
                        "item_count": int(item_count),
                    }
                    for pack_id, locale, version, title, item_count in cur.fetchall()
                ]
                cur.execute("SELECT COUNT(*)::int FROM bhasa.items")
                items_count = int(cur.fetchone()[0] or 0)

                sessions_count = 0
                last_session_at = None
                if sessions_tbl is not None:
                    cur.execute(
                        "SELECT COUNT(*)::int, MAX(started_at) FROM bhasa.sessions WHERE owner_id = %s",
                        (str(owner_id),),
                    )
                    sessions_count, last_session_at = cur.fetchone()
                    sessions_count = int(sessions_count or 0)

                active_pins_count = 0
                if pins_tbl is not None:
                    cur.execute(
                        "SELECT COUNT(*)::int FROM bhasa.focus_pins WHERE owner_id = %s AND active",
                        (str(owner_id),),
                    )
                    active_pins_count = int(cur.fetchone()[0] or 0)

                due_count = 0
                known_count = 0
                exam_readiness_hint: list[dict[str, Any]] = []
            conn.rollback()

            if fsrs_tbl is not None:
                root_str = str(ROOT)
                if root_str not in sys.path:
                    sys.path.insert(0, root_str)
                from bhasa.engine import diagnostics

                profile = diagnostics.build_error_profile(conn, owner_id=str(owner_id))
                due_count = int(profile["due_count"])
                known_count = len(profile["known_item_ids"])
                exam_readiness_hint = list(profile["exam_readiness_hint"])

            return {
                "available": True,
                "configured": True,
                "packs_count": len(packs_list),
                "items_count": items_count,
                "due_count": due_count,
                "known_count": known_count,
                "active_pins_count": active_pins_count,
                "sessions_count": sessions_count,
                "packs": packs_list,
                "exam_readiness_hint": exam_readiness_hint,
                "last_session_at": _iso(last_session_at),
                "desktop_bundle_id": "org.omnios.bhasa",
                "app_url": "/domains/bhasa/",
                "app_mounted": mounted,
            }
    except Exception:
        return _bhasa_fallback(configured=bool(explicit_bhasa), app_mounted=mounted)


# ---------------------------------------------------------------- service API functions


def get_host_capabilities(
    credential: str,
    *,
    connections_mod,
    release: str | None,
    bundle_status_fn: Callable[[Mapping[str, str]], Any],
    env: Mapping[str, str],
) -> dict[str, Any]:
    connections_mod.read_identity(credential)
    status = bundle_status_fn(env)
    domains = _build_domains(env)
    registry, _ = _load_core_registry(env)
    ledger_ok, _, _ = _ledger_overview_metrics(env)

    capabilities = [
        "atma",
        "host_overview",
        "host_domains",
        "host_jobs",
        "host_ledger",
        "host_classifier",
        "plugins",
        "web_auth",
    ]
    if registry is not None:
        capabilities.append("core_registry")
    if ledger_ok:
        capabilities.append("core_ledger")
    if any(d["slug"] == "raga" for d in domains):
        capabilities.append("raga")
    if any(d["slug"] == "bhasa" for d in domains):
        capabilities.append("bhasa")

    installed_domains = [
        {
            "slug": d["slug"],
            "name": d["name"],
            "builtin": d["builtin"],
            "has_web_view": d["has_web_view"],
            "desktop_bundle_id": d["desktop_bundle_id"],
            "app_url": d["app_url"],
            "app_mounted": d["app_mounted"],
            "status": d["status"],
        }
        for d in domains
    ]
    min_desktop = (env.get("OMNI_MIN_DESKTOP_VERSION") or MIN_DESKTOP_VERSION).strip() or MIN_DESKTOP_VERSION
    return {
        "api_version": HOST_API_VERSION,
        "release": release,
        "commit": status.commit,
        "min_desktop_version": min_desktop,
        "host_name": _host_display_name(env),
        "host_platform": _host_platform(),
        "capabilities": capabilities,
        "installed_domains": installed_domains,
    }


def get_host_overview(
    credential: str,
    *,
    connections_mod,
    plugins_mod,
    release: str | None,
    bundle_status_fn: Callable[[Mapping[str, str]], Any],
    env: Mapping[str, str],
) -> dict[str, Any]:
    connections_mod.read_identity(credential)
    status = bundle_status_fn(env)
    domains = _build_domains(env)
    registry, _ = _load_core_registry(env)
    jobs_count = len(registry.jobs) if registry is not None else 0

    database_ok = True
    try:
        from utils.db import db

        db.query("SELECT 1")
    except Exception:
        database_ok = False

    enabled_plugin_ids: set[str] = set()
    try:
        for item in plugins_mod.list_plugin_configs(owner_id=connections_mod.owner_id()):
            if item.get("enabled"):
                enabled_plugin_ids.add(str(item.get("plugin_id")))
    except Exception:
        pass

    ledger_ok, monthly_spend_usd, recent_failures = _ledger_overview_metrics(env)
    return {
        "release": release,
        "commit": status.commit,
        "web_build": status.web_build,
        "web_stale": status.web_stale,
        "domains_count": len(domains),
        "jobs_count": jobs_count,
        "plugins_enabled": len(enabled_plugin_ids),
        "monthly_spend_usd": monthly_spend_usd,
        "recent_failures": recent_failures,
        "database_ok": database_ok,
        "core_configured": bool(ledger_ok),
    }


def list_host_domains(credential: str, *, connections_mod, env: Mapping[str, str]) -> list[dict[str, Any]]:
    connections_mod.read_identity(credential)
    return [
        {
            "slug": d["slug"],
            "name": d["name"],
            "description": d["description"],
            "builtin": d["builtin"],
            "path": d["path"],
            "job_count": d["job_count"],
            "desktop_bundle_id": d["desktop_bundle_id"],
            "app_url": d["app_url"],
            "app_mounted": d["app_mounted"],
            "status": d["status"],
        }
        for d in _build_domains(env)
    ]


def create_host_domain(
    credential: str,
    body: HostDomainCreate,
    *,
    require_owner_fn,
    env: Mapping[str, str],
) -> dict[str, Any]:
    require_owner_fn(credential)
    slug = _validate_slug(body.slug)
    if slug == "atma":
        raise ValueError("Built-in domain 'atma' cannot be overwritten.")
    norm_path = _validate_domain_path(body.path, slug, env)

    raw, write_path = _load_raw_registry_for_write(env)
    if slug in raw["domains"]:
        raise HTTPException(status_code=409, detail=f"Domain {slug!r} already exists.")

    raw["domains"][slug] = {"workdir": norm_path}
    _validate_and_save_registry(raw, write_path)

    known = _KNOWN_DOMAIN_META.get(slug, {})
    display_name = (body.name or "").strip() or known.get("name") or slug.replace("-", " ").replace("_", " ").title()
    description = (body.description if body.description is not None else known.get("description") or "").strip()

    meta = _load_domain_meta(env)
    meta[slug] = {"name": display_name, "description": description}
    _save_domain_meta(env, meta)

    return {
        "slug": slug,
        "name": display_name,
        "description": description,
        "builtin": False,
        "path": norm_path,
        "job_count": 0,
        "desktop_bundle_id": known.get("desktop_bundle_id"),
        "status": _domain_status(slug, norm_path, env),
    }


def delete_host_domain(
    credential: str,
    raw_slug: str,
    *,
    require_owner_fn,
    not_found_cls,
    env: Mapping[str, str],
) -> dict[str, Any]:
    require_owner_fn(credential)
    cleaned = (raw_slug or "").strip()
    if cleaned.lower() == "atma":
        raise ValueError("Built-in domain 'atma' cannot be removed.")
    slug = _validate_slug(cleaned)

    raw, write_path = _load_raw_registry_for_write(env)
    if slug not in raw["domains"]:
        raise not_found_cls(f"Unknown domain: {slug}")

    jobs = raw.get("jobs") if isinstance(raw.get("jobs"), dict) else {}
    attached = [job_name for job_name, job in jobs.items() if isinstance(job, dict) and job.get("domain") == slug]
    if attached:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot remove domain {slug!r} while jobs reference it: {', '.join(sorted(attached))}",
        )

    del raw["domains"][slug]
    _validate_and_save_registry(raw, write_path)

    meta = _load_domain_meta(env)
    if slug in meta:
        del meta[slug]
        _save_domain_meta(env, meta)

    return {"removed": True, "slug": slug}


def list_host_jobs(credential: str, *, connections_mod, env: Mapping[str, str]) -> list[dict[str, Any]]:
    connections_mod.read_identity(credential)
    registry, _ = _load_core_registry(env)
    if registry is None:
        return []
    _, last_runs = _ledger_last_runs(env)
    items: list[dict[str, Any]] = []
    for name in sorted(registry.jobs.keys()):
        job = registry.jobs[name]
        schedule = job.schedule
        if isinstance(schedule, (tuple, list)):
            schedule_str: str | None = ", ".join(str(s) for s in schedule)
        elif schedule is not None:
            schedule_str = str(schedule)
        else:
            schedule_str = None
        last_status: str | None = None
        last_run_at: str | None = None
        if name in last_runs:
            st, _reason, ended_epoch = last_runs[name]
            last_status = str(st) if st is not None else None
            if ended_epoch is not None:
                last_run_at = datetime.fromtimestamp(float(ended_epoch), tz=timezone.utc).isoformat()
        items.append(
            {
                "name": job.name,
                "domain": job.domain,
                "harness": job.harness,
                "schedule": schedule_str,
                "monthly_usd": job.monthly_usd,
                "enabled": bool(job.enabled),
                "last_status": last_status,
                "last_run_at": last_run_at,
            }
        )
    return items


def run_host_job(
    credential: str,
    job_name: str,
    *,
    require_owner_fn,
    not_found_cls,
    env: Mapping[str, str],
) -> dict[str, Any]:
    require_owner_fn(credential)
    cleaned = (job_name or "").strip()
    if not _JOB_NAME_RE.fullmatch(cleaned):
        raise ValueError("Invalid job name.")

    registry, _ = _load_core_registry(env)
    if registry is None:
        raise HTTPException(status_code=409, detail="Core registry is unavailable.")
    if cleaned not in registry.jobs:
        raise not_found_cls(f"Unknown job: {cleaned}")

    dsn_url = (env.get("OMNI_DATABASE_URL") or "").strip()
    if not dsn_url:
        raise HTTPException(status_code=409, detail="Core run ledger is unavailable (OMNI_DATABASE_URL is not set).")

    _ensure_import_paths()
    from omni_core import runner as core_runner
    from omni_core.ledger import Ledger, LedgerError

    ledger = Ledger(dsn_url)
    try:
        ledger.ping()
    except LedgerError:
        raise HTTPException(status_code=409, detail="Core run ledger is unavailable.") from None

    state_dir = _state_dir(env) / "core-runs"
    result = core_runner.run(
        registry,
        cleaned,
        ledger,
        state_dir=state_dir,
        out=io.StringIO(),
        err=io.StringIO(),
        enforce_budget=False,  # gateway users keep their own budgets
    )
    payload: dict[str, Any] = {
        "name": cleaned,
        "status": result.status,
    }
    if result.run_id is not None:
        payload["run_id"] = int(result.run_id)
    if result.reason is not None:
        payload["detail"] = str(result.reason)
    return payload


def list_host_ledger(
    credential: str,
    limit: int,
    *,
    connections_mod,
    env: Mapping[str, str],
) -> list[dict[str, Any]]:
    connections_mod.read_identity(credential)
    return _ledger_entries(env, limit)


def get_host_classifier(credential: str, *, connections_mod, env: Mapping[str, str]) -> dict[str, Any]:
    connections_mod.read_identity(credential)
    return _public_classifier_config(_load_classifier_settings(env), env)


def patch_host_classifier(
    credential: str,
    body: HostClassifierUpdate,
    *,
    require_owner_fn,
    env: Mapping[str, str],
) -> dict[str, Any]:
    require_owner_fn(credential)
    if not body.model_fields_set:
        raise ValueError("Supply at least one Odin setting to update.")

    settings = _classifier_settings()
    raw = _read_classifier_raw(env)
    patch = {field: getattr(body, field) for field in body.model_fields_set}
    updated = settings.apply_host_patch(raw, patch)
    path = _classifier_config_path(env)
    settings.save(path, updated)
    return settings.public_host(updated)


def get_raga_domain_summary(credential: str, *, connections_mod, env: Mapping[str, str]) -> dict[str, Any]:
    connections_mod.read_identity(credential)
    return _raga_summary(env)


def get_bhasa_domain_summary(credential: str, *, connections_mod, env: Mapping[str, str]) -> dict[str, Any]:
    connections_mod.read_identity(credential)
    return _bhasa_summary(env, owner_id=connections_mod.owner_id())


# ---------------------------------------------------------------- OpenAPI paths & Starlette routes


def host_openapi_paths(operation_fn, json_fn, body_fn, query_fn) -> dict[str, Any]:
    """OpenAPI 3.1 path definitions for ``/api/host/*``."""
    return {
        "/api/host/capabilities": {
            "get": operation_fn(
                "getHostCapabilities",
                "Host gateway capabilities, release metadata, and installed Omni domains",
                "read",
                json_fn(_ref("HostCapabilities")),
                errors=(),
            ),
        },
        "/api/host/overview": {
            "get": operation_fn(
                "getHostOverview",
                "Host health, build sync, domain/job/plugin counts, spend, and failure summary",
                "read",
                json_fn(_ref("HostOverview")),
                errors=(),
            ),
        },
        "/api/host/domains": {
            "get": operation_fn(
                "listHostDomains",
                "Registered Omni domains on this host (always includes built-in Atma)",
                "read",
                json_fn({"type": "array", "items": _ref("HostDomain")}),
                errors=(),
            ),
            "post": operation_fn(
                "createHostDomain",
                "Register a new custom Omni domain on this host (owner-only)",
                "manage,confirm",
                json_fn(_ref("HostDomain"), "Created"),
                status="201",
                body=body_fn("HostDomainCreate"),
                errors=("400", "409", "422"),
            ),
        },
        "/api/host/domains/raga/summary": {
            "get": operation_fn(
                "getRagaDomainSummary",
                "Read-only listening summary for the Raga music domain (degrades cleanly when unconfigured)",
                "read",
                json_fn(_ref("RagaSummary")),
                errors=(),
            ),
        },
        "/api/host/domains/bhasa/summary": {
            "get": operation_fn(
                "getBhasaDomainSummary",
                "Read-only summary and readiness hints for the Bhasa language domain (degrades cleanly when unconfigured)",
                "read",
                json_fn(_ref("BhasaSummary")),
                errors=(),
            ),
        },
        "/api/host/domains/{slug}": {
            "parameters": [
                {"name": "slug", "in": "path", "required": True, "schema": {"type": "string", "minLength": 1}}
            ],
            "delete": operation_fn(
                "deleteHostDomain",
                "Remove a custom Omni domain from the host registry (owner-only; refuses built-in atma)",
                "manage,confirm",
                json_fn(_ref("HostDomainRemoved")),
                errors=("400", "404", "409"),
            ),
        },
        "/api/host/jobs": {
            "get": operation_fn(
                "listHostJobs",
                "Registered Omni Core jobs with schedule, budget, and latest run status",
                "read",
                json_fn({"type": "array", "items": _ref("HostJob")}),
                errors=(),
            ),
        },
        "/api/host/jobs/{name}/run": {
            "parameters": [
                {"name": "name", "in": "path", "required": True, "schema": {"type": "string", "minLength": 1}}
            ],
            "post": operation_fn(
                "runHostJob",
                "Trigger a manual run of a registered Omni Core job (owner-only)",
                "manage,confirm",
                json_fn(_ref("HostJobRunResult")),
                errors=("400", "404", "409"),
            ),
        },
        "/api/host/ledger": {
            "get": operation_fn(
                "listHostLedger",
                "Recent Omni Core job runs from the run ledger, newest first",
                "read",
                json_fn({"type": "array", "items": _ref("HostLedgerEntry")}),
                params=query_fn(HostLedgerQuery),
                errors=("422",),
            ),
        },
        "/api/host/classifier": {
            "get": operation_fn(
                "getHostClassifier",
                "Non-secret Odin configuration for this host (never returns raw API keys)",
                "read",
                json_fn(_ref("HostClassifierConfig")),
                errors=(),
            ),
            "patch": operation_fn(
                "updateHostClassifier",
                "Update Odin settings for this host and optionally rotate or clear its write-only API key (owner-only)",
                "manage,confirm",
                json_fn(_ref("HostClassifierConfig")),
                body=body_fn("HostClassifierUpdate"),
                errors=("400", "422"),
            ),
        },
    }


def make_host_routes(
    *,
    rest_fn,
    respond_fn,
    credential_fn,
    query_error_fn,
    connections_mod,
    plugins_mod,
    require_owner_fn,
    not_found_cls,
    release: str | None,
    bundle_status_fn,
) -> list:
    """Build Starlette routes for ``/api/host/*`` bound to ``local_server`` helpers."""

    async def rest_host_capabilities(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: get_host_capabilities(
                credential_fn(request),
                connections_mod=connections_mod,
                release=release,
                bundle_status_fn=bundle_status_fn,
                env=env,
            )
        )

    async def rest_host_overview(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: get_host_overview(
                credential_fn(request),
                connections_mod=connections_mod,
                plugins_mod=plugins_mod,
                release=release,
                bundle_status_fn=bundle_status_fn,
                env=env,
            )
        )

    async def rest_host_list_domains(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: list_host_domains(
                credential_fn(request),
                connections_mod=connections_mod,
                env=env,
            )
        )

    def _parse_json_object(raw_bytes: bytes) -> dict[str, Any]:
        try:
            parsed = json.loads(raw_bytes) if raw_bytes else None
        except ValueError:
            raise ValueError("Send a JSON object") from None
        if not isinstance(parsed, dict):
            raise ValueError("Send a JSON object")
        return parsed

    async def rest_host_create_domain(request: Request):
        credential = credential_fn(request)
        env = _effective_env(request)
        raw_bytes = await request.body()

        def run():
            require_owner_fn(credential)
            payload = HostDomainCreate.model_validate(_parse_json_object(raw_bytes))
            return create_host_domain(
                credential,
                payload,
                require_owner_fn=require_owner_fn,
                env=env,
            )

        return await respond_fn(run, status=201)

    async def rest_host_delete_domain(request: Request):
        env = _effective_env(request)
        slug = request.path_params["slug"]
        return await respond_fn(
            lambda: delete_host_domain(
                credential_fn(request),
                slug,
                require_owner_fn=require_owner_fn,
                not_found_cls=not_found_cls,
                env=env,
            )
        )

    async def rest_host_raga_summary(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: get_raga_domain_summary(
                credential_fn(request),
                connections_mod=connections_mod,
                env=env,
            )
        )

    async def rest_host_bhasa_summary(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: get_bhasa_domain_summary(
                credential_fn(request),
                connections_mod=connections_mod,
                env=env,
            )
        )

    async def rest_host_list_jobs(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: list_host_jobs(
                credential_fn(request),
                connections_mod=connections_mod,
                env=env,
            )
        )

    async def rest_host_run_job(request: Request):
        env = _effective_env(request)
        name = request.path_params["name"]
        return await respond_fn(
            lambda: run_host_job(
                credential_fn(request),
                name,
                require_owner_fn=require_owner_fn,
                not_found_cls=not_found_cls,
                env=env,
            )
        )

    async def rest_host_ledger(request: Request):
        try:
            query = HostLedgerQuery.model_validate(dict(request.query_params))
        except ValidationError as exc:
            return query_error_fn(exc)
        env = _effective_env(request)
        return await respond_fn(
            lambda: list_host_ledger(
                credential_fn(request),
                query.limit,
                connections_mod=connections_mod,
                env=env,
            )
        )

    async def rest_host_get_classifier(request: Request):
        env = _effective_env(request)
        return await respond_fn(
            lambda: get_host_classifier(
                credential_fn(request),
                connections_mod=connections_mod,
                env=env,
            )
        )

    async def rest_host_patch_classifier(request: Request):
        credential = credential_fn(request)
        env = _effective_env(request)
        raw_bytes = await request.body()

        def run():
            require_owner_fn(credential)
            payload = HostClassifierUpdate.model_validate(_parse_json_object(raw_bytes))
            return patch_host_classifier(
                credential,
                payload,
                require_owner_fn=require_owner_fn,
                env=env,
            )

        return await respond_fn(run)

    return [
        rest_fn("/api/host/capabilities", rest_host_capabilities, ["GET"]),
        rest_fn("/api/host/overview", rest_host_overview, ["GET"]),
        rest_fn("/api/host/domains", rest_host_list_domains, ["GET"]),
        rest_fn("/api/host/domains", rest_host_create_domain, ["POST"]),
        rest_fn("/api/host/domains/raga/summary", rest_host_raga_summary, ["GET"]),
        rest_fn("/api/host/domains/bhasa/summary", rest_host_bhasa_summary, ["GET"]),
        rest_fn("/api/host/domains/{slug}", rest_host_delete_domain, ["DELETE"]),
        rest_fn("/api/host/jobs", rest_host_list_jobs, ["GET"]),
        rest_fn("/api/host/jobs/{name}/run", rest_host_run_job, ["POST"]),
        rest_fn("/api/host/ledger", rest_host_ledger, ["GET"], HostLedgerQuery),
        rest_fn("/api/host/classifier", rest_host_get_classifier, ["GET"]),
        rest_fn("/api/host/classifier", rest_host_patch_classifier, ["PATCH"]),
    ]

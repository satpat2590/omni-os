"""Read, validate, migrate, and write Omni's ``classifier.json`` settings.

On-disk vocabulary is canonical:

- ``mode``: ``static`` | ``local`` | ``hybrid`` | ``api``
- ``max_calls_per_pass``: integer 1..100
- ``share_growth_context``: bool
- ``endpoint``, ``model``, ``provider``, optional ``key``
- ``daily``, ``currentState``, ``idealState`` (desktop schedule and growth context)

Older files may still use ``offline`` / ``compatible``, ``limit``, and
``shareContext``. Load accepts those aliases and rewrites the file to the
canonical keys so every surface shares one writer.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

CANONICAL_MODES = ("static", "local", "hybrid", "api")
PAID_MODES = ("hybrid", "api")
LEGACY_MODE_TO_CANONICAL = {
    "offline": "local",
    "compatible": "hybrid",
    "static": "static",
    "local": "local",
    "hybrid": "hybrid",
    "api": "api",
}
# daily.run hashes the mode string into the classification policy. Keep the
# historical runtime names so a migrated file does not revisit every task.
CANONICAL_TO_RUNTIME_MODE = {
    "static": "static",
    "local": "offline",
    "hybrid": "compatible",
    "api": "api",
}
LEGACY_KEYS = ("limit", "shareContext")

DEFAULTS: dict[str, Any] = {
    "mode": "local",
    "endpoint": "https://openrouter.ai/api/v1",
    "model": "",
    "max_calls_per_pass": 10,
    "daily": True,
    "currentState": "",
    "idealState": "",
    "share_growth_context": False,
}

HOST_DEFAULTS: dict[str, Any] = {
    "mode": "local",
    "provider": "local",
    "endpoint": "https://openrouter.ai/api/v1",
    "model": "",
    "max_calls_per_pass": 10,
    "share_growth_context": False,
}


def canonicalize_mode(value: Any, *, default: str = "local") -> str:
    mode = str(value or default).strip().lower()
    return LEGACY_MODE_TO_CANONICAL.get(mode, mode)


def runtime_mode(value: Any) -> str:
    """Mode name passed to the daily classifier and provider environment."""
    return CANONICAL_TO_RUNTIME_MODE.get(canonicalize_mode(value), "offline")


def paid_mode(value: Any) -> bool:
    return canonicalize_mode(value) in PAID_MODES


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return bool(value)


def _pick(raw: Mapping[str, Any], canonical: str, legacy: str, default: Any) -> Any:
    if canonical in raw and raw[canonical] is not None:
        return raw[canonical]
    if legacy in raw and raw[legacy] is not None:
        return raw[legacy]
    return default


def needs_migration(raw: Mapping[str, Any] | None) -> bool:
    if not raw:
        return False
    mode = str(raw.get("mode") or "").strip().lower()
    if mode in ("offline", "compatible"):
        return True
    return any(key in raw for key in LEGACY_KEYS)


def read_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("classifier.json must contain a JSON object.")
    return parsed


def normalize(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return canonical settings, filling defaults and dropping legacy keys."""
    source = dict(raw or {})
    mode = canonicalize_mode(source.get("mode"), default=DEFAULTS["mode"])
    if mode not in CANONICAL_MODES:
        mode = DEFAULTS["mode"]
    max_calls = _as_int(
        _pick(source, "max_calls_per_pass", "limit", DEFAULTS["max_calls_per_pass"]),
        DEFAULTS["max_calls_per_pass"],
    )
    max_calls = max(1, min(100, max_calls))
    share = _as_bool(
        _pick(source, "share_growth_context", "shareContext", DEFAULTS["share_growth_context"]),
        DEFAULTS["share_growth_context"],
    )
    endpoint = source.get("endpoint")
    if endpoint is None:
        endpoint = DEFAULTS["endpoint"]
    settings: dict[str, Any] = {
        "mode": mode,
        "endpoint": str(endpoint).strip().rstrip("/"),
        "model": str(source.get("model") or "").strip(),
        "max_calls_per_pass": max_calls,
        "daily": _as_bool(source.get("daily"), DEFAULTS["daily"]) if "daily" in source else DEFAULTS["daily"],
        "currentState": str(source.get("currentState") or ""),
        "idealState": str(source.get("idealState") or ""),
        "share_growth_context": share,
    }
    provider = source.get("provider")
    if provider is not None and str(provider).strip():
        settings["provider"] = str(provider).strip()
    key = str(source.get("key") or "").strip()
    if key:
        settings["key"] = key
    for extra, value in source.items():
        if extra in settings or extra in LEGACY_KEYS or extra in DEFAULTS or extra == "key":
            continue
        if extra == "provider":
            continue
        settings[extra] = value
    return settings


def stored_form(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical JSON object written to disk. Legacy aliases are omitted."""
    stored = normalize(settings)
    stored.pop("limit", None)
    stored.pop("shareContext", None)
    if stored.get("mode") in LEGACY_MODE_TO_CANONICAL:
        stored["mode"] = canonicalize_mode(stored["mode"])
    return stored


def atomic_write(path: Path, data: Mapping[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dict(data), indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save(path: Path, settings: Mapping[str, Any]) -> dict[str, Any]:
    stored = stored_form(settings)
    atomic_write(path, stored)
    return stored


def load(path: Path, *, migrate: bool = True) -> dict[str, Any]:
    raw = read_raw(path) if path.is_file() else {}
    settings = normalize(raw)
    if migrate and path.is_file() and needs_migration(raw):
        save(path, settings)
    return settings


def host_provider(settings: Mapping[str, Any]) -> str:
    mode = canonicalize_mode(settings.get("mode"))
    default = "local" if mode in ("static", "local") else "openrouter"
    return str(settings.get("provider") or default).strip()


def public_host(settings: Mapping[str, Any]) -> dict[str, Any]:
    normalized = normalize(settings)
    return {
        "mode": normalized["mode"],
        "provider": host_provider(normalized),
        "endpoint": normalized["endpoint"],
        "model": normalized["model"],
        "max_calls_per_pass": normalized["max_calls_per_pass"],
        "share_growth_context": normalized["share_growth_context"],
        "api_key_configured": bool(str(normalized.get("key") or "").strip()),
    }


def public_desktop(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Desktop RPC payload.

    Canonical keys are the source of truth. Legacy aliases stay on the reply so
    an already-installed Omni.app keeps decoding the same fields until the
    Swift binary is rebuilt.
    """
    normalized = normalize(settings)
    runtime = runtime_mode(normalized["mode"])
    return {
        "mode": runtime,
        "endpoint": normalized["endpoint"],
        "model": normalized["model"],
        "limit": normalized["max_calls_per_pass"],
        "max_calls_per_pass": normalized["max_calls_per_pass"],
        "daily": normalized["daily"],
        "currentState": normalized["currentState"],
        "idealState": normalized["idealState"],
        "shareContext": normalized["share_growth_context"],
        "share_growth_context": normalized["share_growth_context"],
        "canonical_mode": normalized["mode"],
    }


def _require_endpoint(endpoint: str, *, allow_empty: bool) -> str:
    cleaned = str(endpoint or "").strip().rstrip("/")
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("Use an HTTPS endpoint or a local loopback HTTP endpoint without embedded credentials.")
    from omnikit.providers import endpoint_url

    endpoint_url(cleaned)
    return cleaned


def _growth_field(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 1000:
        raise ValueError("Use up to 1,000 characters for each growth context field.")
    return value.strip()


def _require_model(mode: str, model: str) -> None:
    if canonicalize_mode(mode) in PAID_MODES and not model:
        raise ValueError("Enter the model ID.")


def apply_desktop_update(current: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a desktop/CLI configure payload and return canonical settings."""
    old = normalize(current)
    incoming = dict(data)
    merged = dict(old)

    if "mode" in incoming and incoming["mode"] is not None:
        merged["mode"] = canonicalize_mode(incoming["mode"])
    if "endpoint" in incoming and incoming["endpoint"] is not None:
        merged["endpoint"] = incoming["endpoint"]
    if "model" in incoming and incoming["model"] is not None:
        merged["model"] = incoming["model"]
    if "max_calls_per_pass" in incoming and incoming["max_calls_per_pass"] is not None:
        merged["max_calls_per_pass"] = incoming["max_calls_per_pass"]
    elif "limit" in incoming and incoming["limit"] is not None:
        merged["max_calls_per_pass"] = incoming["limit"]
    if "daily" in incoming and incoming["daily"] is not None:
        merged["daily"] = incoming["daily"]
    if "currentState" in incoming and incoming["currentState"] is not None:
        merged["currentState"] = incoming["currentState"]
    if "idealState" in incoming and incoming["idealState"] is not None:
        merged["idealState"] = incoming["idealState"]
    if "share_growth_context" in incoming and incoming["share_growth_context"] is not None:
        merged["share_growth_context"] = incoming["share_growth_context"]
    elif "shareContext" in incoming and incoming["shareContext"] is not None:
        merged["share_growth_context"] = incoming["shareContext"]

    merged["currentState"] = _growth_field(merged["currentState"])
    merged["idealState"] = _growth_field(merged["idealState"])
    if type(merged["share_growth_context"]) is not bool:
        raise ValueError("Invalid sharing preference")
    if type(merged["daily"]) is not bool:
        raise ValueError("Invalid daily schedule preference")
    merged["endpoint"] = str(merged["endpoint"]).strip().rstrip("/")
    merged["model"] = str(merged["model"]).strip()
    merged["mode"] = canonicalize_mode(merged["mode"])
    limit = merged["max_calls_per_pass"]
    if merged["mode"] not in CANONICAL_MODES or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Select a supported mode and a limit between 1 and 100.")
    _require_endpoint(merged["endpoint"], allow_empty=False)
    _require_model(merged["mode"], merged["model"])

    stored_provider = str(old.get("provider") or "").strip()
    provider_changed = False
    if "provider" in incoming and incoming["provider"] is not None:
        provider = str(incoming["provider"]).strip()
        provider_changed = provider != stored_provider
        merged["provider"] = provider
    destination_changed = merged["endpoint"] != old["endpoint"] or provider_changed
    if destination_changed:
        merged["share_growth_context"] = False

    supplied_key = incoming.get("key")
    if isinstance(supplied_key, str) and supplied_key.strip():
        merged["key"] = supplied_key.strip()
    elif not destination_changed and not incoming.get("forgetKey") and old.get("key"):
        merged["key"] = str(old["key"])
    else:
        merged.pop("key", None)
    return stored_form(merged)


def apply_host_patch(current_raw: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a host PATCH body (canonical keys) and return canonical settings."""
    raw = dict(current_raw or {})
    current = public_host(normalize(raw))
    fields = set(patch)

    mode = patch["mode"] if "mode" in fields and patch["mode"] is not None else current["mode"]
    mode = canonicalize_mode(mode)
    if mode not in CANONICAL_MODES:
        raise ValueError("Select a supported mode and a limit between 1 and 100.")

    if "provider" in fields and patch["provider"] is not None:
        provider = str(patch["provider"]).strip()
        if not provider:
            raise ValueError("Enter a classifier provider.")
    else:
        provider = current["provider"]

    if "endpoint" in fields and patch["endpoint"] is not None:
        endpoint = _require_endpoint(str(patch["endpoint"]), allow_empty=True)
    else:
        endpoint = current["endpoint"]

    model = (
        str(patch["model"]).strip()
        if "model" in fields and patch["model"] is not None
        else current["model"]
    )
    if "max_calls_per_pass" in fields and patch["max_calls_per_pass"] is not None:
        max_calls = patch["max_calls_per_pass"]
    elif "limit" in fields and patch["limit"] is not None:
        max_calls = patch["limit"]
    else:
        max_calls = current["max_calls_per_pass"]
    if type(max_calls) is not int or not 1 <= max_calls <= 100:
        raise ValueError("Select a supported mode and a limit between 1 and 100.")

    destination_changed = endpoint != current["endpoint"] or provider != current["provider"]
    if destination_changed:
        share_ctx = False
    elif "share_growth_context" in fields and patch["share_growth_context"] is not None:
        share_ctx = patch["share_growth_context"]
    elif "shareContext" in fields and patch["shareContext"] is not None:
        share_ctx = patch["shareContext"]
    else:
        share_ctx = current["share_growth_context"]
    if type(share_ctx) is not bool:
        raise ValueError("Invalid sharing preference")

    api_key_supplied = "api_key" in fields and patch["api_key"] is not None
    clear_api_key = bool(patch.get("clear_api_key")) if "clear_api_key" in fields else False
    if api_key_supplied and clear_api_key:
        raise ValueError("Provide either api_key or clear_api_key, not both.")
    new_key = str(patch["api_key"]).strip() if api_key_supplied else None
    if api_key_supplied and not new_key:
        raise ValueError("API key cannot be empty; use clear_api_key to remove it.")

    if mode in PAID_MODES and not model:
        raise ValueError("Enter the model ID for Hybrid or API mode.")

    if destination_changed:
        key = new_key or ""
    elif clear_api_key:
        key = ""
    elif api_key_supplied:
        key = new_key or ""
    else:
        key = str(raw.get("key") or "").strip()

    updated = normalize(raw)
    updated["mode"] = mode
    updated["provider"] = provider
    updated["endpoint"] = endpoint
    updated["model"] = model
    updated["max_calls_per_pass"] = int(max_calls)
    updated["share_growth_context"] = bool(share_ctx)
    if key:
        updated["key"] = key
    else:
        updated.pop("key", None)
    return stored_form(updated)

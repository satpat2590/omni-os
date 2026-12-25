"""Shared provider lifecycle. Hosts own run IDs, persistence and consumer handoff."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, Protocol

from .contract import (
    NOT_CONFIGURED_REASON, NOT_CONFIGURED_STATUS, HealthResult, Plugin, PluginConfig,
    PluginRecord, SyncResult, is_unconfigured_health, log_unconfigured_skip,
)
from .data_contract import apply_hooks


def check_health(
    plugin: Plugin, config: PluginConfig, env: Mapping[str, str], *,
    missing_credentials: Callable[[], HealthResult] | None = None,
) -> HealthResult:
    """Only an explicit health check can fall back to another process's last sync."""
    result = plugin.health_check(config, env)
    if missing_credentials and is_unconfigured_health(result.status):
        return missing_credentials()
    return result


@dataclass(frozen=True)
class PullFailure:
    message: str
    status: str
    detail: str
    checked_at: datetime
    retry_after_s: int


class SyncStorage(Protocol):
    """One poll's persistence and host-specific result formatting."""

    sync_run_id: int | None  # None for a dry run

    def save_skip(self, detail: str, checked_at: datetime) -> str | None:
        """Discard the provisional run, save the skip and return the previous status."""
        ...

    def fail(self, failure: PullFailure) -> dict: ...
    def hook_error(self, exc: Exception) -> dict: ...
    def write(self, pull: SyncResult, records: list[PluginRecord], /) -> dict: ...


def run_sync(
    plugin: Plugin, config: PluginConfig, env: Mapping[str, str], *,
    since: datetime | None,
    storage: SyncStorage,
    max_cooldown_s: int = 0,
) -> dict[str, Any]:
    """Poll and classify once. The host supplies storage for its already-open run.

    A host with no cooldown support continues to probe health on every pull failure.
    """
    plugin_id = config.plugin_id
    cursor = dict(config.cursor)
    try:
        pull = plugin.pull(config, env, since=since, cursor=cursor)
    except Exception as exc:
        pull = SyncResult(plugin_id, ok=False, errors=[f"plugin pull raised {type(exc).__name__}: {exc}"])

    if not pull.ok:
        message = "; ".join(pull.errors) or "plugin pull failed"
        wait = min(pull.retry_after_s or 0, max_cooldown_s)
        if wait:
            # A health probe would spend the quota the provider asked us to protect.
            health = HealthResult(ok=False, status="rate_limited", detail=message)
        else:
            health = check_health(plugin, config, env)
        if is_unconfigured_health(health.status):
            announce = True
            if storage.sync_run_id is not None:
                previous = storage.save_skip(health.detail or NOT_CONFIGURED_REASON, health.checked_at)
                announce = previous != NOT_CONFIGURED_STATUS
            if announce:
                log_unconfigured_skip(plugin_id)
            return {
                "ok": True, "skipped": True, "plugin_id": plugin_id, "announce": announce,
                "reason": NOT_CONFIGURED_REASON, "status": NOT_CONFIGURED_STATUS,
                "health_status": NOT_CONFIGURED_STATUS,
            }
        failure = PullFailure(
            message=message, status="degraded" if health.ok else health.status,
            detail=message if health.ok else health.detail, checked_at=health.checked_at, retry_after_s=wait,
        )
        return {"ok": False, "plugin_id": plugin_id, "errors": list(pull.errors), **storage.fail(failure)}

    try:
        records = apply_hooks(plugin_id, pull.records, config, env, since=since, cursor=cursor)
    except Exception as exc:
        return storage.hook_error(exc)
    return storage.write(pull, records)

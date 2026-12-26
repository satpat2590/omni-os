"""Install profile constants, state marker (.omni-local/install.json), and detection helpers.

Runs on the system python3 (3.9+) with no third-party packages.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

PROFILES = ("atma", "omni")
DEFAULT_PROFILE = "omni"
INSTALL_STATE_FILENAME = "install.json"

_PROFILE_SPECS: dict[str, dict[str, tuple[str, ...]]] = {
    "atma": {
        "databases": ("atma",),
        "venvs": ("api",),
        "apps": ("Atma.app",),
    },
    "omni": {
        "databases": ("atma", "omni"),
        "venvs": ("api", "base"),
        "apps": ("Atma.app", "Omni.app"),
    },
}


def validate_profile(profile: str) -> str:
    if profile not in _PROFILE_SPECS:
        allowed = ", ".join(PROFILES)
        raise ValueError(f"Unknown install profile {profile!r}; expected one of: {allowed}")
    return profile


def profile_databases(profile: str) -> tuple[str, ...]:
    return _PROFILE_SPECS[validate_profile(profile)]["databases"]


def profile_venvs(profile: str) -> tuple[str, ...]:
    return _PROFILE_SPECS[validate_profile(profile)]["venvs"]


def profile_apps(profile: str) -> tuple[str, ...]:
    return _PROFILE_SPECS[validate_profile(profile)]["apps"]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class InstallState:
    """Persisted installation metadata stored in `.omni-local/install.json`."""

    profile: str
    installed_at: str
    upgraded_at: Optional[str] = None
    databases: tuple[str, ...] = ()
    venvs: tuple[str, ...] = ()
    apps: tuple[str, ...] = ()
    autostart: bool = True

    def __post_init__(self) -> None:
        validate_profile(self.profile)
        if not self.databases:
            object.__setattr__(self, "databases", profile_databases(self.profile))
        else:
            object.__setattr__(self, "databases", tuple(self.databases))
        if not self.venvs:
            object.__setattr__(self, "venvs", profile_venvs(self.profile))
        else:
            object.__setattr__(self, "venvs", tuple(self.venvs))
        if not self.apps:
            object.__setattr__(self, "apps", profile_apps(self.profile))
        else:
            object.__setattr__(self, "apps", tuple(self.apps))

    @classmethod
    def for_profile(
        cls,
        profile: str,
        *,
        installed_at: Optional[str] = None,
        upgraded_at: Optional[str] = None,
        autostart: bool = True,
    ) -> "InstallState":
        validate_profile(profile)
        return cls(
            profile=profile,
            installed_at=installed_at or utc_now(),
            upgraded_at=upgraded_at,
            databases=profile_databases(profile),
            venvs=profile_venvs(profile),
            apps=profile_apps(profile),
            autostart=autostart,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "profile": self.profile,
            "installed_at": self.installed_at,
            "databases": list(self.databases),
            "venvs": list(self.venvs),
            "apps": list(self.apps),
            "autostart": self.autostart,
        }
        if self.upgraded_at is not None:
            payload["upgraded_at"] = self.upgraded_at
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InstallState":
        if not isinstance(data, Mapping):
            raise ValueError("install.json must contain a JSON object")
        profile = validate_profile(str(data.get("profile", "")))
        installed_at = str(data.get("installed_at") or utc_now())
        upgraded_raw = data.get("upgraded_at")
        upgraded_at = str(upgraded_raw) if upgraded_raw is not None else None
        raw_dbs = data.get("databases")
        raw_venvs = data.get("venvs")
        raw_apps = data.get("apps")
        return cls(
            profile=profile,
            installed_at=installed_at,
            upgraded_at=upgraded_at,
            databases=tuple(str(x) for x in raw_dbs) if isinstance(raw_dbs, (list, tuple)) else profile_databases(profile),
            venvs=tuple(str(x) for x in raw_venvs) if isinstance(raw_venvs, (list, tuple)) else profile_venvs(profile),
            apps=tuple(str(x) for x in raw_apps) if isinstance(raw_apps, (list, tuple)) else profile_apps(profile),
            autostart=data.get("autostart") is not False,
        )


def install_state_path(root: Path, *, state: Optional[Path] = None) -> Path:
    base = Path(state) if state is not None else Path(root) / ".omni-local"
    return base / INSTALL_STATE_FILENAME


def read_install_state(root: Path, *, state: Optional[Path] = None) -> Optional[InstallState]:
    """Read `.omni-local/install.json` if present; return None if missing."""
    path = install_state_path(root, state=state)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid install state in {path}: {exc}") from exc
    return InstallState.from_dict(raw)


def write_install_state(
    root: Path,
    install_state: InstallState,
    *,
    state: Optional[Path] = None,
) -> Path:
    """Atomically write `.omni-local/install.json`."""
    path = install_state_path(root, state=state)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(install_state.to_dict(), indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{INSTALL_STATE_FILENAME}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return path


def detect_install_profile(root: Path, *, state: Optional[Path] = None) -> str:
    """Return the recorded install profile, falling back cleanly to 'omni' for pre-profile installs."""
    try:
        recorded = read_install_state(root, state=state)
    except ValueError:
        return DEFAULT_PROFILE
    if recorded is not None:
        return recorded.profile
    return DEFAULT_PROFILE

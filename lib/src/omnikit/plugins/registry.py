"""Plugin registry and built-in provider auto-discovery."""
from __future__ import annotations

from typing import Dict, List

from .contract import Plugin, PluginManifest

_PLUGINS: Dict[str, Plugin] = {}
_BUILTINS_LOADED: bool = False


def ensure_builtin_plugins() -> None:
    """Register built-in providers (``whoop``, ``apple_health``, ``google_drive``, ``spotify``) once."""
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    from .providers.apple_health import AppleHealthPlugin
    from .providers.google_drive import GoogleDrivePlugin
    from .providers.spotify import SpotifyPlugin
    from .providers.whoop import WhoopPlugin

    for plugin in (WhoopPlugin(), AppleHealthPlugin(), GoogleDrivePlugin(), SpotifyPlugin()):
        pid = plugin.manifest().id
        if pid not in _PLUGINS:
            _PLUGINS[pid] = plugin


def register_plugin(plugin: Plugin, *, replace: bool = False) -> PluginManifest:
    """Register a ``Plugin`` instance under its manifest ID."""
    if not isinstance(plugin, Plugin):
        raise TypeError("plugin must implement the Plugin protocol (manifest, health_check, pull)")
    manifest = plugin.manifest()
    if not isinstance(manifest, PluginManifest):
        raise TypeError("plugin.manifest() must return a PluginManifest")
    ensure_builtin_plugins()
    if manifest.id in _PLUGINS and not replace:
        raise ValueError(f"plugin {manifest.id!r} is already registered (pass replace=True to override)")
    _PLUGINS[manifest.id] = plugin
    return manifest


def unregister_plugin(plugin_id: str) -> bool:
    """Remove a registered plugin by ID. Returns True if it existed."""
    ensure_builtin_plugins()
    return _PLUGINS.pop(plugin_id, None) is not None


def get_plugin(plugin_id: str) -> Plugin:
    """Return a registered plugin by ID, or raise ``KeyError``."""
    ensure_builtin_plugins()
    if plugin_id not in _PLUGINS:
        known = ", ".join(sorted(_PLUGINS)) or "(none)"
        raise KeyError(f"unknown plugin {plugin_id!r}; known: {known}")
    return _PLUGINS[plugin_id]


def list_plugins(*, atma_compatible_only: bool = False) -> List[Plugin]:
    """Return registered plugins sorted by manifest ID."""
    ensure_builtin_plugins()
    plugins = [_PLUGINS[pid] for pid in sorted(_PLUGINS)]
    if atma_compatible_only:
        plugins = [p for p in plugins if p.manifest().atma_compat.compatible]
    return plugins


def list_manifests(*, atma_compatible_only: bool = False) -> List[PluginManifest]:
    """Return manifests of registered plugins sorted by ID."""
    return [p.manifest() for p in list_plugins(atma_compatible_only=atma_compatible_only)]

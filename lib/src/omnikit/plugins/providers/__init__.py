"""Built-in Omni OS / Atma plugin providers."""
from .apple_health import AppleHealthPlugin
from .google_drive import GoogleDrivePlugin
from .spotify import SpotifyPlugin
from .whoop import WhoopPlugin

__all__ = ["AppleHealthPlugin", "GoogleDrivePlugin", "SpotifyPlugin", "WhoopPlugin"]

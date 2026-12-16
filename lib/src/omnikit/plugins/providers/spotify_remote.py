"""Spotify Connect for direct user interactions on a dedicated remote screen.

No polling jobs, MCP tools, audio streams, queue editing or implicit transport
actions. A successful write acknowledges the request, not the playback state.
"""
from __future__ import annotations

import re
from urllib.parse import urlencode

from .spotify_auth import PREFIX, SpotifyAuthError
from .spotify_client import SpotifyAPIError

READ = "user-read-playback-state"
WRITE = "user-modify-playback-state"
PLAYER = "/me/player"
TRANSPORT = {"play": "PUT", "pause": "PUT", "next": "POST", "previous": "POST", "seek": "PUT"}


def _device(data):
    return {k: data.get(k) for k in ("id", "name", "type", "is_active", "is_restricted")}


def _state(data):
    result = {"playing": data.get("is_playing"), "position_ms": data.get("progress_ms")}
    if data.get("device"):
        result["device"] = _device(data["device"])
    item = data.get("item")
    if isinstance(item, dict) and item.get("type") == "track" and not item.get("is_local"):
        result["track"] = {
            "name": item.get("name"),
            "artists": [a["name"] for a in item.get("artists", []) if a.get("name")],
            "duration_ms": item.get("duration_ms"),
            "url": (item.get("external_urls") or {}).get("spotify"),
        }
    return result


def remote(client, action, *, device_id=None, position_ms=None, track_uri=None):
    """Return only the fields needed to display the current Spotify item and device."""
    if action not in (*TRANSPORT, "transfer", "devices", "state"):
        raise ValueError("unknown transport operation")
    if device_id is not None and (not isinstance(device_id, str)
                                  or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,256}", device_id)):
        raise ValueError("invalid Spotify device")
    if action in ("devices", "state") and device_id is not None:
        raise ValueError("unexpected device")
    if action == "transfer" and not device_id:
        raise ValueError("choose a Spotify device first")
    if action == "seek":
        if type(position_ms) is not int or not 0 <= position_ms <= 2147483647:
            raise ValueError("seek requires a non-negative millisecond position")
    elif position_ms is not None:
        raise ValueError("position only supported for seek")
    if track_uri is not None and (action != "play" or not isinstance(track_uri, str)
                                  or not re.fullmatch(r"spotify:track:[a-zA-Z0-9]{22}", track_uri)):
        raise ValueError("expected a Spotify track URI for play")

    if PREFIX + "SCOPES" not in client.credentials():
        raise SpotifyAuthError("Spotify permission metadata unavailable; reconnect")
    if action in ("devices", "state"):
        path = PLAYER if action == "state" else PLAYER + "/devices"
        status, data = client.request("GET", path, required_scopes=(READ,))
        if action == "state":
            return _state(data) if status == 200 else {"playing": None}
        return {"devices": [_device(d) for d in data.get("devices", [])
                            if d.get("id") and not d.get("is_restricted")]}

    if action == "transfer":
        method, path, payload = "PUT", PLAYER, {"device_ids": [device_id], "play": False}
    else:
        method, path = TRANSPORT[action], PLAYER + "/" + action
        query = {}
        if device_id:
            query["device_id"] = device_id
        if action == "seek":
            query["position_ms"] = position_ms
        if query:
            path += "?" + urlencode(query)
        payload = {"uris": [track_uri]} if track_uri else None
    try:
        client.request(method, path, payload=payload, required_scopes=(WRITE,))
    except SpotifyAPIError as exc:
        if exc.status == 404:
            return {"accepted": False, "reason": "no_active_device"}
        if exc.status == 403:
            return {"accepted": False, "reason": "premium_or_device_restriction"}
        raise
    return {"accepted": True}

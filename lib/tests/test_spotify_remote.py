"""Offline Spotify remote contract. No real devices or OAuth credentials."""
import json

import pytest

from omnikit.plugins import PluginConfig
from omnikit.plugins.providers.spotify import SpotifyPlugin
from omnikit.plugins.providers.spotify_auth import PREFIX, SpotifyAuthError
from omnikit.plugins.providers.spotify_client import SpotifyAPIError
from omnikit.plugins.providers.spotify_remote import READ, WRITE

CONFIG = PluginConfig("spotify", enabled=True, streams=["playback"], options={"scopes": [READ, WRITE]})
ENV = {PREFIX + "ACCESS_TOKEN": "fixture", PREFIX + "SCOPES": READ + " " + WRITE}
URI = "spotify:track:" + "x" * 22


@pytest.mark.parametrize("action,params,method,path,body", [
    ("play", {}, "PUT", "/play", None),
    ("play", {"track_uri": URI}, "PUT", "/play", {"uris": [URI]}),
    ("pause", {}, "PUT", "/pause", None),
    ("previous", {}, "POST", "/previous", None),
    ("next", {"device_id":"abc"}, "POST", "/next?device_id=abc", None),
    ("seek", {"position_ms":0}, "PUT", "/seek?position_ms=0", None),
    ("transfer", {"device_id":"abc"}, "PUT", "", {"device_ids":["abc"], "play":False}),
])
def test_transport(action, params, method, path, body):
    calls = []
    def send(verb, url, headers, timeout, payload=None):
        calls.append((verb, url, json.loads(payload) if payload else None))
        return 204, {}
    assert SpotifyPlugin(send).remote(CONFIG, ENV, action, **params) == {"accepted":True}
    assert calls == [(method, "https://api.spotify.com/v1/me/player" + path, body)]


def test_display_fields_and_unknown_state():
    item = {"type":"track","name":"Example","preview_url":"hidden","artists":[{"name":"Artist"}]}
    responses = iter([(200, {"item":item, "is_playing":False}), (204, {}),
                      (200, {"devices":[{"id":"a"},{"id":"b","is_restricted":True}]})])
    plugin = SpotifyPlugin(lambda *args: next(responses))
    state = plugin.remote(CONFIG, ENV, "state")
    assert state["playing"] is False and state["track"]["artists"] == ["Artist"]
    assert "preview_url" not in state["track"]
    assert plugin.remote(CONFIG, ENV, "state")["playing"] is None
    assert [d["id"] for d in plugin.remote(CONFIG, ENV, "devices")["devices"]] == ["a"]


def test_no_implicit_access():
    plugin = SpotifyPlugin(lambda *args: pytest.fail("unexpected transport"))
    for action, params in [("queue",{}), ("transfer",{}), ("seek",{"position_ms":True}),
                           ("play",{"track_uri":"file:///song"}), ("play",{"device_id":"a&b"})]:
        with pytest.raises(ValueError):
            plugin.remote(CONFIG, ENV, action, **params)
    for env in [{PREFIX+"ACCESS_TOKEN":"fixture"}, {**ENV,PREFIX+"SCOPES":READ}]:
        with pytest.raises(SpotifyAuthError):
            plugin.remote(CONFIG, env, "next")


def test_safe_device_errors_and_no_duplicate_skip():
    calls = []
    def respond(*args):
        calls.append(1)
        return [403,404,429][len(calls)-1], {"Retry-After":"1"}, {"error":"private"}
    plugin = SpotifyPlugin(respond)
    assert plugin.remote(CONFIG, ENV, "next")["reason"] == "premium_or_device_restriction"
    assert plugin.remote(CONFIG, ENV, "next")["reason"] == "no_active_device"
    with pytest.raises(SpotifyAPIError) as error:
        plugin.remote(CONFIG, ENV, "next")
    assert error.value.retry_after == 1 and "private" not in str(error.value)
    assert len(calls) == 3


def test_refresh_must_retain_explicit_scopes():
    class Auth:
        def credentials(self, env, *, force_refresh=False, **kwargs):
            return {PREFIX+"ACCESS_TOKEN":"renewed"} if force_refresh else ENV

    calls = []
    def send(*args):
        calls.append(1)
        return 401, {}

    with pytest.raises(SpotifyAuthError, match="metadata"):
        SpotifyPlugin(send, auth=Auth()).remote(CONFIG, ENV, "next")
    assert calls == [1]

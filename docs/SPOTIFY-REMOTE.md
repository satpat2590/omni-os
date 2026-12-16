# Spotify Connect remote boundary

The provider exposes `SpotifyPlugin.remote(config, env, action, **params)` for a dedicated foreground controller. It is not registered as a job, command, assistant tool or public endpoint. Enabling the combined user experience requires separate policy review.

A paired desktop must have a Spotify-control grant. Only the platform provider runtime receives OAuth credentials. Retain existing scope restrictions and request additional consent only when the device lacks necessary permissions. The two relevant scopes are `user-read-playback-state` for state and devices and `user-modify-playback-state` for transport. Unknown scope metadata requires reconnection. Playback control requires an eligible Premium account and device.

- Read `devices` to list eligible targets and `state` for the active device and current track. Unknown playing state cannot authorize resuming local sound.
- The user can directly request `play` with an optional Spotify track URI, `pause`, `previous`, `next`, `seek` with position_ms, or `transfer` with device_id. An accepted command is not confirmation of state. Re-read state before switching sources. Never retry a skip automatically.
- Show Spotify attribution and link to the official track URL. Keep this view distinct from local collections. Stop the local engine before sending any playback request. Require an observed paused state before allowing a transition back. Fail closed on unavailable or indeterminate state.

## Release review

The [Developer Policy](https://developer.spotify.com/policy) sections III and IV restrict mixing, synchronization, integrating other services, analyzing content or usage, and automated or assistant control. The existing listening feed includes playback samples and history. Existing session, segment and daily aggregate views and downstream scoring proposals raise separate compliance questions. This adapter neither consumes those views nor stores or analyzes responses. Do not expose those derived views in the remote or send provider content to a model. Review retention, attribution, consent and allowed use of the existing feed independently before enabling an integrated controller.

Keep the controller disabled if combining it with the local studio is not permitted. Use a user-initiated link to the official Spotify app instead. Do not use microphone or system loopback capture as a substitute.

API references include [current state](https://developer.spotify.com/documentation/web-api/reference/get-information-about-the-users-current-playback), [starting playback](https://developer.spotify.com/documentation/web-api/reference/start-a-users-playback), [seeking](https://developer.spotify.com/documentation/web-api/reference/seek-to-position-in-currently-playing-track) and [transferring playback](https://developer.spotify.com/documentation/web-api/reference/transfer-a-users-playback).

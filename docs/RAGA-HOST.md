# Raga host

The optional POSIX host shares explicitly selected music folders and original project assets with paired desktop devices. The existing Spotify feed is separate. The server does not import any files from clients unless they explicitly upload a project asset.

Install `raga/requirements-host.txt` alongside the existing Raga Python dependencies in a dedicated environment and configure `RAGA_PYTHON` to select it. Migration 002 requires the usual owner-approved migration and backup. Start the local service with `raga/bin/raga serve`. It binds to 127.0.0.1 port 8614 by default. Keep public ingress disabled until the separate HTTPS configuration and security review are complete. Never publish the raw loopback port.

## Owner controls

- `raga/bin/raga folders --share PATH` authorizes the recursive folder for all library and stream clients. Select only music you can share. Symlinks are excluded. Refresh runs every minute or with `folders --refresh`.
- `folders` lists shares. `folders --remove UUID` revokes the share without deleting files.
- `pair --allow library stream projects` prints a single-use invitation valid for five minutes. Protect this output. Omit projects for listening-only access. The reserved spotify permission grants no provider operations in this release.
- `devices` lists grants. `revoke UUID` disables a device and ends active access at the next authorization check.

## Desktop protocol

Use /api/raga/v1 over HTTPS with a native client. On the same machine the desktop client also accepts HTTP on 127.0.0.1 or [::1]. Browser Origin requests are denied. POST /pair with JSON code and name returns the device id, scopes and a bearer token once. Keep that token in the OS credential store. All other requests require Authorization Bearer.

GET /library returns folder and track IDs, online state and names. GET /tracks/{id}/stream accepts a single HTTP byte range. GET /tracks/{id}/artwork returns an embedded PNG or JPEG when available. GET /health and WebSocket /events expose change counters within the grant. Refresh affected lists when counters advance. The server limits total requests to 1200 per minute. Ingress also needs per-client limits.

GET /projects lists the latest revisions. PUT /projects/{uuid} takes a JSON object with base and data. Use base 0 to create, or the revision last read to save. On HTTP 409 fetch the latest version and preserve local edits. GET the same URL with optional revision query to recover an earlier version. POST /assets accepts WAV bytes under 32 MiB and returns a SHA-256 ID for GET /assets/{id}. Project access is shared among all devices with the projects grant.

Run the Raga suite with the host requirements, pytest, core dependencies and a disposable local Postgres test server. Tests cover upgrade, single-use pairing, access checks, streaming, symlink rejection, concurrent edits and revocation.

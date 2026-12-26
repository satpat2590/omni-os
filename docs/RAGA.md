# Raga: the music and listening domain

Raga is the second domain on Omni OS after Atma. It keeps an honest, queryable record of what a
person listens to, starting with Spotify, so that listening can grow their Soul Tree: music
practice, ear training, language immersion. Agent rules: `raga/AGENTS.md`. Binding rules:
[RAGA-MUSIC.md](RAGA-MUSIC.md).

Raga is also the proof that a domain can be added without core knowing about it. Core polls the
provider through the shared plugin SDK and hands every batch to Raga over a CLI boundary. Raga never
calls Spotify, never sees a provider credential (core passes a consumer only the variables it
declares in `consume_env`), and never reads core's tables.

```text
Spotify Web API ─► omnikit SpotifyPlugin (lib/) ─► omni plugin sync spotify (core/)
                                                     ├─► plugins.records   (core's copy)
                                                     └─► raga/bin/raga ingest --provider spotify
                                                           (canonical JSONL on stdin)
                                                           └─► raga.* tables and views
```

## Data model (`raga/migrations/001_raga.sql`, `003_rhythm.sql`; host tables in `002_host.sql`)

Every key starts with `provider`, so another provider can share the tables.

| Table / view | What it holds |
|---|---|
| `raga.items` | Catalog of tracks, episodes, shows, audiobooks and albums (artists, album, show, languages, ISRC and more in `meta`) |
| `raga.artists` | Artists with genres, popularity and followers |
| `raga.plays` | Completed plays (Spotify's recently played: tracks only, at least ~30 s) |
| `raga.playback_samples` | One row per player poll: item, progress, device, context. Sees episodes, audiobooks, skips and pauses |
| `raga.library`, `raga.snapshots`, view `raga.current_library` | Saved tracks, albums, shows, episodes, audiobooks, followed artists and playlists. An item missing from the newest full listing has been removed; its history stays |
| `raga.playlists`, `raga.playlist_items`, view `raga.current_playlist_items` | Playlists and their contents per `snapshot_id` |
| `raga.top_items` | Top tracks and artists per time range, one list per UTC day |
| `raga.profile`, `raga.devices`, `raga.state` | Account, Spotify Connect devices, latest queue |
| `raga.item_tags` | Labels such as `lang:ja` (from a show's or audiobook's languages) |
| view `raga.listening_sessions` | Plays grouped into sessions (30 minutes of silence ends one) |
| view `raga.playback_segments` | Continuous playing of one item from player samples. `completed` is true when a sample saw ≥ 90 %, false when the next sample came too soon for that (a skip), and null when it may have finished between samples |
| view `raga.daily_listening` | Plays, minutes and distinct items per day |
| `raga.ingest_runs` | Every handoff: received, applied, ignored, rejected, notes |
| `raga.rhythm_runs` | Ledger of rhythm jobs (`docs/RAGA-MUSIC.md`) |
| `raga.rhythm_days`, `raga.rhythm_sessions`, `raga.rhythm_completion` | Derived listening rhythm |
| `raga.hook_candidates` | Optional Atma payloads; empty unless hooks are enabled |

Ingest is idempotent: core re-sends a whole batch when a handoff fails, so everything is an upsert.
A record Raga cannot read is rejected and noted in `raga.ingest_runs`, never allowed to stop the
feed. Record types Raga does not know yet are counted as ignored. A database error fails the batch,
so core keeps the cursor and re-sends it.

Removal detection has limits. A listing with a rejected record is not recorded as a snapshot, so
nothing is marked removed on its account. An empty listing (unsaving every album) sends no records,
so the last items stay current until something is saved again.

## What Spotify lets a Personal-tier app read

Spotify's Personal tier (called Development Mode until December 2026) requires the app owner to
have Premium and serves at most five users. Spotify does not publish its quotas: limits apply per
developer account in a rolling window, and a `429` carries `Retry-After` (with
`reason: QUOTA_EXCEEDED` for the longer quota). The plugin's client honours both.

- **Recently played** returns at most the last 50 tracks, no podcast episodes, and only plays of
  about 30 seconds or more. Anything older than those 50 is gone from the API, so poll it more
  often than you can play 50 tracks.
- **Player state and queue** show what is playing now. Polling them is how Raga sees episodes,
  audiobooks, skips and partial plays.
- **Library, playlists (with items), followed artists and top items** can be listed in full.
- **Lifetime history** is not in the API. Spotify's privacy page offers an "Extended streaming
  history" export (JSON); importing it is a separate card.

## Polling plan

One registry job syncs Spotify every minute. Each stream then decides on its own whether it is due
(`stream_intervals`, in seconds), so a frequent job costs requests only for the fast streams:

| Stream | Interval | Why |
|---|---|---|
| `playback` | 60 (down to 15–30 if you want finer skips) | The only live signal; one request per poll |
| `queue` | 300 | What is coming up; cheap |
| `recently_played` | 600 | 50 items is about 2.5 hours of music; 10 minutes leaves a wide margin |
| `devices` | 900 | Changes rarely |
| `saved_*`, `playlists`, `playlist_items` | 3600 | Full listings cost one request per 50 items; playlists re-read only when their snapshot changed |
| `followed_artists`, `top_*`, `profile` | 86400 | Change slowly |

At these intervals a typical library costs a few thousand requests a day, well inside what a single
listener needs. Lower `playback` with care: every poll is a request, and a quota `429` pauses
everything for that developer account.

## Setting it up on an instance

The Spotify app's credentials and the OAuth grant are the owner's: no agent reads or writes them.

1. **Spotify app.** In the Spotify developer dashboard, create an app (Web API), add the redirect
   URI `http://127.0.0.1:8768/spotify/callback`, and note its client ID. Store it as
   `OMNI_PLUGIN_SPOTIFY_CLIENT_ID` in `~/.config/omni/plugins.env` (mode 600).
2. **Connect (owner, in a browser).**
   `core/bin/omni-svc omni plugin connect spotify --scope-preset read --enable`
   PKCE stores the refreshable tokens in `~/.config/omni/spotify.env`. Use `--scope-preset all`
   only if something should also control playback or edit the library; Raga only reads.
3. **Raga's schema.** `raga/bin/raga migrate` (a production database change: owner's OK).
4. **Registry** (`core/registry.yaml` on the instance branch). `consume_env` names what Raga may
   see of core's environment: its database URL, nothing else.
   ```yaml
   domains:
     raga: {workdir: ~/omni/raga, consume: [bin/raga, ingest], consume_env: [RAGA_DATABASE_URL, OMNI_DATABASE_URL]}
   jobs:
     spotify-sync:
       domain: raga
       harness: script
       launchd: org.omnios.spotify-sync
       schedule: "every 1m"
       timeout_s: 120
       command: ["../core/.venv/bin/python", "-m", "omni_core.cli", "plugin", "sync", "spotify", "--no-dokim"]
   ```
5. **Plugin config.**
   ```bash
   core/bin/omni-svc omni plugin config spotify --consumers raga \
     --streams profile,recently_played,playback,queue,devices,saved_tracks,saved_albums,saved_shows,saved_episodes,saved_audiobooks,playlists,playlist_items,followed_artists,top_tracks,top_artists \
     --option store_raw=true \
     --option 'stream_intervals={"playback":60,"queue":300,"recently_played":600,"devices":900,"saved_tracks":3600,"saved_albums":3600,"saved_shows":3600,"saved_episodes":3600,"saved_audiobooks":3600,"playlists":3600,"playlist_items":3600,"followed_artists":86400,"top_tracks":86400,"top_artists":86400,"profile":86400}'
   ```
   `store_raw` keeps the provider payload, which is where artist and album ids of recent plays are.
   Leave `retention_days.playlist_items` unset: unchanged playlists are not re-read.
6. **Schedule the registry job.** Choose a unique launchd label for this installation.
   Preview the timer with `omni launchd diff spotify-sync`. With the owner's approval,
   run `omni launchd apply spotify-sync`. The plugin's `--schedule` setting only records
   the expected cadence. To test three cycles in the foreground before installing the
   timer, run `core/bin/omni-svc omni plugin watch spotify --cycles 3`.
7. **Check.** `raga/bin/raga status`, `raga/bin/raga plays`, `raga/bin/raga sessions`.
8. **Rhythm (optional).** After ingest, `raga/bin/raga rhythm run`. Hooks stay off unless
   `--hooks` or `RAGA_SOUL_TREE_HOOKS=1`. See [Music subtree binding](RAGA-MUSIC.md).

## Not yet built

- Import of Spotify's Extended streaming history export (lifetime plays).
- Automatic forwarding from `raga.hook_candidates` into Atma (Atma's governed ingestion interface `POST /api/mastery/evidence` / `atma mastery ingest` now accepts Raga Japanese immersion payloads from OMNI-204 as participation-only evidence, while `raga.hook_candidates` is not polled automatically).
- A `top_items` run for each time range (the plugin reads one `time_range` per config).

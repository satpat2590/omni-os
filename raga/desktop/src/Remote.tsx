import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { clock, type Status } from "./library";
import "./remote.css";
export function Spotify() {
  const [link, set] = useState(""),
    [message, say] = useState("");
  return (
    <section className="remote">
      <small>EXTERNAL PLAYER</small>
      <h1>Spotify</h1>
      <p>
        Play in the official Spotify app or web player. Raga stops its own audio
        before handing off.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          invoke("spotify_open", { link: link.trim() })
            .then(() =>
              say(
                "Opened Spotify. Pause it before returning to local playback.",
              ),
            )
            .catch((e) => say(String(e)));
        }}
      >
        <input
          aria-label="Spotify track"
          value={link}
          onChange={(e) => set(e.target.value)}
          placeholder="Optional Spotify track URL or URI"
        />
        <button className="hit">Open Spotify ↗</button>
      </form>
      <p>
        Spotify audio stays outside Raga. No waveform, visualizer, mixing or
        recording.
      </p>
      <h2>Mix in a DJ app</h2>
      <p>
        Sign in to Spotify Premium inside the DJ app and use its own decks
        online for private, non-commercial practice. Choose tracks there. If the
        app is unavailable, its website opens.
      </p>
      {["djay", "VirtualDJ", "rekordbox"].map((name) => (
        <button
          key={name}
          onClick={() =>
            invoke("open_dj", { app: name.toLowerCase() }).catch((e) =>
              say(String(e)),
            )
          }
        >
          Open {name} ↗
        </button>
      ))}
      <output>{message}</output>
    </section>
  );
}
type Song = { id: string; name: string; roots: string[]; size: number };
type Library = {
  folders: { id: string; name: string; online: boolean }[];
  tracks: Song[];
};
type Revision = { id: string; revision: number };
type Data = { title: string; notes: string; assets: string[] };
const empty: Data = { title: "", notes: "", assets: [] };
export function Remote({ volume }: { volume: number }) {
  const [origin, host] = useState(
      () => localStorage.getItem("raga.host") ?? "",
    ),
    [code, invite] = useState(""),
    [paired, setPaired] = useState(false);
  const [library, list] = useState<Library>(),
    [root, folder] = useState(""),
    [revs, revisions] = useState<Revision[]>([]),
    [rev, select] = useState<Revision>(),
    [data, edit] = useState<Data>(empty),
    [dirty, mark] = useState(false),
    [projects, grant] = useState(false);
  const [message, say] = useState(""),
    [busy, wait] = useState(false),
    [song, play] = useState<Song>(),
    [state, status] = useState<Status>();
  const call = <T,>(
    action: string,
    args: unknown = null,
    expected: string | null = origin,
  ) => invoke<T>("remote", { action, args, origin: expected });
  const alive = useRef(true),
    attempt = useRef(0);
  const draft = (origin: string) => "raga.host.draft." + origin;
  useEffect(() => {
    if (paired && dirty)
      sessionStorage.setItem(draft(origin), JSON.stringify({ data, rev }));
  }, [origin, data, rev, dirty, paired]);
  function stop() {
    attempt.current++;
    play(undefined);
    status(undefined);
    void invoke("remote_stop");
  }
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      void invoke("remote_stop");
    };
  }, []);
  async function run(fn: () => Promise<void>) {
    wait(true);
    say("");
    try {
      await fn();
    } catch (e) {
      say(String(e));
    } finally {
      wait(false);
    }
  }
  async function refresh() {
    const { origin: bound, changes } = await call<{
      origin: string;
      changes: Record<string, number>;
    }>("health", null, paired ? origin : null);
    host(bound);
    if (!paired && "projects" in changes) {
      const saved = sessionStorage.getItem(draft(bound));
      if (saved) {
        const d = JSON.parse(saved);
        select(d.rev);
        edit(d.data);
        mark(true);
        say("Recovered unsaved notes for this host");
      }
    }
    setPaired(true);
    grant("projects" in changes);
    if ("library" in changes) {
      const l = await call<Library>("library", null, bound);
      if (
        !Array.isArray(l.tracks) ||
        !Array.isArray(l.folders) ||
        !l.tracks.every(
          (t) =>
            typeof t?.name === "string" &&
            typeof t.id === "string" &&
            Array.isArray(t.roots) &&
            Number.isSafeInteger(t.size),
        ) ||
        !l.folders.every(
          (f) => typeof f?.name === "string" && typeof f.id === "string",
        )
      )
        throw Error("Invalid library response");
      list(l);
    }
    if ("projects" in changes) {
      const items = await call<Revision[]>("projects", null, bound);
      if (
        !Array.isArray(items) ||
        !items.every(
          (r) => typeof r?.id === "string" && Number.isInteger(r.revision),
        )
      )
        throw Error("Invalid project list");
      revisions(items);
    }
  }
  useEffect(() => {
    if (!song) return;
    let pending = false;
    const timer = setInterval(async () => {
      if (pending) return;
      pending = true;
      try {
        const s = await invoke<Status | null>("status");
        if (s?.ended || s?.failed) {
          stop();
          say("Playback ended. Check host access if interrupted.");
        } else if (s) status(s);
      } finally {
        pending = false;
      }
    }, 200);
    return () => clearInterval(timer);
  }, [song]);
  async function start(t: Song) {
    const current = ++attempt.current;
    const ticket = await invoke<number>("remote_ticket");
    if (!alive.current || current !== attempt.current) return;
    await invoke("remote_play", {
      origin,
      id: t.id,
      size: t.size,
      ticket,
      volume,
    });
    if (current === attempt.current) play(t);
  }
  function change(next: Data) {
    edit(next);
    mark(true);
  }
  function forget() {
    run(async () => {
      stop();
      await call("forget", null, paired ? origin : null);
      localStorage.removeItem("raga.host");
      host("");
      reset();
    });
  }
  function reset() {
    stop();
    list(undefined);
    select(undefined);
    revisions([]);
    edit(empty);
    folder("");
    grant(false);
    setPaired(false);
  }
  return (
    <section className="remote">
      <small>OMNI / PRIVATE HOST</small>
      <h1>{paired ? "Shared room" : "Pair a device"}</h1>
      {!paired ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            run(async () => {
              const result = await call<{ origin: string }>("pair", {
                origin,
                code,
              });
              invite("");
              localStorage.setItem("raga.host", result.origin);
              host(result.origin);
              await refresh();
            });
          }}
        >
          <input
            required
            aria-label="Host origin"
            value={origin}
            onChange={(e) => host(e.target.value)}
            placeholder="https://music.example"
          />
          <input
            required
            aria-label="Invitation"
            type="password"
            autoComplete="off"
            value={code}
            onChange={(e) => invite(e.target.value)}
            placeholder="One-time invitation"
          />
          <button disabled={busy} className="hit">
            Pair
          </button>
          <button type="button" disabled={busy} onClick={() => run(refresh)}>
            Reconnect saved device
          </button>
          <button type="button" disabled={busy} onClick={forget}>
            Forget device
          </button>
        </form>
      ) : (
        <div className="bar">
          <b>{origin}</b>
          <button disabled={busy} onClick={() => run(refresh)}>
            Refresh
          </button>
          <button disabled={busy || dirty} onClick={reset}>
            Disconnect
          </button>
          <button disabled={busy || dirty} onClick={forget}>
            Forget device
          </button>
        </div>
      )}
      {!paired && (
        <p>
          Generate a five-minute invitation on your own host with{" "}
          <code>raga pair --allow library stream projects</code>. Pairing
          replaces the saved credential on this device.
        </p>
      )}
      <output>{busy ? "Connecting…" : message}</output>
      {song && (
        <div className="bar">
          <b>{song.name}</b>
          {clock(state?.position ?? 0)}
          <button
            onClick={() =>
              run(() =>
                invoke("control", {
                  action: state?.paused ? "resume" : "pause",
                  value: 0,
                }),
              )
            }
          >
            {state?.paused ? "Resume" : "Pause"}
          </button>
          <button onClick={stop}>Stop</button>
          <button
            onClick={() =>
              run(() =>
                invoke("control", {
                  action: "seek",
                  value: Math.max(0, (state?.position ?? 0) - 10),
                }),
              )
            }
          >
            −10 s
          </button>
          <button
            onClick={() =>
              run(() =>
                invoke("control", {
                  action: "seek",
                  value: (state?.position ?? 0) + 10,
                }),
              )
            }
          >
            +10 s
          </button>
        </div>
      )}
      <div className="shared">
        {paired && library && (
          <div>
            <div className="bar">
              <small>LIBRARY</small>
              <select
                aria-label="Shared folder"
                value={root}
                onChange={(e) => folder(e.target.value)}
              >
                <option value="">All folders</option>
                {library.folders.map((f) => (
                  <option key={f.id} value={f.id} disabled={!f.online}>
                    {f.name}
                    {f.online ? "" : " · Offline"}
                  </option>
                ))}
              </select>
            </div>
            {library.tracks
              .filter((t) => !root || t.roots.includes(root))
              .map((t) => (
                <button
                  key={t.id}
                  disabled={busy}
                  className="hostTrack"
                  onClick={() => run(() => start(t))}
                >
                  ▶　{t.name}
                </button>
              ))}
          </div>
        )}
        {paired && projects && (
          <div>
            <small>PROJECT NOTES / REVISION {rev?.revision ?? 0}</small>
            <p>
              Notes and attached WAV files are shared with devices that have
              project access.
            </p>
            <select
              aria-label="Shared project"
              value={rev?.id ?? ""}
              disabled={dirty || busy}
              onChange={(e) => {
                const id = e.target.value;
                run(async () => {
                  if (!id) {
                    select(undefined);
                    edit(empty);
                    return;
                  }
                  const r = await call<Revision & { data: Data }>("read", {
                    id,
                  });
                  if (
                    r.id !== id ||
                    !Number.isInteger(r.revision) ||
                    typeof r.data.title !== "string" ||
                    typeof r.data.notes !== "string" ||
                    !Array.isArray(r.data.assets) ||
                    !r.data.assets.every((a) => typeof a === "string")
                  )
                    throw Error("This project uses another format");
                  select(r);
                  edit(r.data);
                });
              }}
            >
              <option value="">New project</option>
              {revs.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.id.slice(0, 8)} · v{r.revision}
                </option>
              ))}
            </select>
            <input
              placeholder="Title"
              value={data.title}
              disabled={busy}
              onChange={(e) => change({ ...data, title: e.target.value })}
            />
            <textarea
              rows={6}
              placeholder="Mix notes, arrangement, ideas…"
              value={data.notes}
              disabled={busy}
              onChange={(e) => change({ ...data, notes: e.target.value })}
            />
            {data.assets.map((a, i) => (
              <button
                key={i}
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    if (await call("download", a)) say("WAV saved");
                  })
                }
              >
                ↓ WAV · {a.slice(0, 12)}
              </button>
            ))}
            <div className="bar">
              <button
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    const file = await call<{ id: string } | null>("upload");
                    if (file && typeof file.id !== "string")
                      throw Error("Invalid WAV response");
                    if (file)
                      change({ ...data, assets: [...data.assets, file.id] });
                  })
                }
              >
                Upload WAV
              </button>
              <button
                className="hit"
                disabled={!dirty || busy}
                onClick={() =>
                  run(async () => {
                    const r = await call<Revision>("save", {
                      id: rev?.id ?? null,
                      base: rev?.revision ?? 0,
                      data,
                    });
                    if (
                      typeof r.id !== "string" ||
                      !Number.isInteger(r.revision)
                    )
                      throw Error("Invalid revision response");
                    select(r);
                    sessionStorage.removeItem(draft(origin));
                    mark(false);
                    await refresh();
                    say("Revision saved");
                  })
                }
              >
                Save revision
              </button>
              {dirty && (
                <button
                  disabled={busy}
                  onClick={() => {
                    sessionStorage.removeItem(draft(origin));
                    edit(empty);
                    select(undefined);
                    mark(false);
                  }}
                >
                  Discard draft
                </button>
              )}
              {dirty && rev && (
                <button disabled={busy} onClick={() => select(undefined)}>
                  Keep as new project
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

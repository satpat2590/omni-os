import { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import {
  Folder,
  FolderPlus,
  Heart,
  Disc3,
  Maximize2,
  Pause,
  Play,
  SkipBack,
  SkipForward,
  Repeat,
  Shuffle,
  Volume2,
  VolumeX,
  Search,
  Plus,
  X,
  Settings2,
  ListMusic,
  RefreshCw,
  Command,
  Image,
  AudioLines,
  Keyboard,
  Ellipsis,
} from "lucide-react";
import "@fontsource-variable/space-grotesk";
import "@fontsource/ibm-plex-mono/400.css";
import "./style.css";
import { Scenes, defaults, names, type Scene, type Preset } from "./Scenes";
import {
  type Library,
  type Track,
  type Status,
  clock,
  visible,
  nextId,
} from "./library";
import { Remote } from "./Remote";
import { Studio } from "./Studio";
import { Perform } from "./Perform";
import { Ensemble, ensembleShortcuts } from "./Ensemble";
import { Producer, producerShortcuts } from "./Producer";
const pages = [
  "Listen",
  "Visualize",
  "Lab",
  "Studio",
  "Perform",
  "Producer",
  "Omni",
  "Ensemble",
];
function useSaved<T>(
  key: string,
  initial: T,
  valid: (value: T) => boolean = (v) => typeof v === typeof initial,
) {
  const [v, set] = useState<T>(() => {
    try {
      const raw = localStorage.getItem(key);
      if (raw !== null) {
        const parsed = JSON.parse(raw);
        if (parsed !== null && valid(parsed)) return parsed;
      }
    } catch {
      /* A damaged preference should not prevent startup. */
    }
    return initial;
  });
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(v));
    } catch {
      /* Preferences can still be used in memory when storage is full. */
    }
  }, [key, v]);
  return [v, set] as const;
}
function Art({ id }: { id: number }) {
  return (
    <span aria-hidden className={"art a" + Math.abs(id % 4)}>
      <i />
    </span>
  );
}
function App() {
  const [lib, setLib] = useState<Library>({ tracks: [], folders: [] }),
    [folder, setFolder] = useState(-1),
    [id, setId] = useState(-1);

  const [page, setPage] = useState(5),
    [playing, setPlaying] = useState(false),
    [position, setPosition] = useState(0);
  const production = page === 5,
    composing = production || page === 7;
  const [queue, setQueue] = useState<number[]>([]),
    [order, setOrder] = useState<number[]>([]),
    [repeat, setRepeat] = useState(false),
    [random, setRandom] = useState(false);
  const [favorites, setFavorites] = useSaved<number[]>(
      "favorites",
      [],
      (v) => Array.isArray(v) && v.every(Number.isSafeInteger),
    ),
    [volume, setVolume] = useSaved(
      "volume",
      0.65,
      (v) => Number.isFinite(v) && v >= 0 && v <= 1,
    );
  const [q, setQ] = useState(""),
    [sort, setSort] = useState("default"),
    [cursor, setCursor] = useState(0);
  const [overlay, setOverlay] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [details, setDetails] = useState<[number[], string | null]>([[], null]),
    [art, setArt] = useState(false);
  const [scene, setScene] = useSaved<Scene>("scene", "Liquid Ink", (v) =>
    names.includes(v),
  );
  const [presets, setPresets] = useSaved<Partial<Record<Scene, Preset>>>(
    "presets",
    {},
    (v) =>
      typeof v === "object" &&
      !Array.isArray(v) &&
      Object.values(v).every(
        (p) =>
          p &&
          typeof p.warm === "boolean" &&
          [p.speed, p.level, p.intensity, p.feedback].every(Number.isFinite),
      ),
  );
  const preset = presets[scene] ?? defaults;
  const trace = useRef<number[]>([]);
  function tweak(values: Partial<Preset>) {
    setPresets((old) => ({ ...old, [scene]: { ...preset, ...values } }));
    setArt(false);
  }
  const bands = useRef<number[]>([]),
    input = useRef<HTMLInputElement>(null),
    loaded = useRef<number | null>(null),
    starting = useRef(false);
  const tracks = visible(lib, folder, q, favorites, sort);
  const current = lib.tracks.find((t) => t.id === id) ?? lib.tracks[0];
  const ids = tracks.map((t) => t.id),
    playlist = order.length ? order : ids;
  const lookup = (i: number) => lib.tracks.find((t) => t.id === i);
  const fail = (e: unknown) => setError(String(e));
  async function scan(pick = false, remove?: number) {
    setBusy(true);
    try {
      const catalog = await invoke<Library>("library", { pick, remove });
      setLib(catalog);
      const valid = (n: number) => catalog.tracks.some((t) => t.id === n);
      setQueue((a) => a.filter(valid));
      setOrder((a) => a.filter(valid));
      if (loaded.current !== null && !valid(loaded.current)) {
        loaded.current = null;
        await control("stop");
        setPlaying(false);
        setId(-1);
        setPosition(0);
      }
      if (remove) setFolder(-1);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    scan();
    let timer: number;
    const unlisten = listen("library-changed", () => {
      clearTimeout(timer);
      timer = window.setTimeout(() => scan(), 650);
    });
    const refresh = window.setInterval(() => scan(), 60000);
    return () => {
      clearInterval(refresh);
      clearTimeout(timer);
      unlisten.then((f) => f());
    };
  }, []);
  useEffect(() => {
    if (!current) return;
    let active = true;
    setDetails([[], null]);
    invoke<[number[], string | null]>("details", { id: current.id })
      .then((d) => {
        if (active) setDetails(d);
      })
      .catch((e) => {
        if (active) fail(e);
      });
    return () => {
      active = false;
    };
  }, [current?.id]);
  async function control(action: string, value = 0) {
    await invoke("control", { action, value });
  }
  async function start(n: number, replace = false, queueIndex?: number) {
    if (starting.current) return;
    starting.current = true;
    setError("");
    try {
      await invoke("play", { id: n, volume });
      loaded.current = n;
      setPlaying(true);
      setId(n);
      setPosition(0);
      if (replace || !order.length)
        setOrder(ids.includes(n) ? ids : [n, ...ids]);
      if (queueIndex !== undefined)
        setQueue((old) =>
          old[queueIndex] === n ? old.filter((_, i) => i !== queueIndex) : old,
        );
    } catch (e) {
      if (loaded.current === null) {
        setPlaying(false);
        setPosition(0);
      }
      fail(e);
    } finally {
      starting.current = false;
    }
  }
  function toggle() {
    if (!current) return;
    if (loaded.current !== current.id) {
      start(current.id);
      return;
    }
    control(playing ? "pause" : "resume")
      .then(() => setPlaying(!playing))
      .catch(fail);
  }
  function skip(dir = 1, auto = false) {
    if (auto && repeat) {
      start(id);
      return;
    }
    if (dir > 0 && queue.length) {
      start(queue[0], false, 0);
      return;
    }
    const next = random
      ? (playlist.filter((n) => n !== id)[
          Math.floor(Math.random() * Math.max(1, playlist.length - 1))
        ] ?? id)
      : nextId(playlist, id, dir);
    if (next !== undefined && (!auto || random || playlist.at(-1) !== id))
      start(next);
    else if (auto) {
      setPlaying(false);
      setPosition(0);
      loaded.current = null;
    }
  }
  const finish = useRef(skip);
  finish.current = skip;
  useEffect(() => {
    if (!playing) return;
    let pending = false,
      active = true;
    const timer = setInterval(async () => {
      if (pending || starting.current) return;
      pending = true;
      try {
        const s = await invoke<Status | null>("status");
        if (!active || !s || s.id !== loaded.current || starting.current)
          return;
        if (s.failed) {
          loaded.current = null;
          setPlaying(false);
          setPosition(0);
          fail("Seek failed. Press Play to restart this track.");
          return;
        }
        if (s.ended) {
          loaded.current = null;
          finish.current(1, true);
          return;
        }
        bands.current = s.bands;
        trace.current = s.trace ?? [];
        setPosition(s.position);
      } catch (e) {
        fail(e);
      } finally {
        pending = false;
      }
    }, 40);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [playing, id]);
  function navigate(i: number) {
    if (starting.current && i >= 2) return;
    setPage(i);
    setOverlay("");
    if (i >= 2 && loaded.current !== null) {
      loaded.current = null;
      setPlaying(false);
      setPosition(0);
      control("stop").catch(fail);
    }
  }
  function choose(i: number) {
    setFolder(i);
    setQ("");
    setCursor(0);
    navigate(0);
  }
  function full() {
    (document.fullscreenElement
      ? document.exitFullscreen()
      : document.documentElement.requestFullscreen()
    ).catch(fail);
  }
  function add(n: number) {
    setQueue((a) => [...a, n]);
  }
  function favorite(n: number) {
    setFavorites(
      favorites.includes(n)
        ? favorites.filter((i) => i !== n)
        : [...favorites, n],
    );
  }
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (document.querySelector("dialog[open]")) return;
      if (e.key === "Escape") {
        setOverlay("");
        setQ("");
        input.current?.blur();
        if (page === 1) setPage(0);
        return;
      }
      if (
        e.target instanceof HTMLTextAreaElement ||
        (e.target instanceof HTMLInputElement &&
          !(composing && e.target.type === "range")) ||
        e.target instanceof HTMLSelectElement
      )
        return;
      const k = e.key.toLowerCase();
      if ((e.metaKey || e.ctrlKey) && k === "k") {
        e.preventDefault();
        setOverlay("Commands");
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (k === "?") {
        setOverlay("Shortcuts");
        return;
      }
      if (overlay) return;
      if (/^[1-8]$/.test(k)) navigate(Number(k) - 1);
      if (composing && k === "p" && !e.repeat) navigate(production ? 7 : 5);
      if (k === "f" && !production) full();
      if (k === "v" && !composing) navigate(page === 1 ? 0 : 1);
      if (page >= 2) return;
      if (k === " ") {
        e.preventDefault();
        toggle();
      }
      if (k === "/") {
        e.preventDefault();
        navigate(0);
        setTimeout(() => input.current?.focus(), 0);
      }
      if (k === "l") setRepeat(!repeat);
      if (k === "q" && tracks[cursor]) add(tracks[cursor].id);
      if (k === "j" || k === "k") {
        const i = Math.max(
          0,
          Math.min(tracks.length - 1, cursor + (k === "j" ? 1 : -1)),
        );
        setCursor(i);
        document
          .getElementById("track" + i)
          ?.scrollIntoView({ block: "nearest" });
      }
      if (
        k === "enter" &&
        tracks[cursor] &&
        !(e.target instanceof HTMLButtonElement)
      )
        start(tracks[cursor].id, true);
    }
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });
  const title =
    folder === -1
      ? "All music"
      : folder === -2
        ? "Favorites"
        : folder === 0
          ? "Room Studies"
          : lib.folders.find((f) => f.id === folder)?.name;
  const row = (t: Track, i: number) => (
    <div
      id={"track" + i}
      key={t.id}
      className={
        "row " +
        (t.id === id ? "selected " : "") +
        (cursor === i ? "cursor" : "")
      }
      onMouseEnter={() => setCursor(i)}
    >
      <button
        className="song"
        onClick={() =>
          t.id === id && loaded.current === id ? toggle() : start(t.id, true)
        }
      >
        <Art id={t.id} />
        <span>
          <strong>{t.title}</strong>
          <small>{t.error ? "Check format" : t.artist}</small>
        </span>
        {t.id === id && playing && <AudioLines size={15} />}
      </button>
      <time>{clock(t.seconds)}</time>
      <button title="Queue track" onClick={() => add(t.id)}>
        <Plus />
      </button>
    </div>
  );
  return (
    <div className={"app page" + page}>
      <header>
        <div className="brand">
          <svg width="36" height="32" viewBox="0 0 36 32">
            <path
              d="M2 19Q8 -3 13 17T23 16T34 14"
              fill="none"
              stroke="currentColor"
              strokeWidth="3.6"
              strokeLinecap="round"
            />
          </svg>
          RAGA
        </div>
        <nav>
          {pages.map((p, i) => (
            <button
              key={p}
              className={page === i ? "active" : ""}
              onClick={() => navigate(i)}
            >
              {p}
            </button>
          ))}
        </nav>
        <button
          className="command"
          onClick={() => setOverlay("Commands")}
          title="Commands"
        >
          <Command /> K
        </button>
      </header>
      {(page === 0 && current) || page === 1 ? (
        <main>
          {page === 0 && (
            <aside>
              <div className="cap">
                Library
                <button title="Refresh folders" onClick={() => scan()}>
                  <RefreshCw className={busy ? "spinning" : ""} />
                </button>
              </div>
              <button
                className={folder === -1 ? "on" : ""}
                onClick={() => choose(-1)}
              >
                <ListMusic />
                All music <em>{lib.tracks.length}</em>
              </button>
              <button
                className={folder === -2 ? "on" : ""}
                onClick={() => choose(-2)}
              >
                <Heart />
                Favorites<em>{favorites.length}</em>
              </button>
              <div className="cap">This device</div>
              {lib.folders.map((f) => (
                <div className="folder" key={f.id}>
                  <button
                    className={folder === f.id ? "on" : ""}
                    onClick={() => choose(f.id)}
                  >
                    <Folder />
                    <span>
                      {f.name}
                      {!f.online && " · offline"}
                    </span>
                  </button>
                  <button
                    title="Remove playlist only"
                    onClick={() => scan(false, f.id)}
                  >
                    <X />
                  </button>
                </div>
              ))}
              <button className="add" onClick={() => scan(true)}>
                <FolderPlus />
                Add folders
              </button>
              <div className="cap">Originals</div>
              <button
                className={folder === 0 ? "on" : ""}
                onClick={() => choose(0)}
              >
                <Disc3 />
                Room Studies
              </button>
              <div className="spacer" />
              <button onClick={() => setOverlay("Shortcuts")}>
                <Keyboard />
                Shortcuts<em>?</em>
              </button>
            </aside>
          )}
          <section className="stage">
            {art && current ? (
              details[1] ? (
                <img alt="Album cover" src={details[1]} />
              ) : (
                <Art id={id} />
              )
            ) : (
              <Scenes
                scene={scene}
                trace={trace}
                bands={bands}
                playing={playing && !!current}
                {...preset}
                fallback={() => setArt(true)}
              />
            )}
            <div className="scene">
              <button onClick={() => setOverlay("Visual presets")}>
                <Settings2 />
                {art ? "Artwork" : scene}
              </button>
              <span />
              <button title="Toggle artwork" onClick={() => setArt(!art)}>
                <Image />
              </button>
              <button
                title="Immersive view"
                onClick={() => navigate(page === 0 ? 1 : 0)}
              >
                <Maximize2 />
              </button>
            </div>
            <div className="caption">
              <div className="tag">
                <i />{" "}
                {playing
                  ? "NOW PLAYING"
                  : position
                    ? "PAUSED"
                    : current
                      ? "READY TO PLAY"
                      : "VISUAL ART"}
              </div>
              <h1>{current ? current.title : scene}</h1>
              <p>
                {current
                  ? current.artist + (current.album ? "  /  " + current.album : "")
                  : "No audio input"}
              </p>
            </div>
          </section>
          {page === 0 && (
            <section className="list">
              <div className="listtitle">
                <h2>{title}</h2>
                <button
                  title="Sort tracks"
                  onClick={() =>
                    setSort(
                      sort === "default"
                        ? "title"
                        : sort === "title"
                          ? "artist"
                          : "default",
                    )
                  }
                >
                  <Ellipsis />
                </button>
              </div>
              <label className="search">
                <Search />
                <input
                  ref={input}
                  placeholder="Find a track"
                  value={q}
                  onChange={(e) => {
                    setQ(e.target.value);
                    setCursor(0);
                  }}
                />
                <kbd>/</kbd>
              </label>
              <div className="cap">
                {tracks.length} tracks{" "}
                <span>{sort === "default" ? "Duration" : "By " + sort}</span>
              </div>
              <div className="rows">
                {tracks.map(row)}
                {!tracks.length && <p>No tracks here yet.</p>}
              </div>
              <div className="queue">
                <div className="cap">
                  Up next <span>{queue.length ? "Queued" : "Playlist"}</span>
                </div>
                {(queue.length
                  ? queue
                  : playlist.slice(
                      playlist.indexOf(id) + 1,
                      playlist.indexOf(id) + 3,
                    )
                ).map((n, i) => {
                  const t = lookup(n);
                  return (
                    t && (
                      <div className="row" key={i}>
                        <button
                          className="song"
                          onClick={() => {
                            start(n, false, queue.length ? i : undefined);
                          }}
                        >
                          <Art id={n} />
                          <span>{t.title}</span>
                        </button>
                        {queue.length > 0 && (
                          <button
                            title="Remove from queue"
                            onClick={() =>
                              setQueue(queue.filter((_, j) => j !== i))
                            }
                          >
                            <X />
                          </button>
                        )}
                      </div>
                    )
                  );
                })}
              </div>
            </section>
          )}
        </main>
      ) : composing ? (
        production ? (
          <Producer
            volume={volume}
            setVolume={setVolume}
            help={() => setOverlay("Shortcuts")}
          />
        ) : (
          <Ensemble
            openProducer={() => navigate(5)}
            volume={volume}
            setVolume={setVolume}
            showHelp={() => setOverlay("Shortcuts")}
          />
        )
      ) : page === 6 ? (
        <Remote volume={volume} />
      ) : page === 2 || page === 3 ? (
        <Studio lab={page === 2} volume={volume} library={lib.tracks} />
      ) : page === 4 ? (
        <Perform tracks={lib.tracks} volume={volume} />
      ) : (
        <div className="loading">Opening your library…</div>
      )}
      {page < 2 && current && (
        <footer>
          <div className="wave">
            <time>{clock(position)}</time>
            <div className="peaks">
              {details[0].map((v, i) => (
                <i
                  key={i}
                  className={i / 360 < position / current.seconds ? "lit" : ""}
                  style={{ height: Math.max(3, v * 100) + "%" }}
                />
              ))}
              <input
                aria-label="Seek"
                type="range"
                min="0"
                max={current.seconds}
                step=".01"
                value={position}
                onChange={(e) => {
                  const v = +e.target.value;
                  if (loaded.current !== null) {
                    setPosition(v);
                    control("seek", v).catch(fail);
                  }
                }}
              />
            </div>
            <time>{clock(current.seconds)}</time>
          </div>
          <div className="transport">
            <div className="format">
              <button title="Favorite" onClick={() => favorite(id)}>
                <Heart
                  fill={favorites.includes(id) ? "currentColor" : "none"}
                />
              </button>
              {current.format} · {current.rate / 1000} kHz
            </div>
            <div className="controls">
              <button
                className={random ? "lit" : ""}
                title="Shuffle"
                onClick={() => setRandom(!random)}
              >
                <Shuffle />
              </button>
              <button title="Previous" onClick={() => skip(-1)}>
                <SkipBack fill="currentColor" />
              </button>
              <button
                className="play"
                title={playing ? "Pause" : "Play"}
                onClick={toggle}
              >
                {playing ? (
                  <Pause fill="currentColor" />
                ) : (
                  <Play fill="currentColor" />
                )}
              </button>
              <button title="Next" onClick={() => skip()}>
                <SkipForward fill="currentColor" />
              </button>
              <button
                className={repeat ? "lit" : ""}
                title="Repeat track"
                onClick={() => setRepeat(!repeat)}
              >
                <Repeat />
              </button>
            </div>
            <div className="volume">
              <button
                title="Mute"
                onClick={() => {
                  const v = volume ? 0 : 0.65;
                  setVolume(v);
                  if (loaded.current !== null) control("volume", v).catch(fail);
                }}
              >
                {volume ? <Volume2 /> : <VolumeX />}
              </button>
              <input
                aria-label="Volume"
                type="range"
                min="0"
                max="1"
                step=".01"
                value={volume}
                onChange={(e) => {
                  setVolume(+e.target.value);
                  if (loaded.current !== null)
                    control("volume", +e.target.value).catch(fail);
                }}
              />
              <button title="Fullscreen" onClick={full}>
                <Maximize2 />
              </button>
            </div>
          </div>
        </footer>
      )}
      {overlay && (
        <div
          className={overlay === "Visual presets" ? "shade editing" : "shade"}
          onClick={() => setOverlay("")}
        >
          <section
            className="dialog"
            role="dialog"
            onClick={(e) => e.stopPropagation()}
          >
            <h2>
              {overlay}
              <button
                autoFocus={composing}
                aria-label="Close dialog"
                onClick={() => setOverlay("")}
              >
                <X />
              </button>
            </h2>
            {overlay === "Commands" ? (
              pages.map((p, i) => (
                <button key={p} onClick={() => navigate(i)}>
                  {p}
                  <kbd>{i + 1}</kbd>
                </button>
              ))
            ) : overlay === "Shortcuts" ? (
              Object.entries(
                composing
                  ? production
                    ? producerShortcuts
                    : ensembleShortcuts
                  : {
                      Space: "Play or pause",
                      "J / K": "Browse tracks",
                      Enter: "Play selection",
                      Q: "Queue selection",
                      "/": "Search",
                      L: "Repeat",
                      F: "Fullscreen",
                      V: "Immersive view",
                      "1–8": "Workspaces",
                      "⌘ / Ctrl + K": "Commands",
                    },
              ).map(([k, v]) => (
                <p key={k}>
                  {v}
                  <kbd>{k}</kbd>
                </p>
              ))
            ) : (
              <>
                <div className="scene-grid">
                  {names.map((name) => (
                    <button
                      aria-pressed={scene === name && !art}
                      key={name}
                      onClick={() => {
                        setScene(name);
                        setArt(false);
                      }}
                    >
                      {name}
                    </button>
                  ))}
                </div>
                <button onClick={() => tweak({ warm: !preset.warm })}>
                  Palette<span>{preset.warm ? "Solar" : "Iris"}</span>
                </button>
                {(["speed", "level", "intensity", "feedback"] as const).map(
                  (key, i) => (
                    <label key={key}>
                      {["Speed", "Response", "Intensity", "Feedback"][i]}
                      <input
                        min={i === 0 ? 0.1 : 0}
                        max={i === 3 ? 1 : 2}
                        step=".05"
                        type="range"
                        value={preset[key]}
                        onChange={(e) => tweak({ [key]: +e.target.value })}
                      />
                    </label>
                  ),
                )}
                <button onClick={() => tweak(defaults)}>Reset {scene}</button>
              </>
            )}
          </section>
        </div>
      )}
      {error && (
        <button className="error" onClick={() => setError("")}>
          {error}
          <X />
        </button>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);

import { useState } from "react";
export function Preview({ page }: { page: number }) {
  const [pattern, setPattern] = useState([
    0, 4, 8, 12, 20, 28, 34, 38, 42, 46, 48, 51, 57, 62,
  ]);
  const [pad, setPad] = useState(0);
  return (
    <section className="preview" key={page}>
      <div className="tag">INTERACTIVE PREVIEW · DEMO DATA</div>
      <h1>
        {["", "", "Sound Lab", "Studio", "Perform", "Spotify Connect"][page]}
      </h1>
      {page === 2 ? (
        <>
          <p>Slice {pad + 1} / Glass · 0.25 s</p>
          <div className="pads">
            {Array.from({ length: 16 }, (_, i) => (
              <button
                key={i}
                className={pad === i ? "hit" : ""}
                onClick={() => setPad(i)}
              >
                {String(i + 1).padStart(2, "0")}
              </button>
            ))}
          </div>
        </>
      ) : page === 3 ? (
        <>
          <p>Glass Garden / Pattern A / 122 BPM</p>
          {["Kick", "Clap", "Shaker", "Glass"].map((n, i) => (
            <div className="line" key={n}>
              {n}
              {Array.from({ length: 16 }, (_, j) => {
                const k = i * 16 + j;
                return (
                  <button
                    key={k}
                    title={n + " " + (j + 1)}
                    className={pattern.includes(k) ? "hit" : ""}
                    onClick={() =>
                      setPattern(
                        pattern.includes(k)
                          ? pattern.filter((a) => a !== k)
                          : [...pattern, k],
                      )
                    }
                  />
                );
              })}
            </div>
          ))}
        </>
      ) : page === 4 ? (
        <>
          <p>Choose a deck to cue a demo track</p>
          <div className="decks">
            {["Glass Garden", "Amber Current"].map((t, i) => (
              <button
                key={i}
                className={pad === i ? "on" : ""}
                onClick={() => setPad(i)}
              >
                Deck {i ? "B" : "A"} · {t}
                <ArtDisc />
              </button>
            ))}
          </div>
        </>
      ) : (
        <>
          <p>
            Remote playback requires a paired Omni host and a Premium device.
            This preview is disconnected.
          </p>
          <details>
            <summary>Playback boundary</summary>
            <p>
              Spotify audio remains on the playback device. Sampling, mixing and
              visualization are unavailable.
            </p>
          </details>
        </>
      )}
    </section>
  );
}
function ArtDisc() {
  return <span className="disc" />;
}

import { useState } from "react";
export function Preview({ page }: { page: number }) {
  const [pad, setPad] = useState(0);
  return (
    <section className="preview" key={page}>
      <div className="tag">INTERACTIVE PREVIEW · DEMO DATA</div>
      <h1>
        {["", "", "Sound Lab", "Studio", "Perform", "Spotify Connect"][page]}
      </h1>
      {page === 4 ? (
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

import { useState } from "react";
export function Preview({ page }: { page: number }) {
  const [pad, setPad] = useState(0);
  return (
    <section className="preview" key={page}>
      <div className="tag">INTERACTIVE PREVIEW · DEMO DATA</div>
      <h1>{["", "", "Sound Lab", "Studio", "Perform"][page]}</h1>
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
      ) : null}
    </section>
  );
}
function ArtDisc() {
  return <span className="disc" />;
}

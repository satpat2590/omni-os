export function Preview({ page }: { page: number }) {
  return (
    <section className="preview" key={page}>
      <div className="tag">INTERACTIVE PREVIEW · DEMO DATA</div>
      <h1>
        {["", "", "Sound Lab", "Studio", "Perform", "Spotify Connect"][page]}
      </h1>
      <p>
        Remote playback requires a paired Omni host and a Premium device. This
        preview is disconnected.
      </p>
      <details>
        <summary>Playback boundary</summary>
        <p>
          Spotify audio remains on the playback device. Sampling, mixing and
          visualization are unavailable.
        </p>
      </details>
    </section>
  );
}

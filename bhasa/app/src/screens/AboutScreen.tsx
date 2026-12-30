export function AboutScreen() {
  return (
    <section aria-labelledby="about-title" className="space-y-5">
      <div>
        <p className="bhasa-cap">Bhasa Studio · v{__BHASA_VERSION__}</p>
        <h1 id="about-title" className="mt-1 text-2xl font-semibold tracking-tight">
          Deterministic Language Learning
        </h1>
      </div>

      <div className="bhasa-card space-y-3 p-6 text-sm leading-relaxed" style={{ color: "var(--ink-muted)" }}>
        <p style={{ color: "var(--ink)" }}>
          Bhasa is Omni OS’s self-hostable, zero-AI language and linguistics studio.
        </p>
        <ul className="list-disc space-y-1.5 pl-5">
          <li>
            <strong>Private by default:</strong> practice history, FSRS scheduling, and mined sentences stay
            in your own Postgres <code>bhasa</code> schema.
          </li>
          <li>
            <strong>Zero runtime AI:</strong> stroke evaluation, morphology drills, FSRS-5 scheduling, and
            graded readers run deterministically without external LLM calls.
          </li>
          <li>
            <strong>No engagement bait:</strong> no hearts, streak penalties, or leaderboards.
          </li>
          <li>
            <strong>Honest progression:</strong> unseen Atma Level Exams remain the sole verified stage gate.
          </li>
        </ul>
      </div>
    </section>
  );
}

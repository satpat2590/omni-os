import { type FormEvent, useState } from "react";
import { type Connection, Offline, pair } from "../api/client";

export function Pair({ suggested, onPaired }: { suggested: string; onPaired: (conn: Connection) => void }) {
  const [bridge, setBridge] = useState(suggested);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onPaired(await pair(bridge, code));
    } catch (failure) {
      setError(
        failure instanceof Offline
          ? "Can't reach the bridge. Check the address. If the bridge uses its own certificate, install its CA on this device first (the owner's invite prints where)."
          : (failure as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="pair">
      <h1>Connect to your Atma</h1>
      <p className="muted">
        On the machine running Atma, the owner runs <code>atma_agent.py invite</code> and reads you a one-time
        pairing code. The code becomes this device's own connection; it is kept only in this browser.
      </p>
      <form onSubmit={submit} className="card stack">
        <label>
          Bridge address
          <input
            name="bridge"
            value={bridge}
            onChange={(e) => setBridge(e.target.value)}
            placeholder="https://my-computer.local:8766"
            autoComplete="url"
            inputMode="url"
            required
          />
        </label>
        <label>
          Pairing code
          <input
            name="code"
            value={code}
            onChange={(e) => setCode(e.target.value.toUpperCase())}
            placeholder="XXXXX-XXXXX"
            autoComplete="one-time-code"
            autoCapitalize="characters"
            spellCheck={false}
            required
          />
        </label>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <button type="submit" disabled={busy}>
          {busy ? "Pairing…" : "Pair this device"}
        </button>
      </form>
    </main>
  );
}

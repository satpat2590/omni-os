import { type FormEvent, useEffect, useState } from "react";
import { type Connection, Offline, openPasskeySession, pair, passkeysEnabled } from "../api/client";

export function Pair({
  suggested,
  onPaired,
  passkeyRequired = false,
  onForget,
}: {
  suggested: string;
  onPaired: (conn: Connection) => void | Promise<void>;
  passkeyRequired?: boolean;
  onForget?: () => void;
}) {
  const [bridge, setBridge] = useState(suggested);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [usePasskeys, setUsePasskeys] = useState(passkeyRequired);

  useEffect(() => {
    if (suggested && !passkeyRequired) void passkeysEnabled().then(setUsePasskeys, () => {});
  }, [suggested, passkeyRequired]);

  async function connect(method: "pair" | "register" | "sign-in") {
    setBusy(true);
    setError(null);
    try {
      const connection =
        method === "pair"
          ? await pair(bridge, code)
          : await openPasskeySession(method === "register" ? code.trim() : undefined);
      await onPaired(connection);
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

  function submit(event: FormEvent) {
    event.preventDefault();
    void connect(usePasskeys ? "register" : "pair");
  }

  return (
    <main className="pair">
      <h1>Connect to your Atma</h1>
      {usePasskeys ? (
        <p className="muted">
          Sign in with your enrolled passkey, or use the owner's one-time invite to enroll a device-bound
          passkey or security key.
        </p>
      ) : (
        <p className="muted">
          On the machine running Atma, the owner runs <code>atma_agent.py invite</code> and reads you a
          one-time pairing code.
        </p>
      )}
      {usePasskeys && (
        <button type="button" disabled={busy} onClick={() => void connect("sign-in")}>
          Sign in with a passkey
        </button>
      )}
      <form onSubmit={submit} className="card stack">
        {!usePasskeys && (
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
        )}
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
          {busy ? "Connecting…" : usePasskeys ? "Enroll a passkey" : "Pair this device"}
        </button>
      </form>
      {onForget && (
        <button type="button" className="quiet" disabled={busy} onClick={onForget}>
          Forget saved data and unsent check-ins
        </button>
      )}
    </main>
  );
}

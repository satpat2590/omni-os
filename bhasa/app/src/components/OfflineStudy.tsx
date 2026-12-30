import { useEffect, useState } from "react";
import { sessionId } from "../lib/lesson";
import { enqueue, flush, importLocal, learner, localScope, pending } from "../lib/outbox";
import type { SessionState } from "../lib/session";
import { bhasaKv } from "../lib/storage";

interface Starter {
  id: string;
  title: string;
  hash: string;
  items: {
    item_id: string;
    kind: string;
    payload: {
      written: string;
      prompt: string;
      accepted: string[];
      title: string;
      translation: string;
      tokens: { surface: string }[];
    };
  }[];
}
declare const __STARTERS__: Starter[];
export function OfflineStudy({ session, refresh }: { session: SessionState; refresh: () => void }) {
  const conn = session.connection;
  const owner = session.diagnostics?.owner_id;
  const scope = conn && owner != null ? learner(conn, owner) : localScope;
  const [count, setCount] = useState(0);
  const [guest, setGuest] = useState(0);
  const [report, setReport] = useState("");
  const [busy, setBusy] = useState(false);
  const [round, setRound] = useState(0);
  const connected = session.phase === "connected";
  useEffect(() => {
    let active = true;
    async function sync() {
      setBusy(false);
      if (round > 0) setReport((previous) => (previous.startsWith("Error") ? "" : previous));
      const rows = await pending(scope);
      if (!active) return;
      setCount(rows.length);
      setGuest((await pending(localScope)).length);
      if (!conn || !connected || !rows.length || scope === localScope || !active) return;
      setBusy(true);
      setReport("");
      try {
        const done = await flush(conn, scope, session.packs);
        if (done && active) {
          setReport(`Synced ${done} saved entries.`);
          refresh();
        }
      } catch (e) {
        if (active) setReport(String(e));
      } finally {
        if (active) {
          setCount((await pending(scope)).length);
          setBusy(false);
        }
      }
    }
    void sync().catch(() => {
      if (active) setReport("Device storage unavailable.");
    });
    window.addEventListener("online", refresh);
    return () => {
      active = false;
      window.removeEventListener("online", refresh);
    };
  }, [scope, conn, connected, session.packs, refresh, round]);
  if (session.phase === "loading") return null;
  if ((conn && owner == null) || (!conn && session.error))
    return <p role="status">Reconnect to verify your study profile before saving practice.</p>;
  return (
    <section className="bhasa-card p-5 space-y-3" aria-label="Device practice">
      <h2 className="bhasa-cap">On this device</h2>
      <p role="status">
        {busy
          ? "Syncing…"
          : count
            ? `${count} pending · ${scope === localScope ? "Local only" : "Saved on device"}`
            : "No pending entries"}{" "}
        {report}
      </p>
      {count > 0 && scope !== localScope && (
        <button type="button" disabled={busy} className="bhasa-btn-ghost" onClick={refresh}>
          Retry sync
        </button>
      )}
      {guest > 0 && scope !== localScope && (
        <button
          type="button"
          disabled={busy}
          className="bhasa-btn-ghost"
          onClick={async () => {
            try {
              await importLocal(scope);
              setRound((n) => n + 1);
            } catch {
              setReport("Import failed. Check device storage.");
            }
          }}
        >
          Import {guest} local entries to {conn?.username ?? conn?.name} on {conn?.bridge}
        </button>
      )}
      <details>
        <summary>Offline starter practice</summary>
        <p className="my-3 text-sm">
          These short exercises work without a host. Local feedback is provisional. The host grades and
          schedules answers when synced.
        </p>
        {__STARTERS__.map((pack) => (
          <Practice
            key={JSON.stringify([scope, pack.id])}
            pack={pack}
            scope={scope}
            changed={() => setRound((n) => n + 1)}
          />
        ))}
      </details>
    </section>
  );
}

function Practice({ pack, scope, changed }: { pack: Starter; scope: string; changed: () => void }) {
  const key = JSON.stringify(["position", scope, pack.hash]);
  const [index, setIndex] = useState<number>();
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState("");
  useEffect(() => {
    let active = true;
    void bhasaKv
      .get<number>(key)
      .then((n) => {
        if (active) setIndex(n ?? 0);
      })
      .catch(() => setFeedback("Cannot access device storage."));
    return () => {
      active = false;
    };
  }, [key]);
  const cards = pack.items.filter((i) => i.kind !== "passage");
  const card = cards[(index ?? 0) % cards.length];
  async function save() {
    if (index === undefined || !card || busy || !answer.trim()) return;
    setBusy(true);
    try {
      const response = answer.trim();
      await enqueue(scope, pack.hash, {
        session_id: sessionId(),
        pack_id: pack.id,
        modality: "practice",
        attempts: [{ item_id: card.item_id, response, hint_used: false }],
      });
      const accepted = card.payload.accepted;
      setFeedback(
        accepted.some((a) => a.toLowerCase() === response.toLowerCase())
          ? "Correct"
          : `Review · ${accepted[0]}`,
      );
      setAnswer("");
      setIndex(index + 1);
      changed();
      await bhasaKv.set(key, index + 1);
    } catch {
      setFeedback("Could not finish saving. Check device storage.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="py-2">
      <summary>Offline · {pack.title}</summary>
      {card && (
        <form
          className="space-y-3 py-3"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <label>
            {card.payload.prompt ?? `Give the meaning · ${card.payload.written}`}
            <input
              className="bhasa-input"
              value={answer}
              maxLength={500}
              required
              disabled={busy || index === undefined}
              onChange={(e) => setAnswer(e.target.value)}
            />
          </label>
          <button type="submit" disabled={busy} className="bhasa-btn-primary">
            Save answer on device
          </button>
        </form>
      )}
      <p role="status">{feedback}</p>
      {pack.items
        .filter((i) => i.kind === "passage")
        .map((p) => {
          const sentence = p.payload.tokens
            .map((t) => t.surface)
            .join(pack.id === "ja" ? "" : " ")
            .replace(/ ।/g, "।");
          return (
            <details key={p.item_id} className="mt-3">
              <summary>{p.payload.title}</summary>
              <p>{sentence}</p>
              <p>{p.payload.translation}</p>
              <button
                type="button"
                className="bhasa-btn-ghost"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await enqueue(scope, pack.hash, {
                      pack_id: pack.id,
                      source_ref: p.item_id,
                      sentence,
                      translation: p.payload.translation,
                    });
                    setFeedback("Reading saved on device.");
                    changed();
                  } catch {
                    setFeedback("Could not save reading.");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Save reading for review
              </button>
            </details>
          );
        })}
    </details>
  );
}

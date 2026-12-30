import { useState } from "react";
import { callAuthed } from "../lib/api";
import type { HostConnection } from "../lib/storage";

interface Token {
  surface: string;
  reading: string;
  gloss: string;
  item_id?: string;
  show_gloss: boolean;
}
interface Passage {
  item_id: string;
  kind: string;
  annotated: { title: string; tokens: Token[]; translation: string };
}
export interface Sentence {
  sentence: string;
  reading: string;
  translation: string;
  source_ref: string;
  pack_id: string;
  target_item_id?: string;
}
interface Saved extends Sentence {
  id: number;
}

export function sentences(tokens: Token[]) {
  const groups: Token[][] = [];
  for (const token of tokens) {
    if (!groups.length || /[。!?।！？.]$/u.test(groups.at(-1)?.at(-1)?.surface ?? "")) groups.push([]);
    groups.at(-1)?.push(token);
  }
  return groups;
}
function join(tokens: Token[], pack: string, key: "surface" | "reading") {
  return tokens
    .map((t) => t[key])
    .join(pack === "ja" ? "" : " ")
    .replace(/ +([।.!?])/gu, "$1");
}
export function Reader({ conn, pack }: { conn: HostConnection; pack: string }) {
  const [passages, setPassages] = useState<Passage[]>([]);
  const [selected, setSelected] = useState(0);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [show, setShow] = useState(true);
  const [word, setWord] = useState<Token>();
  const current = passages[selected];
  async function open() {
    setBusy(true);
    setMessage("");
    try {
      const data = await callAuthed<{ items: Passage[] }>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(pack)}?include_annotated=true`,
      );
      const found = data.items.filter((p) => p.kind === "passage" && p.annotated?.tokens.length);
      setPassages(found);
      setSelected(0);
      setWord(undefined);
      if (!found.length) setMessage("No passages in this pack.");
      const list = await callAuthed<{ items: Saved[] }>(
        conn,
        "GET",
        `/api/bhasa/mined-sentences?pack=${encodeURIComponent(pack)}&limit=100`,
      );
      setSaved(list.items);
    } catch (e) {
      setMessage(String(e));
    } finally {
      setBusy(false);
    }
  }
  async function mine(body: Sentence) {
    setBusy(true);
    setMessage("");
    try {
      const row = await callAuthed<Saved>(conn, "POST", "/api/bhasa/mined-sentences", body);
      setSaved((rows) => [row, ...rows.filter((r) => r.id !== row.id)]);
      setMessage("Saved for review.");
    } catch (e) {
      setMessage(String(e));
    } finally {
      setBusy(false);
    }
  }
  const passage = current?.annotated;
  return (
    <section className="bhasa-card space-y-4 p-6" aria-label="Graded reader">
      <h2 className="bhasa-cap">Graded reader</h2>
      <button className="bhasa-btn-ghost" type="button" disabled={busy} onClick={() => void open()}>
        {current ? "Refresh reader" : "Read a passage"}
      </button>
      <p role="status">{message}</p>
      {passage && current && (
        <>
          <label>
            Passage
            <select
              className="bhasa-input"
              value={selected}
              onChange={(e) => {
                setSelected(Number(e.target.value));
                setWord(undefined);
                setMessage("");
              }}
            >
              {passages.map((p, i) => (
                <option key={p.item_id} value={i}>
                  {p.annotated.title}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} /> Show readings
            and meanings for new words
          </label>
          {sentences(passage.tokens).map((tokens, index) => {
            const sentence = join(tokens, pack, "surface");
            const done = saved.some((s) => s.sentence === sentence);
            const target =
              word && tokens.includes(word) ? word.item_id : tokens.find((t) => t.item_id)?.item_id;
            const source = `${current.item_id}#${index + 1}`;
            let offset = 0;
            return (
              <div className="space-y-2" key={source}>
                <div className="flex flex-wrap items-center gap-1">
                  {tokens.map((t) => {
                    offset += t.surface.length;
                    return (
                      <button
                        type="button"
                        className="rounded p-1 text-lg hover:underline"
                        key={offset}
                        aria-pressed={word === t}
                        onClick={() => setWord(t)}
                      >
                        <span lang={pack}>{t.surface}</span>
                        {show && t.show_gloss && (
                          <span className="block text-xs">
                            {t.reading} {t.gloss}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
                <button
                  className="bhasa-btn-ghost text-xs"
                  type="button"
                  disabled={done || busy || !conn.permissions.includes("manage")}
                  onClick={() =>
                    void mine({
                      sentence,
                      pack_id: pack,
                      reading: join(tokens, pack, "reading"),
                      source_ref: source,
                      translation: passage.translation,
                      target_item_id: target,
                    })
                  }
                >
                  {done ? "Saved" : "Save sentence"}
                </button>
              </div>
            );
          })}
          {!conn.permissions.includes("manage") && <p>Saving sentences needs manage access.</p>}
          {word && (
            <p role="status">
              {word.surface} · {word.reading} · {word.gloss}
            </p>
          )}
          <details key={current.item_id}>
            <summary>Passage translation</summary>
            {passage.translation}
          </details>
        </>
      )}
      {!!saved.length && (
        <div className="space-y-3">
          <h3 className="bhasa-cap">Review saved sentences</h3>
          {saved.map((s) => (
            <details key={s.id}>
              <summary lang={pack}>{s.sentence}</summary>
              <p>{s.reading}</p>
              <p>Passage context · {s.translation}</p>
              <small>{s.source_ref}</small>
            </details>
          ))}
        </div>
      )}
    </section>
  );
}

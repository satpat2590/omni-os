import { useCallback, useEffect, useRef, useState } from "react";
import { callAuthed, OfflineError } from "../lib/api";
import { sessionId } from "../lib/lesson";
import { enqueue, pending } from "../lib/outbox";
import { bhasaKv, type HostConnection } from "../lib/storage";

interface Token {
  surface: string;
  reading: string;
  gloss: string;
  item_id?: string;
  show_gloss: boolean;
}
interface PassageQuestion {
  prompt: string;
  accepted: string[];
}
interface Passage {
  item_id: string;
  kind: string;
  payload?: { questions?: PassageQuestion[] };
  annotated: {
    title: string;
    tokens: Token[];
    translation: string;
    questions?: PassageQuestion[];
  };
}
interface ComprehensionReceipt {
  correct_count: number;
  results: { item_id: string; correct: boolean; expected: string | null }[];
}

function normalizeComprehensionAnswer(text: string): string {
  return text
    .normalize("NFKC")
    .trim()
    .toLowerCase()
    .replace(/[。．.!?！？、,]+$/gu, "");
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
  id: number | string;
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
export function Reader({
  conn,
  pack,
  backup,
  onQueued,
  onSaved,
  dharmaTaskId,
  filterItemIds,
  autoOpen = false,
}: {
  conn: HostConnection;
  pack: string;
  backup?: { scope: string; hash: string };
  onQueued?: () => void;
  onSaved?: () => void;
  dharmaTaskId?: number;
  filterItemIds?: string[];
  autoOpen?: boolean;
}) {
  const cacheKey = JSON.stringify(["reader", backup?.scope, pack, backup?.hash]);
  const [allPassages, setAllPassages] = useState<Passage[]>([]);
  const [selected, setSelected] = useState(0);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [show, setShow] = useState(true);
  const [word, setWord] = useState<Token>();
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const [comprehension, setComprehension] = useState<ComprehensionReceipt | null>(null);
  const autoOpenedRef = useRef(false);
  const filterSet = filterItemIds?.length ? new Set(filterItemIds) : null;
  const passages = filterSet ? allPassages.filter((p) => filterSet.has(p.item_id)) : allPassages;
  const current = passages[selected] ?? passages[0];
  const open = useCallback(async () => {
    setBusy(true);
    setMessage("");
    try {
      const data = await callAuthed<{ items: Passage[] }>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(pack)}?include_annotated=true`,
      );
      const found = data.items.filter((p) => p.kind === "passage" && p.annotated?.tokens.length);
      setAllPassages(found);
      setSelected(0);
      setWord(undefined);
      setAnswers({});
      setComprehension(null);
      if (!found.length) setMessage("No stories in this language yet.");
      const list = await callAuthed<{ items: Saved[] }>(
        conn,
        "GET",
        `/api/bhasa/mined-sentences?pack=${encodeURIComponent(pack)}&limit=100`,
      );
      setSaved(list.items);
      if (backup) await bhasaKv.set(cacheKey, { passages: found, saved: list.items });
    } catch (e) {
      if (backup && e instanceof OfflineError) {
        try {
          const cache = await bhasaKv.get<{ passages: Passage[]; saved: Saved[] }>(cacheKey);
          if (cache) {
            const notes = [...cache.saved];
            for (const row of await pending(backup.scope)) {
              const note = row.payload;
              if (
                "sentence" in note &&
                note.pack_id === pack &&
                row.hash === backup.hash &&
                !notes.some((n) => n.sentence === note.sentence)
              ) {
                notes.push({ ...note, id: row.id, reading: note.reading ?? "" });
              }
            }
            setAllPassages(cache.passages);
            setSaved(notes);
            setMessage("Offline · saved copy");
            return;
          }
        } catch {
          setMessage("Could not load cached reading.");
          return;
        }
      }
      setMessage(String(e));
    } finally {
      setBusy(false);
    }
  }, [backup, cacheKey, conn, pack]);

  useEffect(() => {
    if (autoOpen && !autoOpenedRef.current && allPassages.length === 0) {
      autoOpenedRef.current = true;
      void open();
    }
  }, [allPassages.length, autoOpen, open]);
  async function mine(body: Sentence) {
    setBusy(true);
    setMessage("");
    try {
      const row = await callAuthed<Saved>(conn, "POST", "/api/bhasa/mined-sentences", body);
      const next = [row, ...saved.filter((r) => r.sentence !== row.sentence)];
      setSaved(next);
      if (backup) await bhasaKv.set(cacheKey, { passages: allPassages, saved: next });
      setMessage("Saved for review.");
    } catch (e) {
      if (backup && e instanceof OfflineError) {
        try {
          const note = await enqueue(backup.scope, backup.hash, body);
          setSaved((rows) => [{ ...body, id: note.id }, ...rows]);
          setMessage("Saved on device. Reconnect to sync.");
          onQueued?.();
        } catch {
          setMessage("Could not save on device. Check available storage.");
        }
      } else setMessage(String(e));
    } finally {
      setBusy(false);
    }
  }
  async function checkUnderstanding(questions: PassageQuestion[]) {
    if (!current || !questions.length || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const receipt = await callAuthed<ComprehensionReceipt>(conn, "POST", "/api/bhasa/sessions", {
        session_id: sessionId(),
        pack_id: pack,
        dharma_task_id: dharmaTaskId,
        modality: "reading",
        attempts: questions.map((_, qi) => ({
          item_id: current.item_id,
          form_id: String(qi),
          response: (answers[qi] ?? "").trim(),
        })),
      });
      let missingServerKey = false;
      const normalizedResults = receipt.results.map((res, qi) => {
        if (res.expected !== null && res.expected !== undefined) return res;
        const accepted = questions[qi]?.accepted ?? [];
        if (!accepted.length) return res;
        missingServerKey = true;
        const norm = normalizeComprehensionAnswer(answers[qi] ?? "");
        const localCorrect = accepted.some((a) => normalizeComprehensionAnswer(a) === norm);
        return {
          ...res,
          correct: localCorrect,
          expected: accepted[0] ?? null,
        };
      });
      const correctCount = missingServerKey
        ? normalizedResults.filter((r) => r.correct).length
        : receipt.correct_count;
      setComprehension({ correct_count: correctCount, results: normalizedResults });
      setMessage(
        missingServerKey
          ? `Checked locally (${correctCount} of ${normalizedResults.length} correct) — host bridge returned no answer key.`
          : `Reading check saved · ${correctCount} of ${normalizedResults.length} correct.`,
      );
      onSaved?.();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "Could not save reading check.");
    } finally {
      setBusy(false);
    }
  }
  const passage = current?.annotated;
  const questions = passage?.questions ?? current?.payload?.questions ?? [];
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
                setAnswers({});
                setComprehension(null);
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
          {questions.length > 0 && conn.permissions.includes("confirm") && (
            <form
              className="space-y-3 border-t border-current/10 pt-4"
              onSubmit={(e) => {
                e.preventDefault();
                void checkUnderstanding(questions);
              }}
            >
              <h3 className="bhasa-cap">Comprehension check</h3>
              {questions.map((q, qi) => {
                const res = comprehension?.results[qi];
                return (
                  <label key={q.prompt} className="block space-y-1 text-sm">
                    <span>{q.prompt}</span>
                    <input
                      type="text"
                      required
                      maxLength={200}
                      className="bhasa-input"
                      value={answers[qi] ?? ""}
                      onChange={(e) => {
                        setAnswers((prev) => ({ ...prev, [qi]: e.target.value }));
                        if (comprehension) setComprehension(null);
                      }}
                    />
                    {res && (
                      <span className="block text-xs">
                        {res.correct
                          ? "Correct"
                          : (res.expected ?? q.accepted?.[0])
                            ? `Expected: ${res.expected ?? q.accepted?.[0]}`
                            : "Answer key unavailable for this question."}
                      </span>
                    )}
                  </label>
                );
              })}
              <button type="submit" disabled={busy} className="bhasa-btn-primary text-xs">
                {busy ? "Checking…" : "Check understanding"}
              </button>
            </form>
          )}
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

import "./Reader.css";
import { Bookmark, BookOpen, Check, Eye, Headphones, Pause, Play, Volume2, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { callAuthed, OfflineError } from "../lib/api";
import { sessionId } from "../lib/lesson";
import { enqueue, pending } from "../lib/outbox";
import { bhasaKv, type HostConnection } from "../lib/storage";
import { DharmaSyncPanel, type DharmaTask } from "./StudyContext";
import { useNarration } from "./useNarration";

interface Token {
  surface: string;
  reading: string;
  gloss: string;
  item_id?: string;
  show_gloss: boolean;
}
// Keep the full translation hidden until the learner asks for it.
const coverTitles: Record<string, [string, string]> = {
  "ja/passage.asagohan": ["朝ごはん", "Breakfast"],
  "ja/passage.asagohan_kana": ["あさごはん", "Breakfast"],
  "ja/passage.toshokan_kana": ["としょかんで べんきょう", "Studying at the library"],
  "ja/passage.katakana_cafe": ["コーヒーと パン", "Coffee and bread"],
  "ja/passage.toshokan_benkyou": ["図書館で べんきょう", "Studying at the library"],
  "ja/passage.eki_de_matsu": ["電車を待つ", "Waiting for the train"],
  "hi/passage.subah_ki_chai": ["सुबह की चाय", "Morning tea"],
  "hi/passage.ghar_par_padhai": ["घर पर पढ़ाई", "Studying at home"],
  "hi/passage.bazaar_jaana": ["दोस्त के साथ योजना", "Plans with a friend"],
};
const punctuation = /^[。!?।！？.、,]+$/u;
interface PassageQuestion {
  prompt: string;
  accepted: string[];
}
interface Passage {
  item_id: string;
  kind: string;
  level?: string;
  asset_url?: string;
  payload?: { questions?: PassageQuestion[]; audio_file?: string };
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
  dharmaTaskTitle,
  soulTreeNode,
  alreadyCheckedIn = false,
  onDharmaCheckedIn,
  onTaskLinked,
  onSessionSaved,
  filterItemIds,
  autoOpen = false,
}: {
  conn: HostConnection;
  pack: string;
  backup?: { scope: string; hash: string };
  onQueued?: () => void;
  onSaved?: () => void;
  dharmaTaskId?: number;
  dharmaTaskTitle?: string;
  soulTreeNode?: string | null;
  alreadyCheckedIn?: boolean;
  onDharmaCheckedIn?: (taskId: number) => void;
  onTaskLinked?: (task: DharmaTask) => void;
  onSessionSaved?: (sessionId: string) => void;
  filterItemIds?: string[];
  autoOpen?: boolean;
}) {
  const cacheKey = JSON.stringify(["reader", backup?.scope, pack, backup?.hash]);
  const [allPassages, setAllPassages] = useState<Passage[]>([]);
  const [selected, setSelected] = useState(0);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const audio = useNarration(conn, pack);
  const [view, setView] = useState<"library" | "read" | "saved" | "quiz">("library");
  const [show, setShow] = useState(true);
  const [readings, setReadings] = useState(true);
  const [translations, setTranslations] = useState(false);
  const [translated, setTranslated] = useState<number>();
  const [completed, setCompleted] = useState<string[]>([]);
  function go(next: typeof view) {
    audio.stop();
    setWord(undefined);
    setTranslated(undefined);
    setMessage("");
    setView(next);
  }
  const [word, setWord] = useState<Token>();
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const [comprehension, setComprehension] = useState<ComprehensionReceipt | null>(null);
  const [lastSessionId, setLastSessionId] = useState<string>("");
  const [createdTask, setCreatedTask] = useState<DharmaTask | null>(null);
  const autoOpenedRef = useRef(false);
  const filterSet = filterItemIds?.length ? new Set(filterItemIds) : null;
  const passages = filterSet ? allPassages.filter((p) => filterSet.has(p.item_id)) : allPassages;
  const current = passages[selected] ?? passages[0];
  const open = useCallback(async () => {
    setBusy(true);
    setMessage("");
    try {
      const data = await callAuthed<{
        items: Passage[];
        known_item_ids?: string[];
        learned_item_ids?: string[];
      }>(conn, "GET", `/api/bhasa/packs/${encodeURIComponent(pack)}?include_annotated=true`);
      const found = data.items.filter((p) => p.kind === "passage" && p.annotated?.tokens.length);
      setCompleted(data.learned_item_ids ?? data.known_item_ids ?? []);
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
      const sid = sessionId();
      const receipt = await callAuthed<ComprehensionReceipt>(conn, "POST", "/api/bhasa/sessions", {
        session_id: sid,
        pack_id: pack,
        dharma_task_id: dharmaTaskId ?? createdTask?.id,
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
      if (correctCount === questions.length) setCompleted((ids) => [...ids, current.item_id]);
      setLastSessionId(sid);
      onSessionSaved?.(sid);
      onSaved?.();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "Could not save reading check.");
    } finally {
      setBusy(false);
    }
  }
  const passage = current?.annotated;
  const questions = passage?.questions ?? current?.payload?.questions ?? [];
  const groups = sentences(passage?.tokens ?? []);
  const lines = groups.map((tokens) => join(tokens, pack, "surface"));
  const canSave = conn.permissions.includes("manage");
  const playing = audio.active !== null && audio.active >= 0;
  const file = current?.payload?.audio_file;
  const recording =
    current?.asset_url ??
    (file && /^audio\/[a-z0-9_.-]+\.wav$/i.test(file)
      ? `/api/bhasa/packs/${encodeURIComponent(pack)}/assets/${file}`
      : undefined);
  return (
    <section className="storytime space-y-5" aria-label="Graded reader">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          className="bhasa-btn-ghost"
          aria-pressed={view === "library"}
          onClick={() => go("library")}
        >
          <BookOpen size={16} />
          Story Library
        </button>
        <button
          type="button"
          className="bhasa-btn-ghost"
          aria-pressed={view === "saved"}
          onClick={() => go("saved")}
        >
          <Bookmark size={16} />
          Saved ({saved.length})
        </button>
      </div>
      {audio.error && (
        <p role="alert" className="bhasa-card p-3 text-sm">
          {audio.error}
        </p>
      )}
      {message && (
        <p className="bhasa-card p-3 text-sm" role="status">
          {message}
        </p>
      )}
      {view === "library" && (
        <>
          {!current && (
            <button className="bhasa-btn-primary" type="button" disabled={busy} onClick={() => void open()}>
              {busy ? "Loading stories…" : "Read a passage"}
            </button>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            {passages.map((story, i) => {
              const count = sentences(story.annotated.tokens).length;
              const cover = coverTitles[`${pack}/${story.item_id}`];
              return (
                <button
                  key={story.item_id}
                  type="button"
                  className="story-cover"
                  onClick={() => {
                    setSelected(i);
                    setAnswers({});
                    setComprehension(null);
                    go("read");
                  }}
                >
                  <span className="flex items-center justify-between text-xs font-semibold uppercase tracking-widest">
                    {story.level} · {count} {count === 1 ? "sentence" : "sentences"}
                    <Headphones size={18} aria-label={story.asset_url ? "Recorded audio" : "Device voice"} />
                  </span>
                  <span className="block text-2xl font-bold" lang={pack}>
                    {cover?.[0] ?? story.annotated.title}
                  </span>
                  {cover && <span className="block text-sm">{cover[1]}</span>}
                  {completed.includes(story.item_id) && (
                    <span className="flex items-center gap-1 text-xs">
                      <Check size={14} />
                      Completed
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </>
      )}
      {view === "saved" && (
        <div className="space-y-3">
          <h2 className="text-xl font-semibold">Saved sentences</h2>
          {!saved.length && <p>Bookmark a sentence while reading to revisit it here.</p>}
          {saved.map((s) => (
            <article className="bhasa-card space-y-2 p-5" key={s.id}>
              <button
                type="button"
                className="float-right bhasa-btn-ghost"
                aria-label="Listen to saved sentence"
                onClick={() => audio.play([s.sentence], -1)}
              >
                <Volume2 size={17} />
              </button>
              <p className="text-xl" lang={pack}>
                {s.sentence}
              </p>
              <p>{s.reading}</p>
              <p className="text-sm">{s.translation}</p>
            </article>
          ))}
        </div>
      )}
      {view === "read" && current && passage && (
        <article className="story-page bhasa-card space-y-5 p-4 sm:p-8">
          <h2 className="text-2xl font-semibold" lang={pack}>
            {passage.title}
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="bhasa-btn-primary"
              onClick={() => (playing ? audio.toggle() : audio.play(lines, 0, recording))}
            >
              {playing && !audio.paused ? <Pause size={16} /> : <Play size={16} />}
              {playing ? (audio.paused ? "Resume" : "Pause") : "Play Story"}
            </button>
            <button type="button" className="bhasa-btn-ghost" onClick={audio.changeRate}>
              {audio.rate === 1 ? "1.0×" : "0.75×"}
            </button>
            {playing && (
              <button className="bhasa-btn-ghost" type="button" onClick={audio.stop}>
                Stop
              </button>
            )}
          </div>
          <fieldset className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
            <legend className="bhasa-cap mb-2">Reading aids</legend>
            <label>
              <input type="checkbox" checked={readings} onChange={(e) => setReadings(e.target.checked)} />{" "}
              Readings
            </label>
            <label>
              <input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} /> New word
              meanings
            </label>
            <label>
              <input
                type="checkbox"
                checked={translations}
                onChange={(e) => setTranslations(e.target.checked)}
              />{" "}
              Translation
            </label>
          </fieldset>
          {!canSave && <p>Saving sentences needs manage access.</p>}
          {groups.map((tokens, index) => {
            const sentence = join(tokens, pack, "surface");
            const done = saved.some((s) => s.sentence === sentence);
            const source = `${current.item_id}#${index + 1}`;
            const picked = word && tokens.includes(word) ? word : undefined;
            const save = () =>
              void mine({
                sentence,
                pack_id: pack,
                reading: join(tokens, pack, "reading"),
                source_ref: source,
                translation: passage.translation,
                target_item_id: picked?.item_id ?? tokens.find((t) => t.item_id)?.item_id,
              });
            let offset = 0;
            return (
              <div
                key={source}
                className="story-line"
                aria-current={audio.active === index ? "step" : undefined}
              >
                <div lang={pack} className="flex flex-wrap items-baseline gap-1">
                  {tokens.map((t, i) => {
                    offset += t.surface.length;
                    if (punctuation.test(t.surface) && i > 0) return null;
                    const next = tokens[i + 1]?.surface ?? "";
                    return (
                      <button
                        type="button"
                        className="story-word"
                        key={offset}
                        aria-label={t.surface}
                        aria-pressed={picked === t}
                        onClick={() => setWord(t === picked ? undefined : t)}
                      >
                        {readings && t.reading && t.reading !== t.surface ? (
                          <ruby>
                            {t.surface}
                            <rt>{t.reading}</rt>
                          </ruby>
                        ) : (
                          t.surface
                        )}
                        {punctuation.test(next) && next}
                        {show && t.show_gloss && t.gloss && (
                          <span lang="en" className="block text-xs">
                            {t.gloss}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
                <div className="mt-2 flex justify-end gap-1">
                  <button
                    type="button"
                    aria-label={`Play sentence ${index + 1}`}
                    onClick={() => audio.play([sentence], index)}
                  >
                    <Volume2 size={17} />
                  </button>
                  {passage.translation && (
                    <button
                      type="button"
                      aria-label="Show passage translation"
                      aria-pressed={translated === index}
                      onClick={() => setTranslated(translated === index ? undefined : index)}
                    >
                      <Eye size={17} />
                    </button>
                  )}
                  <button
                    type="button"
                    aria-label={done ? "Saved" : "Save sentence"}
                    disabled={done || busy || !canSave}
                    onClick={save}
                  >
                    {done ? <Check size={17} /> : <Bookmark size={17} />}
                  </button>
                </div>
                {translated === index && !translations && (
                  <p className="text-sm">Passage · {passage.translation}</p>
                )}
                {picked && (
                  <aside className="word-note">
                    <button
                      className="float-right"
                      type="button"
                      aria-label="Close lookup"
                      onClick={() => setWord(undefined)}
                    >
                      <X size={17} />
                    </button>
                    <strong lang={pack}>
                      {picked.surface} · {picked.reading}
                    </strong>
                    <p>{picked.gloss}</p>
                    <div className="mt-2 flex gap-2">
                      <button
                        className="bhasa-btn-ghost"
                        type="button"
                        aria-label="Speak word"
                        onClick={() => audio.play([picked.surface], -1)}
                      >
                        <Volume2 size={16} />
                      </button>
                      <button
                        type="button"
                        className="bhasa-btn-ghost"
                        disabled={done || busy || !canSave}
                        onClick={save}
                      >
                        {done ? "Saved" : "Save in context"}
                      </button>
                    </div>
                  </aside>
                )}
              </div>
            );
          })}
          {translations && <p>{passage.translation}</p>}
          {questions.length > 0 && conn.permissions.includes("confirm") && (
            <button type="button" className="bhasa-btn-primary" onClick={() => go("quiz")}>
              Finished reading → Check understanding
            </button>
          )}
        </article>
      )}
      {view === "quiz" && current && (
        <>
          <button type="button" className="bhasa-btn-ghost" onClick={() => go("read")}>
            Back to story
          </button>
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
                <label key={q.prompt} className="bhasa-card block space-y-3 p-5 text-base">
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
                    <span
                      className="block text-sm font-semibold"
                      style={{ color: res.correct ? "var(--lime)" : "var(--accent-amber)" }}
                    >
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
            <button type="submit" disabled={busy || !!comprehension} className="bhasa-btn-primary text-xs">
              {busy ? "Checking…" : "Check understanding"}
            </button>
          </form>
          {comprehension && (
            <DharmaSyncPanel
              conn={conn}
              pack={pack}
              sessionId={lastSessionId}
              summary={`Reading · ${passage?.title ?? current.item_id} (${comprehension.correct_count}/${comprehension.results.length} correct)`}
              linkedTaskId={dharmaTaskId ?? createdTask?.id}
              linkedTaskTitle={dharmaTaskTitle ?? createdTask?.title}
              soulTreeNode={soulTreeNode}
              defaultTaskTitle={`Practice ${passage?.title ?? current.item_id}`}
              alreadyCheckedIn={alreadyCheckedIn}
              onCheckedIn={(taskId) => {
                onDharmaCheckedIn?.(taskId);
                onSaved?.();
              }}
              onTaskLinked={(task) => {
                setCreatedTask(task);
                onTaskLinked?.(task);
                onSaved?.();
              }}
            />
          )}
        </>
      )}
    </section>
  );
}

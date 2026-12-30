import { useEffect, useState } from "react";
import { type BhasaErrorProfile, callAuthed } from "../lib/api";
import type { HostConnection } from "../lib/storage";

interface Task {
  id: number;
  title: string;
  is_active: boolean;
  soul_tree_paths?: { path: string[] }[];
}
interface Exam {
  id: string;
  language: string;
  levels: { id: string; latest?: { passed: boolean } | null }[];
}
export function TaskPicker({ conn, choose }: { conn: HostConnection; choose: (id?: number) => void }) {
  const [tasks, setTasks] = useState<Task[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function load() {
    setBusy(true);
    try {
      const list = await callAuthed<Task[]>(conn, "GET", "/api/tasks");
      setTasks(
        list.filter(
          (t) =>
            t.is_active &&
            t.soul_tree_paths?.some((p) => p.path.some((k) => k.toLowerCase() === "languages")),
        ),
      );
      setError(false);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  return tasks ? (
    tasks.length ? (
      <label className="block text-sm">
        Dharma task
        <select className="bhasa-input mt-1" onChange={(e) => choose(Number(e.target.value) || undefined)}>
          <option value="">Practice without a task</option>
          {tasks.map((t) => (
            <option key={t.id} value={t.id}>
              {t.title}
            </option>
          ))}
        </select>
      </label>
    ) : (
      <p>No active language tasks. You can practice independently.</p>
    )
  ) : (
    <div>
      {error && <p role="status">Dharma unavailable. You can still practice.</p>}
      <button type="button" className="bhasa-btn-ghost" disabled={busy} onClick={() => void load()}>
        {busy ? "Checking…" : "Link a Dharma task"}
      </button>
    </div>
  );
}

export function StudyContext({
  conn,
  pack,
  profile,
  refresh,
}: {
  conn: HostConnection;
  pack: string;
  profile: BhasaErrorProfile | null;
  refresh: () => void;
}) {
  const [exams, setExams] = useState<Exam[]>();
  const [failed, setFailed] = useState(false);
  const ready = profile?.exam_readiness_hint.filter((h) => h.pack_id === pack && h.ready_for_atma_exam) ?? [];
  const eligible = ready.length > 0;
  useEffect(() => {
    if (!eligible) return;
    let active = true;
    function load() {
      callAuthed<Exam[]>(conn, "GET", "/api/exams")
        .then((list) => {
          if (active) {
            setExams(list);
            setFailed(false);
          }
        })
        .catch(() => {
          if (active) setFailed(true);
        });
    }
    function resume() {
      load();
      refresh();
    }
    load();
    window.addEventListener("focus", resume);
    return () => {
      active = false;
      window.removeEventListener("focus", resume);
    };
  }, [conn, eligible, refresh]);
  const pins = profile?.active_pins?.filter((p) => p.pack_id === pack) ?? [];
  const errors = profile?.top_error_tags?.filter((p) => p.pack_id === pack) ?? [];
  if (!eligible && !pins.length && !errors.length) return null;
  return (
    <section className="bhasa-card space-y-3 p-6">
      <h2 className="bhasa-cap">Study focus</h2>
      {pins.map((p) => (
        <p key={p.pin_id}>
          Pinned · {p.target_id} {p.reason && `— ${p.reason}`}
        </p>
      ))}
      {errors.map((e) => (
        <p key={e.tag}>
          Review · {e.tag.replaceAll("_", " ")} ({e.count})
        </p>
      ))}
      {eligible && <p>Only Atma exams verify progression. Practice records participation.</p>}
      {eligible &&
        (failed ? (
          <p>Atma exams unavailable. Reconnect and refresh to try again.</p>
        ) : !exams ? (
          <p>Checking exams…</p>
        ) : (
          ready.map((h) => {
            const exam = exams.find((e) => e.language === pack && e.levels.some((l) => l.id === h.level));
            if (!exam) return <p key={h.level}>No matching Atma exam for {h.level} yet.</p>;
            const params = new URLSearchParams({ exam: exam.id, level: h.level });
            const latest = exam.levels.find((l) => l.id === h.level)?.latest;
            return (
              <div key={h.level}>
                {latest && <p>Latest exam · {latest.passed ? "Passed" : "Not passed yet"}</p>}
                <a
                  className="bhasa-btn-primary"
                  target="_blank"
                  rel="noreferrer"
                  href={`${conn.bridge}/app/#/exams?${params}`}
                >
                  Open {h.level.toUpperCase()} in Atma Exams
                </a>
              </div>
            );
          })
        ))}
    </section>
  );
}

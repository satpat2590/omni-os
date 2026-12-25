import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Connection, can, type Exam, type ExamOffer, type ExamSession } from "../api/client";
import { findVoice } from "../speech";
import { Result, Sitting } from "./Exams";

const POLL_MS = 10_000;

function title(offer: ExamOffer): string {
  if (offer.kind === "placement") return `${offer.exam_name} placement test`;
  if (offer.kind === "level") return `${offer.exam_name}: ${offer.level_name} exam`;
  return `${offer.exam_name}: ${offer.skill_name} check, ${offer.level_name}`;
}

const LATER = "atma-exam-offers-later";

function putOff(): string[] {
  try {
    return JSON.parse(sessionStorage.getItem(LATER) ?? "[]") as string[];
  } catch {
    return [];
  }
}

/** Typing somewhere, or another dialog is up: a window opening now would take the next keystroke. */
function occupied(): boolean {
  return (
    document.activeElement?.matches("input, textarea, select, [contenteditable='true']") === true ||
    document.querySelector("[role='dialog'], dialog[open]") !== null
  );
}

/** A guide's offer to sit an exam. Yes opens the exam right here; the bridge asks and grades it.
 *
 * It opens by itself once, and only when the owner isn't in the middle of something (`occupiedApp`, a
 * focused field, another dialog). Otherwise, and after Escape, it waits as a button. */
export function ExamOfferDialog({
  conn,
  occupiedApp = false,
  onFinished,
  onLeft,
}: {
  conn: Connection;
  occupiedApp?: boolean;
  onFinished: () => void;
  onLeft?: () => void;
}) {
  const [waiting, setWaiting] = useState<ExamOffer | null>(null);
  // What the window shows. Polling never touches it, so the owner answers the offer they read.
  const [offer, setOffer] = useState<ExamOffer | null>(null);
  const [gone, setGone] = useState(false);
  const [later, setLater] = useState<string[]>(putOff);
  const [exam, setExam] = useState<Exam | null>(null);
  const [session, setSession] = useState<ExamSession | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const answered = useRef(new Set<string>()); // a slow poll must not bring one back
  const canSit = can(conn, "confirm");
  const shown = offer !== null;

  const look = useCallback(async () => {
    if (document.hidden) return null;
    try {
      const open =
        (await api.listExamOffers(conn)).find((o) => o.status === "open" && !answered.current.has(o.id)) ??
        null;
      setWaiting(open);
      return { open };
    } catch {
      return null; // Offline, or a bridge older than offers: nothing new to show.
    }
  }, [conn]);

  useEffect(() => {
    if (!canSit || shown) return;
    void look();
    const timer = window.setInterval(() => void look(), POLL_MS);
    document.addEventListener("visibilitychange", look);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", look);
    };
  }, [canSit, shown, look]);

  const postpone = useCallback((id: string) => {
    setLater((ids) => {
      const next = ids.includes(id) ? ids : [...ids, id].slice(-20);
      try {
        sessionStorage.setItem(LATER, JSON.stringify(next));
      } catch {
        // Private mode: remembered until the app reloads.
      }
      return next;
    });
  }, []);

  useEffect(() => {
    if (!waiting || shown || later.includes(waiting.id)) return;
    if (occupiedApp || occupied()) postpone(waiting.id);
    else setOffer(waiting);
  }, [waiting, shown, later, occupiedApp, postpone]);

  useEffect(() => {
    if (!shown) return;
    dialog.current?.showModal?.();
    heading.current?.focus(); // not a button: a stray Enter must not answer
  }, [shown]);

  if (!offer) {
    if (!waiting || occupiedApp || !later.includes(waiting.id)) return null;
    return (
      <button
        type="button"
        className="sanctuary-btn-primary fixed right-4 bottom-20 z-30 md:bottom-6"
        onClick={() => setOffer(waiting)}
      >
        {waiting.from} offers an exam
      </button>
    );
  }

  const run = async (call: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await call();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const close = () => {
    if (session) onLeft?.();
    setWaiting(null);
    setOffer(null);
    setGone(false);
    setSession(null);
    setExam(null);
    setError(null);
  };

  const answer = (call: () => Promise<void>) =>
    run(async () => {
      try {
        await call();
        answered.current.add(offer.id);
      } catch (err) {
        const now = await look();
        if (now && now.open?.id !== offer.id) setGone(true);
        throw err;
      }
    });

  const moved = (next: ExamSession) => {
    setSession(next);
    if (next.status !== "open") onFinished();
  };

  const accept = () =>
    answer(async () => {
      const found = (await api.listExams(conn)).find((e) => e.id === offer.exam);
      if (!found) throw new Error("This exam is no longer available.");
      const audio = !found.speech || (await findVoice(found.speech)) !== null;
      const reply = await api.replyToExamOffer(conn, offer.id, { accept: true, audio });
      setExam(found);
      setSession(reply.session ?? null);
    });

  const decline = () =>
    answer(async () => {
      await api.replyToExamOffer(conn, offer.id, { accept: false, audio: true });
      close();
    });

  return (
    <dialog
      ref={dialog}
      open={!("showModal" in HTMLDialogElement.prototype) || undefined}
      aria-label={session ? "Exam" : "Exam offer"}
      className="sanctuary-card m-auto max-h-[90vh] w-[min(46rem,94vw)] overflow-y-auto p-6 backdrop:bg-black/60"
      style={{ color: "var(--ink-primary)" }}
      onCancel={(event) => {
        // Escape means later, never no: the offer waits, and an exam in progress keeps its place.
        event.preventDefault();
        if (busy) return;
        if (!session) postpone(offer.id);
        close();
      }}
    >
      {error && (
        <p role="alert" className="mb-4 text-sm" style={{ color: "var(--accent-rose)" }}>
          {error}
        </p>
      )}
      {session && exam ? (
        session.status === "open" ? (
          <Sitting
            exam={exam}
            session={session}
            busy={busy}
            onAnswer={(position, response) =>
              run(async () => moved(await api.answerExam(conn, session.id, { position, response })))
            }
            onStop={() => run(async () => moved(await api.stopExam(conn, session.id)))}
            onLeave={close}
          />
        ) : (
          <Result exam={exam} session={session} onClose={close} />
        )
      ) : (
        <>
          <p className="studio-cap">{offer.from} offers an exam</p>
          <h2 ref={heading} tabIndex={-1} className="mt-1 text-xl font-semibold outline-none">
            {title(offer)}
          </h2>
          {offer.reason && <p className="mt-3">{offer.reason}</p>}
          <p className="mt-3 text-sm" style={{ color: "var(--ink-secondary)" }}>
            {offer.kind === "placement"
              ? `Starts with ${offer.questions} questions and moves up while you pass.`
              : `${offer.questions} questions.`}
            {offer.task && ` For “${offer.task}”.`}
          </p>
          {offer.exam_author && (
            <p className="mt-2 text-sm" style={{ color: "var(--accent-amber)" }}>
              {offer.exam_author} wrote these questions and nobody has reviewed them, so some may be wrong.
              {offer.self_verifies
                ? " Passing can self-verify your check-in, not fully verify it."
                : " Passing won't change the credit for any check-in."}
            </p>
          )}
          <div className="mt-6 flex flex-wrap justify-end gap-2">
            {gone ? (
              <button type="button" className="sanctuary-btn-primary" onClick={close}>
                Close
              </button>
            ) : (
              <>
                <button type="button" className="sanctuary-btn-ghost" disabled={busy} onClick={decline}>
                  No thanks
                </button>
                <button type="button" className="sanctuary-btn-primary" disabled={busy} onClick={accept}>
                  {busy ? "Starting…" : "Take the exam"}
                </button>
              </>
            )}
          </div>
        </>
      )}
    </dialog>
  );
}

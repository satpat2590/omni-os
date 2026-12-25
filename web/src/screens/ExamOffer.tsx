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

/** A guide's offer to sit an exam. Yes opens the exam right here; the bridge asks and grades it. */
export function ExamOfferDialog({ conn, onFinished }: { conn: Connection; onFinished: () => void }) {
  const [offer, setOffer] = useState<ExamOffer | null>(null);
  const [exam, setExam] = useState<Exam | null>(null);
  const [session, setSession] = useState<ExamSession | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const canSit = can(conn, "confirm");
  const sitting = session !== null;

  const look = useCallback(async () => {
    if (document.hidden) return;
    try {
      setOffer((await api.listExamOffers(conn)).find((o) => o.status === "open") ?? null);
    } catch {
      // Offline, or a bridge older than offers: nothing to show.
    }
  }, [conn]);

  useEffect(() => {
    if (!canSit || sitting) return;
    void look();
    const timer = window.setInterval(() => void look(), POLL_MS);
    document.addEventListener("visibilitychange", look);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", look);
    };
  }, [canSit, sitting, look]);

  const shown = offer !== null || sitting;
  useEffect(() => {
    if (shown) dialog.current?.showModal?.();
  }, [shown]);

  if (!shown) return null;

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
    setOffer(null);
    setSession(null);
    setExam(null);
    setError(null);
  };

  const moved = (next: ExamSession) => {
    setSession(next);
    if (next.status !== "open") onFinished();
  };

  const accept = () =>
    run(async () => {
      if (!offer) return;
      const found = (await api.listExams(conn)).find((e) => e.id === offer.exam);
      if (!found) throw new Error("This exam is no longer available.");
      const audio = !found.speech || (await findVoice(found.speech)) !== null;
      const reply = await api.replyToExamOffer(conn, offer.id, { accept: true, audio });
      setExam(found);
      setSession(reply.session ?? null);
    });

  const decline = () =>
    run(async () => {
      if (offer) await api.replyToExamOffer(conn, offer.id, { accept: false, audio: true });
      close();
    });

  return (
    <dialog
      ref={dialog}
      open={!("showModal" in HTMLDialogElement.prototype) || undefined}
      aria-label={sitting ? "Exam" : "Exam offer"}
      className="sanctuary-card m-auto max-h-[90vh] w-[min(46rem,94vw)] overflow-y-auto p-6 backdrop:bg-black/60"
      style={{ color: "var(--ink-primary)" }}
      onCancel={(event) => {
        // Escape means later, never no: the offer waits, and an exam in progress keeps its place.
        event.preventDefault();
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
        offer && (
          <>
            <p className="studio-cap">{offer.from} offers an exam</p>
            <h2 className="mt-1 text-xl font-semibold">{title(offer)}</h2>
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
                Passing can self-verify your check-in, not fully verify it.
              </p>
            )}
            <div className="mt-6 flex flex-wrap justify-end gap-2">
              <button type="button" className="sanctuary-btn-ghost" disabled={busy} onClick={decline}>
                No thanks
              </button>
              <button type="button" className="sanctuary-btn-primary" disabled={busy} onClick={accept}>
                {busy ? "Starting…" : "Take the exam"}
              </button>
            </div>
          </>
        )
      )}
    </dialog>
  );
}

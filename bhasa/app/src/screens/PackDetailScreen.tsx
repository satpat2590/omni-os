import { ArrowLeft, GraduationCap } from "lucide-react";
import { Handwriting } from "../components/Handwriting";
import { Lesson } from "../components/Lesson";
import { Reader } from "../components/Reader";
import { Shadowing } from "../components/Shadowing";
import { StudyContext } from "../components/StudyContext";
import { learner } from "../lib/outbox";
import { hashForRoute } from "../lib/router";
import type { SessionState } from "../lib/session";

interface PackDetailScreenProps {
  onSaved: () => void;
  packId: string;
  session: SessionState;
}

export function PackDetailScreen({ packId, session, onSaved }: PackDetailScreenProps) {
  const pack = session.packs.find((p) => p.pack_id === packId);
  const backup =
    session.connection && pack && session.diagnostics?.owner_id != null
      ? { scope: learner(session.connection, session.diagnostics.owner_id), hash: pack.content_hash }
      : undefined;
  const hints = session.diagnostics?.exam_readiness_hint.filter((h) => h.pack_id === packId) ?? [];

  return (
    <section aria-labelledby="pack-detail-title" className="space-y-5">
      <div>
        <a href={hashForRoute({ name: "packs" })} className="bhasa-btn-ghost text-xs">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          All packs
        </a>
      </div>

      {!pack ? (
        <div className="bhasa-card space-y-2 p-6">
          <h1 id="pack-detail-title" className="text-xl font-semibold">
            Pack “{packId}” not found
          </h1>
          <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
            {session.phase === "unconfigured"
              ? "Connect your Omni host to load packs."
              : "This pack is not synced on the connected host yet."}
          </p>
        </div>
      ) : (
        <>
          <div className="bhasa-card space-y-3 p-6">
            <div className="bhasa-cap">
              {pack.locale} · v{pack.version}
            </div>
            <h1 id="pack-detail-title" className="text-2xl font-semibold">
              {pack.title}
            </h1>
            <div className="flex flex-wrap gap-4 font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
              <span>{pack.item_count} items</span>
              <span>hash: {pack.content_hash.slice(0, 20)}…</span>
            </div>
          </div>

          {session.connection && (
            <StudyContext
              key={JSON.stringify([
                "study",
                session.connection.bridge,
                session.connection.connectionId,
                packId,
              ])}
              conn={session.connection}
              pack={packId}
              profile={session.diagnostics}
              refresh={onSaved}
            />
          )}
          {session.connection && (
            <Lesson
              backup={backup}
              key={JSON.stringify([
                session.connection.bridge,
                session.connection.connectionId,
                packId,
                pack.content_hash,
                session.diagnostics?.owner_id,
              ])}
              conn={session.connection}
              pack={packId}
              onSaved={onSaved}
            />
          )}
          {session.connection && (
            <Handwriting
              key={JSON.stringify([
                "ink",
                session.connection.bridge,
                session.connection.connectionId,
                packId,
              ])}
              conn={session.connection}
              pack={packId}
              onSaved={onSaved}
            />
          )}
          <div className="bhasa-card space-y-3 p-6">
            <div className="flex items-center gap-2">
              <GraduationCap className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
              <h2 className="bhasa-cap">Exam Readiness</h2>
            </div>
            {hints.length === 0 ? (
              <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                Start practicing to track FSRS stability across levels. Atma Level Exams remain the sole
                verified stage gate.
              </p>
            ) : (
              <ul className="space-y-3">
                {hints.map((h) => (
                  <li key={`${h.pack_id}:${h.level}`} className="space-y-1">
                    <div className="flex justify-between font-mono text-xs">
                      <span>{h.level.toUpperCase()}</span>
                      <span style={{ color: h.ready_for_atma_exam ? "var(--lime)" : "var(--ink-muted)" }}>
                        {h.stable_items}/{h.total_items} stabilized · {h.readiness_pct}%
                      </span>
                    </div>
                    <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                      {h.note}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {session.connection && (
            <Reader
              backup={backup}
              onQueued={onSaved}
              key={JSON.stringify([
                "reader",
                backup?.scope,
                backup?.hash,
                session.connection.bridge,
                session.connection.connectionId,
                packId,
              ])}
              conn={session.connection}
              pack={packId}
            />
          )}
          {session.connection && (
            <Shadowing
              key={JSON.stringify([
                "audio",
                session.connection.bridge,
                session.connection.connectionId,
                packId,
              ])}
              conn={session.connection}
              pack={packId}
            />
          )}
        </>
      )}
    </section>
  );
}

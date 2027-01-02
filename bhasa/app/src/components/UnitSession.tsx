import { ArrowLeft, Award, CheckCircle2, Sparkles } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { callAuthed } from "../lib/api";
import { learner } from "../lib/outbox";
import { buildLanguageRoadmap, type LanguageBundle, type RoadmapUnitView } from "../lib/roadmap";
import { hashForRoute } from "../lib/router";
import type { SessionState } from "../lib/session";
import { mapUnitToSkillTarget } from "../lib/tree";
import { Handwriting } from "./Handwriting";
import { Lesson } from "./Lesson";
import { Reader } from "./Reader";
import { Shadowing } from "./Shadowing";
import { SkillTest } from "./SkillTest";
import { DharmaSyncPanel, type DharmaTask, localDateKey, resolveDharmaTaskForPack } from "./StudyContext";

type PhaseId = "lesson" | "handwriting" | "shadowing" | "reader" | "complete";

const PHASE_LABELS: Record<PhaseId, string> = {
  lesson: "Lesson",
  handwriting: "Handwriting",
  shadowing: "Listening",
  reader: "Story",
  complete: "Complete",
};

interface UnitSessionProps {
  packId: string;
  unitId: string;
  session: SessionState;
  onSaved: () => void;
  onNavigatePack: (packId: string) => void;
  onNavigateUnit: (packId: string, unitId: string) => void;
}

export function UnitSession({
  packId,
  unitId,
  session,
  onSaved,
  onNavigatePack,
  onNavigateUnit,
}: UnitSessionProps) {
  const conn = session.connection;
  const pack = session.packs.find((p) => p.pack_id === packId);
  const backup =
    conn && pack && session.diagnostics?.owner_id != null
      ? { scope: learner(conn, session.diagnostics.owner_id), hash: pack.content_hash }
      : undefined;

  const [bundle, setBundle] = useState<LanguageBundle | null>(null);
  const [loading, setLoading] = useState(true);
  const [activePhase, setActivePhase] = useState<PhaseId | null>(null);
  const [showSkillTest, setShowSkillTest] = useState(false);
  const [lastSessionId, setLastSessionId] = useState<string>("");
  const [checkedInTaskIds, setCheckedInTaskIds] = useState<Record<number, boolean>>({});
  const [createdTask, setCreatedTask] = useState<DharmaTask | null>(null);

  const loadBundle = useCallback(async () => {
    if (!conn) return;
    setLoading(true);
    try {
      const res = await callAuthed<LanguageBundle>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(packId)}?include_annotated=true`,
      );
      if (res && Array.isArray(res.items)) {
        setBundle(res);
      }
    } finally {
      setLoading(false);
    }
  }, [conn, packId]);

  useEffect(() => {
    setActivePhase(null);
    setShowSkillTest(false);
    setLastSessionId("");
    setCheckedInTaskIds({});
    void loadBundle();
  }, [loadBundle]);

  const roadmap = useMemo(() => (bundle ? buildLanguageRoadmap(bundle) : null), [bundle]);
  const allUnits = useMemo(() => roadmap?.stages.flatMap((s) => s.units) ?? [], [roadmap]);
  const unit: RoadmapUnitView | undefined = useMemo(
    () => allUnits.find((u) => u.unitId === unitId),
    [allUnits, unitId],
  );
  const nextUnit = useMemo(() => {
    if (!unit) return undefined;
    const idx = allUnits.findIndex((u) => u.unitId === unit.unitId);
    return idx >= 0 ? allUnits[idx + 1] : undefined;
  }, [allUnits, unit]);

  const phases = useMemo<PhaseId[]>(() => {
    if (!unit) return [];
    const list: PhaseId[] = [];
    if (unit.practiceItemIds.length) list.push("lesson");
    if (unit.handwritingItemIds.length) list.push("handwriting");
    if (unit.audioItemIds.length) list.push("shadowing");
    if (unit.passageItemIds.length) list.push("reader");
    list.push("complete");
    return list;
  }, [unit]);

  const currentPhase: PhaseId | undefined = useMemo(() => {
    if (!phases.length) return undefined;
    if (activePhase && phases.includes(activePhase)) return activePhase;
    return phases[0];
  }, [activePhase, phases]);

  const nextPhase = useMemo(() => {
    if (!currentPhase) return undefined;
    const idx = phases.indexOf(currentPhase);
    return idx >= 0 && idx + 1 < phases.length ? phases[idx + 1] : undefined;
  }, [currentPhase, phases]);

  const linkedTask = useMemo(() => {
    if (!conn || !unit) return undefined;
    if (createdTask) return createdTask;
    const unitNodes = unit.items.map((i) => i.item.soul_tree_node).filter((n): n is string => Boolean(n));
    return resolveDharmaTaskForPack(conn, packId, session.dharmaTasks, unitNodes);
  }, [conn, createdTask, packId, session.dharmaTasks, unit]);

  const handleSaved = useCallback(() => {
    onSaved();
    void loadBundle();
  }, [loadBundle, onSaved]);

  const handleSessionSaved = useCallback((sid: string) => {
    setLastSessionId(sid);
  }, []);

  const handleDharmaCheckedIn = useCallback(
    (taskId: number) => {
      setCheckedInTaskIds((prev) => ({ ...prev, [taskId]: true }));
      onSaved();
    },
    [onSaved],
  );

  const handleTaskLinked = useCallback(
    (task: DharmaTask) => {
      setCreatedTask(task);
      onSaved();
    },
    [onSaved],
  );

  if (!conn) {
    return (
      <section className="bhasa-card space-y-3 p-6">
        <p className="text-sm">No active session.</p>
        <a href={hashForRoute({ name: "pack", packId })} className="bhasa-btn-ghost text-xs">
          Back to map
        </a>
      </section>
    );
  }

  if (loading && !unit) {
    return (
      <section aria-label="Loading unit" className="bhasa-card space-y-3 p-6">
        <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
          Loading unit session…
        </p>
      </section>
    );
  }

  if (!unit) {
    return (
      <section className="bhasa-card space-y-3 p-6">
        <h1 className="text-lg font-semibold">Unit not found</h1>
        <a href={hashForRoute({ name: "pack", packId })} className="bhasa-btn-ghost text-xs">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to {roadmap?.language.name ?? packId} map
        </a>
      </section>
    );
  }

  const skillTarget = mapUnitToSkillTarget(packId, unit);

  return (
    <section aria-label={`Unit session · ${unit.title}`} className="space-y-4">
      {/* Compact distraction-free top bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => onNavigatePack(packId)}>
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Map
        </button>

        <div className="text-right">
          <p className="bhasa-cap">
            {roadmap?.language.name ?? packId} · Step {unit.stepNumber}
          </p>
          <h1 className="text-base font-semibold">{unit.title}</h1>
        </div>
      </div>

      {/* Segmented phase bar */}
      <div
        className="flex flex-wrap gap-1.5 rounded-xl border p-2"
        style={{ background: "var(--surface-1)", borderColor: "var(--border-subtle)" }}
        role="tablist"
        aria-label="Unit phases"
      >
        {phases.map((p, i) => {
          const active = currentPhase === p;
          return (
            <button
              key={p}
              type="button"
              role="tab"
              aria-selected={active}
              className="flex-1 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors"
              style={{
                background: active ? "var(--surface-active)" : "transparent",
                color: active ? "var(--lime)" : "var(--ink-muted)",
              }}
              onClick={() => {
                setShowSkillTest(false);
                setActivePhase(p);
              }}
            >
              {i + 1}. {PHASE_LABELS[p]}
            </button>
          );
        })}
      </div>

      {showSkillTest ? (
        <SkillTest
          conn={conn}
          packId={packId}
          title={`${unit.title} · Skill Check`}
          kind="check"
          level={skillTarget.examLevel}
          skill={skillTarget.examSkill}
          unitId={unit.unitId}
          soulTreeNode={skillTarget.soulTreeNode}
          onCompleted={handleSaved}
          onClose={() => setShowSkillTest(false)}
        />
      ) : (
        <>
          {currentPhase === "lesson" && (
            <Lesson
              conn={conn}
              pack={packId}
              backup={backup}
              onSaved={handleSaved}
              unit={{
                id: unit.unitId,
                title: unit.title,
                itemIds: unit.practiceItemIds,
                level: unit.level,
              }}
              autoStart
              linkedTaskId={linkedTask?.id}
              linkedTaskTitle={linkedTask?.title}
              soulTreeNode={skillTarget.soulTreeNode}
              alreadyCheckedIn={Boolean(linkedTask && checkedInTaskIds[linkedTask.id])}
              onDharmaCheckedIn={handleDharmaCheckedIn}
              onTaskLinked={handleTaskLinked}
              onSessionSaved={handleSessionSaved}
              hideTaskPicker
              nextStep={
                nextPhase
                  ? {
                      label: `Continue to ${PHASE_LABELS[nextPhase]} →`,
                      onContinue: () => setActivePhase(nextPhase),
                    }
                  : undefined
              }
              onBackToRoadmap={() => onNavigatePack(packId)}
            />
          )}

          {currentPhase === "handwriting" && (
            <div className="space-y-3">
              <Handwriting
                conn={conn}
                pack={packId}
                filterItemIds={unit.handwritingItemIds}
                unitTitle={unit.title}
                dharmaTaskId={linkedTask?.id}
                dharmaTaskTitle={linkedTask?.title}
                soulTreeNode={skillTarget.soulTreeNode}
                alreadyCheckedIn={Boolean(linkedTask && checkedInTaskIds[linkedTask.id])}
                onDharmaCheckedIn={handleDharmaCheckedIn}
                onTaskLinked={handleTaskLinked}
                onSessionSaved={handleSessionSaved}
                onSaved={handleSaved}
                autoOpen
              />
              {nextPhase && (
                <div className="flex justify-end">
                  <button
                    type="button"
                    className="bhasa-btn-primary text-sm"
                    onClick={() => setActivePhase(nextPhase)}
                  >
                    Continue to {PHASE_LABELS[nextPhase]} →
                  </button>
                </div>
              )}
            </div>
          )}

          {currentPhase === "shadowing" && (
            <div className="space-y-3">
              <Shadowing
                conn={conn}
                pack={packId}
                filterItemIds={unit.audioItemIds}
                unitTitle={unit.title}
                dharmaTaskId={linkedTask?.id}
                dharmaTaskTitle={linkedTask?.title}
                soulTreeNode={skillTarget.soulTreeNode}
                alreadyCheckedIn={Boolean(linkedTask && checkedInTaskIds[linkedTask.id])}
                onDharmaCheckedIn={handleDharmaCheckedIn}
                onTaskLinked={handleTaskLinked}
                onSessionSaved={handleSessionSaved}
                onSaved={handleSaved}
                autoOpen
              />
              {nextPhase && (
                <div className="flex justify-end">
                  <button
                    type="button"
                    className="bhasa-btn-primary text-sm"
                    onClick={() => setActivePhase(nextPhase)}
                  >
                    Continue to {PHASE_LABELS[nextPhase]} →
                  </button>
                </div>
              )}
            </div>
          )}

          {currentPhase === "reader" && (
            <div className="space-y-3">
              <Reader
                conn={conn}
                pack={packId}
                backup={backup}
                filterItemIds={unit.passageItemIds}
                dharmaTaskId={linkedTask?.id}
                dharmaTaskTitle={linkedTask?.title}
                soulTreeNode={skillTarget.soulTreeNode}
                alreadyCheckedIn={Boolean(linkedTask && checkedInTaskIds[linkedTask.id])}
                onDharmaCheckedIn={handleDharmaCheckedIn}
                onTaskLinked={handleTaskLinked}
                onSessionSaved={handleSessionSaved}
                onSaved={handleSaved}
                onQueued={handleSaved}
                autoOpen
              />
              {nextPhase && (
                <div className="flex justify-end">
                  <button
                    type="button"
                    className="bhasa-btn-primary text-sm"
                    onClick={() => setActivePhase(nextPhase)}
                  >
                    Finish unit →
                  </button>
                </div>
              )}
            </div>
          )}

          {currentPhase === "complete" && (
            <div className="bhasa-card space-y-4 p-6">
              <div className="flex items-center gap-2.5">
                <CheckCircle2 className="h-6 w-6" style={{ color: "var(--lime)" }} aria-hidden="true" />
                <div>
                  <p className="bhasa-cap">Unit Complete</p>
                  <h2 className="text-xl font-semibold">{unit.title}</h2>
                </div>
              </div>
              <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                {unit.learnedCount} of {unit.totalCount} items learned ({unit.pct}%).
              </p>
              <DharmaSyncPanel
                conn={conn}
                pack={packId}
                sessionId={lastSessionId || `bhasa-unit:${packId}:${unit.unitId}:${localDateKey()}`}
                summary={`${unit.title} (${unit.learnedCount}/${unit.totalCount} items learned)`}
                linkedTaskId={linkedTask?.id}
                linkedTaskTitle={linkedTask?.title}
                soulTreeNode={skillTarget.soulTreeNode}
                defaultTaskTitle={`Practice ${roadmap?.language.name ?? packId} · ${unit.title}`}
                alreadyCheckedIn={Boolean(linkedTask && checkedInTaskIds[linkedTask.id])}
                onCheckedIn={handleDharmaCheckedIn}
                onTaskLinked={handleTaskLinked}
                onTakeSkillTest={() => setShowSkillTest(true)}
              />
              <div className="flex flex-wrap gap-2.5">
                {nextUnit && (
                  <button
                    type="button"
                    className="bhasa-btn-primary text-sm"
                    onClick={() => onNavigateUnit(packId, nextUnit.unitId)}
                  >
                    <Sparkles className="h-4 w-4" aria-hidden="true" />
                    Continue to {nextUnit.title} →
                  </button>
                )}
                <button
                  type="button"
                  className="bhasa-btn-ghost text-sm"
                  onClick={() => setShowSkillTest(true)}
                >
                  <Award className="h-4 w-4" aria-hidden="true" />
                  Take Skill Test
                </button>
                <button
                  type="button"
                  className="bhasa-btn-ghost text-sm"
                  onClick={() => onNavigatePack(packId)}
                >
                  Back to Map
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}

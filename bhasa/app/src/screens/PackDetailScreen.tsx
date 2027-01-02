import {
  ArrowLeft,
  Award,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Compass,
  Map as JourneyIcon,
  Mic,
  PenTool,
  Play,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Handwriting } from "../components/Handwriting";
import { Chapter, Stone } from "../components/Journey";
import { Lesson } from "../components/Lesson";
import { LearningTools } from "../components/NavShell";
import { Reader } from "../components/Reader";
import { Shadowing } from "../components/Shadowing";
import { SkillTest } from "../components/SkillTest";
import {
  DharmaGoalBar,
  readStoredDharmaPreference,
  resolveDharmaTaskForPack,
  writeStoredDharmaPreference,
} from "../components/StudyContext";
import { callAuthed, isLocalConnection } from "../lib/api";
import { getLocalCheckpoints, type LocalCheckpointRecord } from "../lib/localEngine";
import { learner } from "../lib/outbox";
import {
  buildLanguageRoadmap,
  describeLanguage,
  formatLevelBadge,
  type LanguageBundle,
} from "../lib/roadmap";
import { hashForRoute } from "../lib/router";
import type { SessionState } from "../lib/session";
import {
  type ExamSummary,
  examPercent,
  fetchExams,
  fetchSoulTreeMastery,
  formatRankLabel,
  mapUnitToSkillTarget,
  type SoulTreeMastery,
  treeMetaForPack,
} from "../lib/tree";

interface PackDetailScreenProps {
  onSaved: () => void;
  packId: string;
  session: SessionState;
}

type StudioPanel = "lesson" | "handwriting" | "reader" | "shadowing" | null;

interface ActiveSkillTest {
  title: string;
  kind: "check" | "level";
  level: string;
  skill?: string;
  unitId?: string;
  soulTreeNode?: string | null;
}

export function PackDetailScreen({ packId, session, onSaved }: PackDetailScreenProps) {
  const pack = session.packs.find((p) => p.pack_id === packId);
  const conn = session.connection;
  const local = isLocalConnection(conn);
  const backup =
    conn && pack && session.diagnostics?.owner_id != null
      ? { scope: learner(conn, session.diagnostics.owner_id), hash: pack.content_hash }
      : undefined;

  const [bundle, setBundle] = useState<LanguageBundle | null>(null);
  const [bundleLoading, setBundleLoading] = useState(false);
  const [mastery, setMastery] = useState<SoulTreeMastery | null>(null);
  const [exams, setExams] = useState<ExamSummary[]>([]);
  const [localCheckpoints, setLocalCheckpoints] = useState<Record<string, LocalCheckpointRecord>>({});
  const [showTreeDrawer, setShowTreeDrawer] = useState(false);

  const [studioPanel, setStudioPanel] = useState<StudioPanel>(null);
  const [activeSkillTest, setActiveSkillTest] = useState<ActiveSkillTest | null>(null);

  const [dharmaTaskId, setDharmaTaskId] = useState<number | undefined>(() =>
    conn && !local ? resolveDharmaTaskForPack(conn, packId, session.dharmaTasks)?.id : undefined,
  );
  const [dharmaTaskTitle, setDharmaTaskTitle] = useState<string | undefined>(() =>
    conn && !local ? resolveDharmaTaskForPack(conn, packId, session.dharmaTasks)?.title : undefined,
  );

  useEffect(() => {
    const resolved = conn && !local ? resolveDharmaTaskForPack(conn, packId, session.dharmaTasks) : undefined;
    setDharmaTaskId(resolved?.id);
    setDharmaTaskTitle(resolved?.title);
    setStudioPanel(null);
    setActiveSkillTest(null);
  }, [conn, local, packId, session.dharmaTasks]);

  const handleSelectDharmaTask = useCallback(
    (id: number | undefined, title?: string, explicit = false) => {
      setDharmaTaskId(id);
      setDharmaTaskTitle(id ? title : undefined);
      if (conn && !local && explicit) {
        writeStoredDharmaPreference(conn, packId, id ? { mode: "task", taskId: id } : { mode: "none" });
      }
    },
    [conn, local, packId],
  );

  const loadData = useCallback(async () => {
    if (!conn || !pack) return;
    setBundleLoading(true);
    try {
      const [res, treeData, examList, checkpoints] = await Promise.all([
        callAuthed<LanguageBundle>(
          conn,
          "GET",
          `/api/bhasa/packs/${encodeURIComponent(packId)}?include_annotated=true`,
        ).catch(() => null),
        fetchSoulTreeMastery(conn, packId),
        fetchExams(conn),
        getLocalCheckpoints(),
      ]);
      if (res && Array.isArray(res.items)) setBundle(res);
      setMastery(treeData);
      setExams(examList);
      setLocalCheckpoints(checkpoints);
    } finally {
      setBundleLoading(false);
    }
  }, [conn, pack, packId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handlePracticeSaved = useCallback(() => {
    onSaved();
    void loadData();
  }, [loadData, onSaved]);

  const roadmap = useMemo(() => (bundle ? buildLanguageRoadmap(bundle) : null), [bundle]);

  const activeUnitNodes = useMemo(() => {
    if (!roadmap?.nextUnit) return undefined;
    return roadmap.nextUnit.items
      .map((entry) => entry.item.soul_tree_node)
      .filter((node): node is string => Boolean(node));
  }, [roadmap]);

  useEffect(() => {
    if (!conn || local || !session.dharmaTasks.length) return;
    const pref = readStoredDharmaPreference(conn, packId);
    if (pref.mode !== "auto") return;
    const resolved = resolveDharmaTaskForPack(conn, packId, session.dharmaTasks, activeUnitNodes);
    if (resolved) {
      setDharmaTaskId(resolved.id);
      setDharmaTaskTitle(resolved.title);
    }
  }, [activeUnitNodes, conn, local, packId, session.dharmaTasks]);

  const lang = roadmap?.language ?? describeLanguage(pack ?? { pack_id: packId });
  const hints = session.diagnostics?.exam_readiness_hint.filter((h) => h.pack_id === packId) ?? [];
  const totalCount =
    roadmap?.totalCount ?? (hints.reduce((acc, h) => acc + h.total_items, 0) || (pack?.item_count ?? 0));
  const learnedCount =
    roadmap?.learnedCount ?? hints.reduce((acc, h) => acc + (h.learned_items ?? h.stable_items), 0);
  const dueCount = roadmap?.dueCount ?? session.diagnostics?.due_count ?? 0;

  const allUnits = roadmap?.stages.flatMap((s) => s.units) ?? [];
  const completedUnits = allUnits.filter((u) => u.status === "completed").length;
  const unitPct = allUnits.length
    ? Math.round((100 * completedUnits) / allUnits.length)
    : totalCount
      ? Math.min(100, Math.round((100 * learnedCount) / totalCount))
      : 0;

  const treeMeta = treeMetaForPack(packId);
  const matchingExam = exams.find((e) => e.id === treeMeta?.examId || e.language === packId);

  if (!pack) {
    return (
      <section aria-labelledby="language-roadmap-title" className="space-y-4">
        <a href={hashForRoute({ name: "packs" })} className="bhasa-btn-ghost text-xs">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          All languages
        </a>
        <div className="bhasa-card space-y-2 p-6">
          <h1 id="language-roadmap-title" className="text-xl font-semibold">
            Language “{packId}” not found
          </h1>
          <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
            This language is not available in the current session.
          </p>
        </div>
      </section>
    );
  }

  // Focused free-practice studio panel or Skill Test view
  if (activeSkillTest && conn) {
    return (
      <section aria-labelledby="language-roadmap-title" className="space-y-4">
        <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setActiveSkillTest(null)}>
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to {lang.name} map
        </button>
        <SkillTest
          conn={conn}
          packId={packId}
          title={activeSkillTest.title}
          kind={activeSkillTest.kind}
          level={activeSkillTest.level}
          skill={activeSkillTest.skill}
          unitId={activeSkillTest.unitId}
          soulTreeNode={activeSkillTest.soulTreeNode}
          passOverall={matchingExam?.pass_overall}
          onCompleted={handlePracticeSaved}
          onClose={() => setActiveSkillTest(null)}
        />
      </section>
    );
  }

  const tools = (
    <LearningTools>
      <button
        type="button"
        aria-pressed={!studioPanel}
        onClick={() => {
          setStudioPanel(null);
          window.scrollTo(0, 0);
        }}
      >
        <JourneyIcon size={16} />
        Journey
      </button>
      <button type="button" aria-pressed={studioPanel === "reader"} onClick={() => setStudioPanel("reader")}>
        <BookOpen size={16} />
        Storytime
      </button>
      <button
        type="button"
        popoverTarget="practice-menu"
        aria-pressed={!!studioPanel && studioPanel !== "reader"}
      >
        <PenTool size={16} />
        Practice
        <ChevronDown size={13} />
      </button>
      {dueCount > 0 && (
        <button type="button" onClick={() => setStudioPanel("lesson")}>
          Review ({dueCount})
        </button>
      )}
      <nav popover="auto" id="practice-menu" className="studio-menu" aria-label="Practice">
        <button
          type="button"
          popoverTarget="practice-menu"
          popoverTargetAction="hide"
          onClick={() => setStudioPanel("handwriting")}
        >
          <PenTool size={16} />
          Character Pad
        </button>
        <button
          type="button"
          popoverTarget="practice-menu"
          popoverTargetAction="hide"
          onClick={() => setStudioPanel("shadowing")}
        >
          <Mic size={16} />
          Pronunciation Lab
        </button>
        <button
          type="button"
          popoverTarget="practice-menu"
          popoverTargetAction="hide"
          onClick={() => setStudioPanel("lesson")}
        >
          <Play size={16} />
          Quick Review
        </button>
      </nav>
    </LearningTools>
  );

  if (studioPanel && conn) {
    return (
      <section aria-label={`${lang.name} practice`} className="space-y-4">
        {tools}
        {studioPanel === "lesson" && (
          <Lesson
            conn={conn}
            pack={packId}
            backup={backup}
            onSaved={handlePracticeSaved}
            autoStart
            linkedTaskId={dharmaTaskId}
            linkedTaskTitle={dharmaTaskTitle}
            soulTreeNode={activeUnitNodes?.[0] ?? treeMeta?.subtree}
            onTaskLinked={(task) => {
              handleSelectDharmaTask(task.id, task.title, true);
              handlePracticeSaved();
            }}
            hideTaskPicker
            onBackToRoadmap={() => setStudioPanel(null)}
          />
        )}
        {studioPanel === "handwriting" && (
          <Handwriting
            conn={conn}
            pack={packId}
            dharmaTaskId={dharmaTaskId}
            dharmaTaskTitle={dharmaTaskTitle}
            soulTreeNode={activeUnitNodes?.[0] ?? treeMeta?.subtree}
            onTaskLinked={(task) => {
              handleSelectDharmaTask(task.id, task.title, true);
              handlePracticeSaved();
            }}
            onSaved={handlePracticeSaved}
            autoOpen
          />
        )}
        {studioPanel === "reader" && (
          <Reader
            conn={conn}
            pack={packId}
            backup={backup}
            dharmaTaskId={dharmaTaskId}
            dharmaTaskTitle={dharmaTaskTitle}
            soulTreeNode={activeUnitNodes?.[0] ?? treeMeta?.subtree}
            onTaskLinked={(task) => {
              handleSelectDharmaTask(task.id, task.title, true);
              handlePracticeSaved();
            }}
            onSaved={handlePracticeSaved}
            onQueued={handlePracticeSaved}
            autoOpen
          />
        )}
        {studioPanel === "shadowing" && (
          <Shadowing
            conn={conn}
            pack={packId}
            dharmaTaskId={dharmaTaskId}
            dharmaTaskTitle={dharmaTaskTitle}
            soulTreeNode={activeUnitNodes?.[0] ?? treeMeta?.subtree}
            onTaskLinked={(task) => {
              handleSelectDharmaTask(task.id, task.title, true);
              handlePracticeSaved();
            }}
            onSaved={handlePracticeSaved}
            autoOpen
          />
        )}
      </section>
    );
  }

  const currentStage =
    roadmap?.stages.find((stage) => stage.units.some((unit) => unit.status === "current")) ??
    roadmap?.stages.at(-1);
  return (
    <section aria-labelledby="language-roadmap-title" className="journey space-y-4" data-pack={packId}>
      {tools}
      <header className="journey-summary">
        <h1 id="language-roadmap-title" className="font-semibold">
          {lang.name}
        </h1>
        {currentStage && (
          <span className="bhasa-cap">
            {formatLevelBadge(currentStage.level)} · Ch. {(roadmap?.stages.indexOf(currentStage) ?? 0) + 1}
          </span>
        )}
        <progress aria-label="Journey completion" value={unitPct} max="100" />
        <span className="text-xs font-semibold">{unitPct}%</span>
        {!allUnits.length && !bundleLoading && (
          <button
            type="button"
            className="bhasa-btn-primary text-xs"
            onClick={() => setStudioPanel("lesson")}
          >
            Start Practice
          </button>
        )}
        {!local && (
          <div className="flex justify-end">
            <button
              type="button"
              className="bhasa-btn-ghost text-xs"
              aria-expanded={showTreeDrawer}
              onClick={() => {
                if (!showTreeDrawer && window.scrollY > 0) window.scrollTo(0, 0);
                setShowTreeDrawer((prev) => !prev);
              }}
            >
              <Compass className="h-3.5 w-3.5" style={{ color: "var(--lime)" }} aria-hidden="true" />
              <span>
                {dharmaTaskTitle
                  ? `Dharma · ${dharmaTaskTitle}`
                  : mastery?.rollup?.rank
                    ? `Soul Tree · ${formatRankLabel(mastery.rollup.rank)}`
                    : "Omni & Soul Tree"}
              </span>
              {showTreeDrawer ? (
                <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
              )}
            </button>
          </div>
        )}
      </header>
      {/* Collapsible Omni & Soul Tree Drawer (when connected) */}
      {!local && conn && showTreeDrawer && (
        <aside
          aria-label="Omni and Soul Tree details"
          className="bhasa-card space-y-4 p-5"
          style={{ borderColor: "rgba(159, 232, 112, 0.3)" }}
        >
          <DharmaGoalBar
            conn={conn}
            pack={packId}
            initialTasks={session.dharmaTasks}
            unitNodes={activeUnitNodes}
            selectedTaskId={dharmaTaskId}
            onSelectTask={handleSelectDharmaTask}
          />

          {mastery && mastery.nodes.length > 0 && (
            <div className="space-y-2 border-t pt-3" style={{ borderColor: "var(--border-subtle)" }}>
              <p className="bhasa-cap">Atma Soul Tree Skills</p>
              <div className="grid gap-2 sm:grid-cols-2">
                {mastery.nodes.map((node) => {
                  const shortName = node.node_id.split("/").pop() ?? node.node_id;
                  const rank = formatRankLabel(node.projection?.rank);
                  const score = Math.round(node.projection?.demonstrated_score ?? 0);
                  return (
                    <div
                      key={node.node_id}
                      className="flex items-center justify-between rounded-lg border px-3 py-2 text-xs"
                      style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
                    >
                      <span className="capitalize font-medium">{shortName.replace(/-/g, " ")}</span>
                      <span
                        className="font-mono"
                        style={{ color: score > 0 ? "var(--lime)" : "var(--ink-muted)" }}
                      >
                        {rank}
                        {score > 0 ? ` (${score}%)` : ""}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </aside>
      )}

      {/* Visual Stepping-Stone Roadmap Path */}
      {bundleLoading && !roadmap ? (
        <div className="bhasa-card p-6 text-sm" style={{ color: "var(--ink-muted)" }}>
          Loading roadmap…
        </div>
      ) : roadmap ? (
        <div className="space-y-6">
          {roadmap.stages.map((stage, stageIndex) => {
            const examLevel = matchingExam?.levels.find(
              (lvl) => lvl.id.toLowerCase() === stage.level.toLowerCase(),
            );
            const stageCheckpointKey = `${packId}:${stage.stageId}`;
            const localStageResult = localCheckpoints[stageCheckpointKey];
            const latestPercent = examLevel?.latest ? examPercent(examLevel.latest) : null;
            const firstStageUnit = stage.units[0];
            const stageTarget = firstStageUnit
              ? mapUnitToSkillTarget(packId, firstStageUnit)
              : {
                  soulTreeNode: treeMeta?.subtree ?? null,
                  examId: treeMeta?.examId ?? null,
                  examLevel: stage.level,
                  examSkill: undefined,
                };

            return (
              <section key={stage.stageId} aria-label={stage.title} className="chapter-section">
                <Chapter stage={stage} pack={packId} index={stageIndex} />
                <ol className="trail">
                  {stage.units.map((unit, i) => {
                    const target = mapUnitToSkillTarget(packId, unit);
                    return (
                      <Stone
                        key={unit.unitId}
                        unit={unit}
                        pack={packId}
                        locale={pack.locale}
                        index={i}
                        last={i === stage.units.length - 1}
                        onCheck={() =>
                          setActiveSkillTest({
                            title: `${unit.title} · Skill Check`,
                            kind: "check",
                            level: target.examLevel,
                            skill: target.examSkill,
                            unitId: unit.unitId,
                            soulTreeNode: target.soulTreeNode,
                          })
                        }
                      />
                    );
                  })}
                </ol>
                <div className="milestone">
                  <Award size={44} aria-hidden="true" />
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center justify-center gap-2">
                      <span className="bhasa-cap">{local ? "Stage Checkpoint" : "Atma Soul Tree Gate"}</span>
                      {!local && mastery?.rollup?.rank && <span>{formatRankLabel(mastery.rollup.rank)}</span>}
                      {examLevel?.latest?.passed && (
                        <span
                          className="inline-flex items-center gap-1 font-mono text-xs"
                          style={{ color: "var(--lime)" }}
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Passed{latestPercent !== null && ` (${latestPercent}%)`}
                        </span>
                      )}
                      {local && localStageResult?.passed && (
                        <span
                          className="inline-flex items-center gap-1 font-mono text-xs"
                          style={{ color: "var(--lime)" }}
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Passed ({localStageResult.score}%)
                        </span>
                      )}
                    </div>
                    <p className="text-sm font-medium">{stage.title} · Skill Test</p>
                  </div>
                  <button
                    type="button"
                    className="bhasa-btn-ghost text-xs"
                    onClick={() =>
                      setActiveSkillTest({
                        title: `${stage.title} · Skill Test`,
                        kind: "level",
                        level: examLevel?.id ?? stageTarget.examLevel,
                        unitId: stageCheckpointKey,
                        soulTreeNode: stageTarget.soulTreeNode,
                      })
                    }
                  >
                    <Award className="h-3.5 w-3.5" aria-hidden="true" />
                    {examLevel?.latest?.passed || localStageResult?.passed
                      ? "Retake Skill Test"
                      : "Take Skill Test →"}
                  </button>
                </div>
              </section>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}

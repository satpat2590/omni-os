import {
  ArrowLeft,
  Award,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Compass,
  Link2,
  Mic,
  PenTool,
  Play,
  Sparkles,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Handwriting } from "../components/Handwriting";
import { Lesson } from "../components/Lesson";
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
  type ItemProgressState,
  type LanguageBundle,
  type RoadmapUnitView,
} from "../lib/roadmap";
import { hashForRoute } from "../lib/router";
import type { SessionState } from "../lib/session";
import {
  type ExamSummary,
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

function stateBadgeStyle(state: ItemProgressState): { bg: string; fg: string; label: string } {
  switch (state) {
    case "stabilized":
      return { bg: "rgba(159, 232, 112, 0.22)", fg: "var(--lime)", label: "Stabilized" };
    case "learned":
      return { bg: "rgba(159, 232, 112, 0.12)", fg: "var(--lime)", label: "Learned" };
    case "due":
      return { bg: "rgba(246, 196, 83, 0.18)", fg: "var(--accent-amber)", label: "Due" };
    case "learning":
      return { bg: "rgba(255, 255, 255, 0.08)", fg: "var(--ink)", label: "Learning" };
    case "new":
      return { bg: "var(--surface-2)", fg: "var(--ink-muted)", label: "New" };
  }
}

function describeUnitBreakdown(unit: RoadmapUnitView): string {
  const parts: string[] = [];
  if (unit.handwritingItemIds.length) {
    parts.push(`${unit.handwritingItemIds.length} characters · Trace + Read`);
  } else if (unit.practiceItemIds.length) {
    parts.push(`${unit.practiceItemIds.length} recall cards`);
  }
  if (unit.audioItemIds.length) parts.push(`${unit.audioItemIds.length} listening`);
  if (unit.passageItemIds.length) parts.push(`${unit.passageItemIds.length} story`);
  return parts.join(" · ") || `${unit.totalCount} items`;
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
  const [expandedUnitId, setExpandedUnitId] = useState<string | null>(null);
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
    setExpandedUnitId(null);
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
          onCompleted={handlePracticeSaved}
          onClose={() => setActiveSkillTest(null)}
        />
      </section>
    );
  }

  if (studioPanel && conn) {
    return (
      <section aria-labelledby="language-roadmap-title" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setStudioPanel(null)}>
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            Back to {lang.name} map
          </button>
          <span className="bhasa-cap">{lang.name} · Practice Studio</span>
        </div>

        {studioPanel === "lesson" && (
          <Lesson
            conn={conn}
            pack={packId}
            backup={backup}
            onSaved={handlePracticeSaved}
            autoStart
            linkedTaskId={dharmaTaskId}
            linkedTaskTitle={dharmaTaskTitle}
            hideTaskPicker
            onBackToRoadmap={() => setStudioPanel(null)}
          />
        )}
        {studioPanel === "handwriting" && (
          <Handwriting
            conn={conn}
            pack={packId}
            dharmaTaskId={dharmaTaskId}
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
            onQueued={handlePracticeSaved}
            autoOpen
          />
        )}
        {studioPanel === "shadowing" && (
          <Shadowing
            conn={conn}
            pack={packId}
            dharmaTaskId={dharmaTaskId}
            onSaved={handlePracticeSaved}
            autoOpen
          />
        )}
      </section>
    );
  }

  const nextUnit = roadmap?.nextUnit ?? allUnits[0] ?? null;

  return (
    <section aria-labelledby="language-roadmap-title" className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <a href={hashForRoute({ name: "packs" })} className="bhasa-btn-ghost text-xs">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          All languages
        </a>

        {/* Compact Omni & Soul Tree / Local Mode Chip */}
        {local ? (
          <a href={hashForRoute({ name: "connect" })} className="bhasa-btn-ghost text-xs">
            <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
            Local mode · Connect Omni
          </a>
        ) : (
          <button
            type="button"
            className="bhasa-btn-ghost text-xs"
            aria-expanded={showTreeDrawer}
            onClick={() => setShowTreeDrawer((prev) => !prev)}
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
        )}
      </div>

      {/* Compact Language Map Header */}
      <header className="bhasa-card space-y-4 p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              {lang.nativeName && (
                <span
                  lang={pack.locale}
                  className="rounded-md px-2.5 py-0.5 text-sm font-semibold"
                  style={{ background: "var(--surface-active)", color: "var(--lime)" }}
                >
                  {lang.nativeName}
                </span>
              )}
              {nextUnit && (
                <span className="bhasa-cap">
                  {formatLevelBadge(nextUnit.level)} · Unit {nextUnit.stepNumber} of {allUnits.length}
                </span>
              )}
            </div>
            <h1 id="language-roadmap-title" className="text-2xl font-semibold tracking-tight">
              {lang.name}
            </h1>
            <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
              {lang.tagline}
            </p>
          </div>

          <div className="flex flex-wrap gap-2">
            {nextUnit ? (
              <a
                href={hashForRoute({ name: "unit", packId, unitId: nextUnit.unitId })}
                className="bhasa-btn-primary text-sm"
              >
                <Play className="h-4 w-4" aria-hidden="true" />
                {nextUnit.status === "current" && nextUnit.learnedCount > 0
                  ? "Continue Unit →"
                  : "Start Unit →"}
              </a>
            ) : (
              <button
                type="button"
                className="bhasa-btn-primary text-sm"
                onClick={() => setStudioPanel("lesson")}
              >
                <Play className="h-4 w-4" aria-hidden="true" />
                Start Practice
              </button>
            )}
            {dueCount > 0 && (
              <button
                type="button"
                className="bhasa-btn-ghost text-sm"
                onClick={() => setStudioPanel("lesson")}
              >
                Review Due ({dueCount})
              </button>
            )}
          </div>
        </div>

        {/* Unified Progress Bar */}
        <div className="space-y-1.5">
          <div className="flex justify-between font-mono text-xs">
            <span style={{ color: "var(--ink-muted)" }}>
              {allUnits.length
                ? `${completedUnits} of ${allUnits.length} units complete · ${learnedCount}/${totalCount} items`
                : `${learnedCount} of ${totalCount} items learned`}
            </span>
            <span style={{ color: "var(--lime)" }}>{unitPct}%</span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full" style={{ background: "var(--surface-2)" }}>
            <div
              className="h-full rounded-full transition-all"
              style={{ width: `${unitPct}%`, background: "var(--lime)" }}
            />
          </div>
        </div>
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
                  const score = Math.round((node.projection?.demonstrated_score ?? 0) * 100);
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
          {roadmap.stages.map((stage) => {
            const examLevel = matchingExam?.levels.find(
              (lvl) => lvl.id.toLowerCase() === stage.level.toLowerCase(),
            );
            const stageCheckpointKey = `${packId}:${stage.stageId}`;
            const localStageResult = localCheckpoints[stageCheckpointKey];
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
              <section key={stage.stageId} aria-label={stage.title} className="space-y-3">
                <div className="flex flex-wrap items-baseline justify-between gap-2 px-1">
                  <div>
                    <span className="bhasa-cap">{formatLevelBadge(stage.level)}</span>
                    <h2 className="text-lg font-semibold">{stage.title}</h2>
                  </div>
                  <span className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                    {stage.learnedCount}/{stage.totalCount} items · {stage.pct}%
                  </span>
                </div>

                <div className="bhasa-path-rail space-y-3">
                  {stage.units.map((unit) => {
                    const isCompleted = unit.status === "completed";
                    const isCurrent = unit.status === "current";
                    const isExpanded = expandedUnitId === unit.unitId;
                    const unitTarget = mapUnitToSkillTarget(packId, unit);

                    return (
                      <div key={unit.unitId} className="relative">
                        <span
                          className={`bhasa-node-dot ${
                            isCompleted ? "bhasa-node-dot-done" : isCurrent ? "bhasa-node-dot-current" : ""
                          }`}
                          aria-hidden="true"
                        >
                          {isCompleted ? <Check className="h-3.5 w-3.5" /> : unit.stepNumber}
                        </span>

                        <div
                          className={
                            isCurrent ? "bhasa-unit-active space-y-3 p-5" : "bhasa-card space-y-2 p-4"
                          }
                        >
                          <div className="flex flex-wrap items-start justify-between gap-3">
                            <div className="space-y-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <h3 className="text-base font-semibold">{unit.title}</h3>
                                {isCurrent && (
                                  <span
                                    className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold uppercase"
                                    style={{ background: "var(--lime)", color: "#101110" }}
                                  >
                                    <Sparkles className="h-2.5 w-2.5" aria-hidden="true" />
                                    Up next
                                  </span>
                                )}
                              </div>
                              <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                                {describeUnitBreakdown(unit)}
                              </p>
                              {isCurrent && unit.summary && (
                                <p className="text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
                                  {unit.summary}
                                </p>
                              )}
                            </div>

                            <div className="flex flex-wrap items-center gap-2">
                              <a
                                href={hashForRoute({ name: "unit", packId, unitId: unit.unitId })}
                                className={
                                  isCurrent ? "bhasa-btn-primary text-xs" : "bhasa-btn-ghost text-xs"
                                }
                              >
                                {isCompleted
                                  ? "Practice again"
                                  : isCurrent
                                    ? unit.learnedCount > 0
                                      ? "Continue Unit →"
                                      : "Start Unit →"
                                    : "Open Unit"}
                              </a>
                              <button
                                type="button"
                                className="bhasa-btn-ghost px-2 py-1 text-xs"
                                aria-expanded={isExpanded}
                                onClick={() =>
                                  setExpandedUnitId((prev) => (prev === unit.unitId ? null : unit.unitId))
                                }
                              >
                                {isExpanded ? (
                                  <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                                ) : (
                                  <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                                )}
                                <span className="sr-only">Preview items</span>
                              </button>
                            </div>
                          </div>

                          {/* Intra-unit progress bar */}
                          {unit.learnedCount > 0 && (
                            <div className="flex items-center gap-2">
                              <div
                                className="h-1.5 flex-1 overflow-hidden rounded-full"
                                style={{ background: "var(--surface-2)" }}
                              >
                                <div
                                  className="h-full rounded-full"
                                  style={{ width: `${unit.pct}%`, background: "var(--lime)" }}
                                />
                              </div>
                              <span className="font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                                {unit.learnedCount}/{unit.totalCount}
                              </span>
                            </div>
                          )}

                          {/* Expandable Item Preview */}
                          {isExpanded && (
                            <div
                              className="space-y-2 border-t pt-3"
                              style={{ borderColor: "var(--border-subtle)" }}
                            >
                              <ul className="grid gap-1.5 sm:grid-cols-2">
                                {unit.items.map(({ item, state, label, sublabel }) => {
                                  const badge = stateBadgeStyle(state);
                                  return (
                                    <li
                                      key={item.item_id}
                                      className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs"
                                      style={{ background: "var(--surface-2)" }}
                                    >
                                      <span className="truncate">
                                        <strong lang={pack.locale}>{label}</strong>
                                        {sublabel && (
                                          <span className="ml-1.5" style={{ color: "var(--ink-muted)" }}>
                                            {sublabel}
                                          </span>
                                        )}
                                      </span>
                                      <span
                                        className="shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px]"
                                        style={{ background: badge.bg, color: badge.fg }}
                                      >
                                        {badge.label}
                                      </span>
                                    </li>
                                  );
                                })}
                              </ul>
                              <div className="flex justify-end">
                                <button
                                  type="button"
                                  className="bhasa-btn-ghost text-xs"
                                  onClick={() =>
                                    setActiveSkillTest({
                                      title: `${unit.title} · Skill Check`,
                                      kind: "check",
                                      level: unitTarget.examLevel,
                                      skill: unitTarget.examSkill,
                                      unitId: unit.unitId,
                                      soulTreeNode: unitTarget.soulTreeNode,
                                    })
                                  }
                                >
                                  <Award className="h-3.5 w-3.5" aria-hidden="true" />
                                  Skill Check
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}

                  {/* Stage Skill Gate / Atma Level Exam Checkpoint */}
                  <div className="relative">
                    <span className="bhasa-node-dot" aria-hidden="true">
                      <Award className="h-3.5 w-3.5" style={{ color: "var(--lime)" }} />
                    </span>
                    <div className="bhasa-checkpoint-card flex flex-wrap items-center justify-between gap-3 p-4">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="bhasa-cap">
                            {local ? "Stage Checkpoint" : "Atma Soul Tree Gate"}
                          </span>
                          {examLevel?.latest?.passed && (
                            <span
                              className="inline-flex items-center gap-1 font-mono text-xs"
                              style={{ color: "var(--lime)" }}
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                              Passed ({Math.round(examLevel.latest.score)}%)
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
                  </div>
                </div>
              </section>
            );
          })}
        </div>
      ) : null}

      {/* Tucked Practice Studio Strip */}
      <div className="bhasa-card space-y-2.5 p-4">
        <span className="bhasa-cap">Practice Studio · Free Practice</span>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="bhasa-btn-ghost text-xs"
            onClick={() => setStudioPanel("handwriting")}
          >
            <PenTool className="h-3.5 w-3.5" aria-hidden="true" />
            Character Pad
          </button>
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setStudioPanel("reader")}>
            <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
            Story Library
          </button>
          <button
            type="button"
            className="bhasa-btn-ghost text-xs"
            onClick={() => setStudioPanel("shadowing")}
          >
            <Mic className="h-3.5 w-3.5" aria-hidden="true" />
            Pronunciation Lab
          </button>
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setStudioPanel("lesson")}>
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            Quick Review
          </button>
        </div>
      </div>
    </section>
  );
}

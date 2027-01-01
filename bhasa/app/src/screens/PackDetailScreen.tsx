import {
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Compass,
  GraduationCap,
  Mic,
  PenTool,
  Play,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Handwriting } from "../components/Handwriting";
import { Lesson, type LessonNextStep, type LessonUnitScope } from "../components/Lesson";
import { Reader } from "../components/Reader";
import { Shadowing } from "../components/Shadowing";
import {
  DharmaGoalBar,
  readStoredDharmaPreference,
  resolveDharmaTaskForPack,
  StudyContext,
  writeStoredDharmaPreference,
} from "../components/StudyContext";
import { callAuthed } from "../lib/api";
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

interface PackDetailScreenProps {
  onSaved: () => void;
  packId: string;
  session: SessionState;
}

type StudioTab = "roadmap" | "lesson" | "handwriting" | "reader" | "shadowing";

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

export function PackDetailScreen({ packId, session, onSaved }: PackDetailScreenProps) {
  const pack = session.packs.find((p) => p.pack_id === packId);
  const conn = session.connection;
  const backup =
    conn && pack && session.diagnostics?.owner_id != null
      ? { scope: learner(conn, session.diagnostics.owner_id), hash: pack.content_hash }
      : undefined;
  const hints = session.diagnostics?.exam_readiness_hint.filter((h) => h.pack_id === packId) ?? [];

  const [bundle, setBundle] = useState<LanguageBundle | null>(null);
  const [bundleLoading, setBundleLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<StudioTab>("roadmap");
  const [expandedUnitId, setExpandedUnitId] = useState<string | null>(null);
  const [scopedUnit, setScopedUnit] = useState<RoadmapUnitView | null>(null);
  const [autoTrigger, setAutoTrigger] = useState(false);
  const [dharmaTaskId, setDharmaTaskId] = useState<number | undefined>(() =>
    conn ? resolveDharmaTaskForPack(conn, packId, session.dharmaTasks)?.id : undefined,
  );
  const [dharmaTaskTitle, setDharmaTaskTitle] = useState<string | undefined>(() =>
    conn ? resolveDharmaTaskForPack(conn, packId, session.dharmaTasks)?.title : undefined,
  );

  useEffect(() => {
    const resolved = conn ? resolveDharmaTaskForPack(conn, packId, session.dharmaTasks) : undefined;
    setDharmaTaskId(resolved?.id);
    setDharmaTaskTitle(resolved?.title);
    setActiveTab("roadmap");
    setScopedUnit(null);
    setExpandedUnitId(null);
  }, [conn, packId, session.dharmaTasks]);

  const handleSelectDharmaTask = useCallback(
    (id: number | undefined, title?: string, explicit = false) => {
      setDharmaTaskId(id);
      setDharmaTaskTitle(id ? title : undefined);
      if (conn && explicit) {
        writeStoredDharmaPreference(conn, packId, id ? { mode: "task", taskId: id } : { mode: "none" });
      }
    },
    [conn, packId],
  );

  const loadBundle = useCallback(async () => {
    if (!conn || !pack) return;
    setBundleLoading(true);
    try {
      const res = await callAuthed<LanguageBundle>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(packId)}?include_annotated=true`,
      );
      if (res && Array.isArray(res.items)) {
        setBundle(res);
      }
    } catch {
      // Offline or lightweight test mocks without bundle endpoint keep working via fallback summary.
    } finally {
      setBundleLoading(false);
    }
  }, [conn, pack, packId]);

  useEffect(() => {
    void loadBundle();
  }, [loadBundle]);

  const handlePracticeSaved = useCallback(() => {
    onSaved();
    void loadBundle();
  }, [loadBundle, onSaved]);

  const roadmap = useMemo(() => (bundle ? buildLanguageRoadmap(bundle) : null), [bundle]);

  const activeUnitNodes = useMemo(() => {
    const targetUnit = scopedUnit ?? roadmap?.nextUnit;
    if (!targetUnit) return undefined;
    return targetUnit.items
      .map((entry) => entry.item.soul_tree_node)
      .filter((node): node is string => Boolean(node));
  }, [roadmap, scopedUnit]);

  useEffect(() => {
    if (!conn || !session.dharmaTasks.length) return;
    const pref = readStoredDharmaPreference(conn, packId);
    if (pref.mode !== "auto") return;
    const resolved = resolveDharmaTaskForPack(conn, packId, session.dharmaTasks, activeUnitNodes);
    if (resolved) {
      setDharmaTaskId(resolved.id);
      setDharmaTaskTitle(resolved.title);
    }
  }, [activeUnitNodes, conn, packId, session.dharmaTasks]);

  useEffect(() => {
    if (roadmap?.nextUnit && expandedUnitId === null) {
      setExpandedUnitId(roadmap.nextUnit.unitId);
    }
  }, [expandedUnitId, roadmap]);

  const lang = roadmap?.language ?? describeLanguage(pack ?? { pack_id: packId });
  const totalCount =
    roadmap?.totalCount ?? (hints.reduce((acc, h) => acc + h.total_items, 0) || (pack?.item_count ?? 0));
  const stabilizedCount = roadmap?.stabilizedCount ?? hints.reduce((acc, h) => acc + h.stable_items, 0);
  const learnedCount =
    roadmap?.learnedCount ?? hints.reduce((acc, h) => acc + (h.learned_items ?? h.stable_items), 0);
  const learningCount = roadmap?.learningCount ?? 0;
  const dueCount = roadmap?.dueCount ?? session.diagnostics?.due_count ?? 0;
  const overallPct = totalCount ? Math.min(100, Math.round((100 * learnedCount) / totalCount)) : 0;

  const launchUnitActivity = useCallback((unit: RoadmapUnitView, tab: Exclude<StudioTab, "roadmap">) => {
    setScopedUnit(unit);
    setAutoTrigger(true);
    setActiveTab(tab);
  }, []);

  const launchBestActivity = useCallback(
    (unit: RoadmapUnitView) => {
      if (unit.practiceItemIds.length) launchUnitActivity(unit, "lesson");
      else if (unit.handwritingItemIds.length) launchUnitActivity(unit, "handwriting");
      else if (unit.passageItemIds.length) launchUnitActivity(unit, "reader");
      else if (unit.audioItemIds.length) launchUnitActivity(unit, "shadowing");
    },
    [launchUnitActivity],
  );

  function openGeneralTab(tab: StudioTab) {
    setScopedUnit(null);
    setAutoTrigger(tab !== "roadmap");
    setActiveTab(tab);
  }

  const lessonUnitScope: LessonUnitScope | undefined = scopedUnit
    ? {
        id: scopedUnit.unitId,
        title: scopedUnit.title,
        itemIds: scopedUnit.practiceItemIds.length
          ? scopedUnit.practiceItemIds
          : scopedUnit.items.map((i) => i.item.item_id),
        level: scopedUnit.level,
      }
    : undefined;

  const lessonNextStep: LessonNextStep | undefined = useMemo(() => {
    if (!scopedUnit || !roadmap) return undefined;
    const allUnits = roadmap.stages.flatMap((s) => s.units);
    const liveUnit = allUnits.find((u) => u.unitId === scopedUnit.unitId) ?? scopedUnit;
    const isUnlearned = (state: ItemProgressState) =>
      state === "new" || state === "learning" || state === "due";
    const practiceSet = new Set(liveUnit.practiceItemIds);
    const remainingPractice = liveUnit.items.some(
      (entry) => practiceSet.has(entry.item.item_id) && isUnlearned(entry.state),
    );
    if (remainingPractice) return undefined;

    const audioSet = new Set(liveUnit.audioItemIds);
    if (liveUnit.items.some((entry) => audioSet.has(entry.item.item_id) && isUnlearned(entry.state))) {
      return {
        label: `Continue unit · Shadow audio (${liveUnit.audioItemIds.length}) →`,
        onContinue: () => launchUnitActivity(liveUnit, "shadowing"),
      };
    }

    const passageSet = new Set(liveUnit.passageItemIds);
    if (liveUnit.items.some((entry) => passageSet.has(entry.item.item_id) && isUnlearned(entry.state))) {
      return {
        label: `Continue unit · Read stories (${liveUnit.passageItemIds.length}) →`,
        onContinue: () => launchUnitActivity(liveUnit, "reader"),
      };
    }

    const idx = allUnits.findIndex((u) => u.unitId === liveUnit.unitId);
    const candidate =
      roadmap.nextUnit && roadmap.nextUnit.unitId !== liveUnit.unitId
        ? roadmap.nextUnit
        : idx >= 0
          ? allUnits[idx + 1]
          : undefined;
    if (!candidate) return undefined;
    return {
      label: `Continue to ${candidate.title} →`,
      onContinue: () => launchBestActivity(candidate),
    };
  }, [launchBestActivity, launchUnitActivity, roadmap, scopedUnit]);

  return (
    <section aria-labelledby="language-roadmap-title" className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <a href={hashForRoute({ name: "packs" })} className="bhasa-btn-ghost text-xs">
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          All languages
        </a>
        {activeTab !== "roadmap" && (
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setActiveTab("roadmap")}>
            <Compass className="h-3.5 w-3.5" aria-hidden="true" />
            Back to {lang.name} roadmap
          </button>
        )}
      </div>

      {!pack ? (
        <div className="bhasa-card space-y-2 p-6">
          <h1 id="language-roadmap-title" className="text-xl font-semibold">
            Language “{packId}” not found
          </h1>
          <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
            {session.phase === "unconfigured"
              ? "Connect your Omni host to load language roadmaps."
              : "This language is not loaded on your connected host yet."}
          </p>
        </div>
      ) : (
        <>
          {/* Language Hero & Progression Overview */}
          <div className="bhasa-card space-y-4 p-6">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="space-y-1.5">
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
                  <span className="bhasa-cap">Language Roadmap</span>
                </div>
                <h1 id="language-roadmap-title" className="text-2xl font-semibold tracking-tight">
                  {lang.name}
                </h1>
                <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                  {lang.tagline}
                </p>
              </div>

              <div className="flex flex-wrap gap-2">
                {roadmap?.nextUnit ? (
                  <button
                    type="button"
                    className="bhasa-btn-primary text-sm"
                    onClick={() => {
                      const next = roadmap.nextUnit;
                      if (!next) return;
                      if (next.practiceItemIds.length) launchUnitActivity(next, "lesson");
                      else if (next.handwritingItemIds.length) launchUnitActivity(next, "handwriting");
                      else if (next.passageItemIds.length) launchUnitActivity(next, "reader");
                      else if (next.audioItemIds.length) launchUnitActivity(next, "shadowing");
                    }}
                  >
                    <Play className="h-4 w-4" aria-hidden="true" />
                    Continue · {roadmap.nextUnit.title.replace(/^Unit \d+\s*·\s*/i, "")}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="bhasa-btn-primary text-sm"
                    onClick={() => openGeneralTab("lesson")}
                  >
                    <Play className="h-4 w-4" aria-hidden="true" />
                    Start practice
                  </button>
                )}
                {dueCount > 0 && (
                  <button
                    type="button"
                    className="bhasa-btn-ghost text-sm"
                    onClick={() => openGeneralTab("lesson")}
                  >
                    Review due ({dueCount})
                  </button>
                )}
              </div>
            </div>

            {/* Progression Bar & Counts */}
            <div className="space-y-2 pt-1">
              <div className="flex flex-wrap justify-between gap-2 font-mono text-xs">
                <div className="flex flex-wrap gap-4">
                  <span style={{ color: "var(--lime)" }}>
                    {learnedCount} / {totalCount} learned
                  </span>
                  {stabilizedCount > 0 && (
                    <span style={{ color: "var(--ink-muted)" }}>{stabilizedCount} stabilized (7d+)</span>
                  )}
                  {learningCount > 0 && (
                    <span style={{ color: "var(--ink)" }}>{learningCount} in progress</span>
                  )}
                  <span style={{ color: dueCount > 0 ? "var(--accent-amber)" : "var(--ink-muted)" }}>
                    {dueCount} due now
                  </span>
                </div>
                <span style={{ color: "var(--ink-muted)" }}>{overallPct}% complete</span>
              </div>
              <div
                className="h-2 w-full overflow-hidden rounded-full"
                style={{ background: "var(--surface-2)" }}
              >
                <div
                  className="h-full rounded-full transition-all"
                  style={{ width: `${overallPct}%`, background: "var(--lime)" }}
                />
              </div>
            </div>
          </div>

          {/* Persistent Dharma Goal Link */}
          {conn && (
            <DharmaGoalBar
              key={JSON.stringify(["dharma-goal", conn.bridge, conn.connectionId, packId])}
              conn={conn}
              pack={packId}
              selectedTaskId={dharmaTaskId}
              initialTasks={session.dharmaTasks}
              unitNodes={activeUnitNodes}
              onSelectTask={handleSelectDharmaTask}
            />
          )}

          {/* Weak Spots / Focus Pins & Ready Exam Handoff */}
          {conn && (
            <StudyContext
              key={JSON.stringify(["study", conn.bridge, conn.connectionId, packId])}
              conn={conn}
              pack={packId}
              profile={session.diagnostics}
              refresh={handlePracticeSaved}
            />
          )}

          {/* Mode Tabs: Guided Roadmap vs Direct Practice Tools */}
          <nav
            aria-label="Language study modes"
            className="flex flex-wrap gap-1.5 rounded-xl border p-1.5"
            style={{ background: "var(--surface-1)", borderColor: "var(--border-subtle)" }}
          >
            {(
              [
                { id: "roadmap", label: "Roadmap", icon: Compass },
                { id: "lesson", label: "Lesson Drill", icon: Play },
                { id: "handwriting", label: "Handwriting", icon: PenTool },
                { id: "reader", label: "Stories", icon: BookOpen },
                { id: "shadowing", label: "Listening", icon: Mic },
              ] as const
            ).map((tab) => {
              const Icon = tab.icon;
              const current = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={current}
                  onClick={() => openGeneralTab(tab.id)}
                  className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors"
                  style={{
                    background: current ? "var(--surface-active)" : "transparent",
                    color: current ? "var(--lime)" : "var(--ink-muted)",
                    border: "none",
                    cursor: "pointer",
                  }}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  {tab.label}
                </button>
              );
            })}
          </nav>

          {/* Active Practice Workspace (when practicing a unit or direct tool) */}
          {activeTab === "lesson" && conn && (
            <Lesson
              backup={backup}
              key={JSON.stringify([
                conn.bridge,
                conn.connectionId,
                packId,
                pack.content_hash,
                session.diagnostics?.owner_id,
                lessonUnitScope?.id ?? "all",
              ])}
              conn={conn}
              pack={packId}
              unit={lessonUnitScope}
              autoStart={autoTrigger}
              practiceAgain={scopedUnit?.status === "completed"}
              nextStep={lessonNextStep}
              onBackToRoadmap={() => setActiveTab("roadmap")}
              linkedTaskId={dharmaTaskId}
              linkedTaskTitle={dharmaTaskTitle}
              hideTaskPicker
              onSaved={handlePracticeSaved}
            />
          )}

          {activeTab === "handwriting" && conn && (
            <Handwriting
              key={JSON.stringify([
                "ink",
                conn.bridge,
                conn.connectionId,
                packId,
                scopedUnit?.unitId ?? "all",
              ])}
              conn={conn}
              pack={packId}
              filterItemIds={scopedUnit?.handwritingItemIds}
              unitTitle={scopedUnit?.title}
              autoOpen={autoTrigger}
              dharmaTaskId={dharmaTaskId}
              onSaved={handlePracticeSaved}
            />
          )}

          {activeTab === "reader" && conn && (
            <Reader
              backup={backup}
              onQueued={handlePracticeSaved}
              key={JSON.stringify([
                "reader",
                backup?.scope,
                backup?.hash,
                conn.bridge,
                conn.connectionId,
                packId,
                scopedUnit?.unitId ?? "all",
              ])}
              conn={conn}
              pack={packId}
              dharmaTaskId={dharmaTaskId}
              onSaved={handlePracticeSaved}
              filterItemIds={scopedUnit?.passageItemIds}
              autoOpen={autoTrigger}
            />
          )}

          {activeTab === "shadowing" && conn && (
            <Shadowing
              key={JSON.stringify([
                "audio",
                conn.bridge,
                conn.connectionId,
                packId,
                scopedUnit?.unitId ?? "all",
              ])}
              conn={conn}
              pack={packId}
              unitTitle={scopedUnit?.title}
              dharmaTaskId={dharmaTaskId}
              onSaved={handlePracticeSaved}
              filterItemIds={scopedUnit?.audioItemIds}
              autoOpen={autoTrigger}
            />
          )}

          {/* Visual Step-by-Step Roadmap */}
          {activeTab === "roadmap" && (
            <div className="space-y-8">
              {bundleLoading && !roadmap && (
                <div className="bhasa-card space-y-3 p-6" aria-busy="true">
                  <div className="bhasa-cap">Loading {lang.name} roadmap…</div>
                  <div className="h-24 animate-pulse rounded-lg" style={{ background: "var(--surface-2)" }} />
                </div>
              )}

              {roadmap ? (
                roadmap.stages.map((stage) => {
                  const stageHint = hints.find((h) => h.level === stage.level);
                  return (
                    <section key={stage.stageId} aria-label={stage.title} className="space-y-4">
                      {/* Stage Header */}
                      <div className="flex flex-wrap items-end justify-between gap-2 px-1">
                        <div>
                          <div className="flex items-center gap-2">
                            <span
                              className="rounded px-2 py-0.5 font-mono text-xs font-semibold uppercase"
                              style={{ background: "var(--surface-active)", color: "var(--lime)" }}
                            >
                              {formatLevelBadge(stage.level)}
                            </span>
                            <h2 className="text-lg font-semibold">{stage.title}</h2>
                          </div>
                          {stage.summary && (
                            <p className="mt-1 text-xs" style={{ color: "var(--ink-muted)" }}>
                              {stage.summary}
                            </p>
                          )}
                        </div>
                        <span className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                          {stage.learnedCount}/{stage.totalCount} learned ({stage.pct}%)
                        </span>
                      </div>

                      {/* Connected Vertical Timeline of Units */}
                      <ol
                        className="relative space-y-4 border-l-2 pl-5 ml-3"
                        style={{ borderColor: "var(--border-subtle)" }}
                      >
                        {stage.units.map((unit) => {
                          const expanded = expandedUnitId === unit.unitId;
                          const isCurrent = unit.status === "current";
                          const isCompleted = unit.status === "completed";
                          return (
                            <li key={unit.unitId} className="relative">
                              {/* Timeline Node Marker */}
                              <span
                                aria-hidden="true"
                                className="absolute -left-[1.85rem] top-5 flex h-6 w-6 items-center justify-center rounded-full border font-mono text-xs font-bold"
                                style={{
                                  background: isCompleted
                                    ? "var(--lime)"
                                    : isCurrent
                                      ? "var(--surface-active)"
                                      : "var(--surface-1)",
                                  borderColor:
                                    isCompleted || isCurrent ? "var(--lime)" : "var(--border-subtle)",
                                  color: isCompleted
                                    ? "#101110"
                                    : isCurrent
                                      ? "var(--lime)"
                                      : "var(--ink-muted)",
                                }}
                              >
                                {isCompleted ? "✓" : unit.stepNumber}
                              </span>

                              <div
                                className="bhasa-card space-y-4 p-5 transition-colors"
                                style={{
                                  borderColor: isCurrent
                                    ? "color-mix(in srgb, var(--lime) 55%, transparent)"
                                    : undefined,
                                }}
                              >
                                <div className="flex flex-wrap items-start justify-between gap-3">
                                  <div className="space-y-1">
                                    <div className="flex flex-wrap items-center gap-2">
                                      {isCurrent && (
                                        <span
                                          className="rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold uppercase"
                                          style={{
                                            background: "rgba(159, 232, 112, 0.16)",
                                            color: "var(--lime)",
                                          }}
                                        >
                                          Up next
                                        </span>
                                      )}
                                      {isCompleted && (
                                        <span
                                          className="inline-flex items-center gap-1 font-mono text-xs"
                                          style={{ color: "var(--lime)" }}
                                        >
                                          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                                          Completed
                                        </span>
                                      )}
                                      {unit.dueCount > 0 && (
                                        <span
                                          className="rounded-full px-2 py-0.5 font-mono text-[11px]"
                                          style={{
                                            background: "rgba(246, 196, 83, 0.18)",
                                            color: "var(--accent-amber)",
                                          }}
                                        >
                                          {unit.dueCount} due
                                        </span>
                                      )}
                                    </div>
                                    <h3 className="text-base font-semibold">{unit.title}</h3>
                                    <p
                                      className="text-xs leading-relaxed"
                                      style={{ color: "var(--ink-muted)" }}
                                    >
                                      {unit.summary}
                                    </p>
                                  </div>

                                  <button
                                    type="button"
                                    aria-expanded={expanded}
                                    onClick={() => setExpandedUnitId(expanded ? null : unit.unitId)}
                                    className="bhasa-btn-ghost text-xs"
                                  >
                                    {unit.learnedCount}/{unit.totalCount} learned
                                    {expanded ? (
                                      <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                                    ) : (
                                      <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                                    )}
                                  </button>
                                </div>

                                {/* Unit Progress Bar & Skill Tags */}
                                <div className="space-y-2">
                                  <div
                                    className="h-1.5 w-full overflow-hidden rounded-full"
                                    style={{ background: "var(--surface-2)" }}
                                  >
                                    <div
                                      className="h-full rounded-full transition-all"
                                      style={{ width: `${unit.pct}%`, background: "var(--lime)" }}
                                    />
                                  </div>
                                  <div className="flex flex-wrap gap-1.5">
                                    {unit.skills.map((skill) => (
                                      <span
                                        key={skill}
                                        className="rounded px-2 py-0.5 font-mono text-[11px]"
                                        style={{
                                          background: "var(--surface-2)",
                                          color: "var(--ink-muted)",
                                        }}
                                      >
                                        {skill}
                                      </span>
                                    ))}
                                  </div>
                                </div>

                                {/* 1-Click Unit Practice Actions */}
                                <div className="flex flex-wrap gap-2 pt-1">
                                  {unit.practiceItemIds.length > 0 && (
                                    <button
                                      type="button"
                                      className={
                                        isCurrent ? "bhasa-btn-primary text-xs" : "bhasa-btn-ghost text-xs"
                                      }
                                      onClick={() => launchUnitActivity(unit, "lesson")}
                                    >
                                      <Play className="h-3.5 w-3.5" aria-hidden="true" />
                                      Practice unit ({unit.practiceItemIds.length})
                                    </button>
                                  )}
                                  {unit.handwritingItemIds.length > 0 && (
                                    <button
                                      type="button"
                                      className="bhasa-btn-ghost text-xs"
                                      onClick={() => launchUnitActivity(unit, "handwriting")}
                                    >
                                      <PenTool className="h-3.5 w-3.5" aria-hidden="true" />
                                      Trace script ({unit.handwritingItemIds.length})
                                    </button>
                                  )}
                                  {unit.passageItemIds.length > 0 && (
                                    <button
                                      type="button"
                                      className={
                                        unit.practiceItemIds.length === 0 && isCurrent
                                          ? "bhasa-btn-primary text-xs"
                                          : "bhasa-btn-ghost text-xs"
                                      }
                                      onClick={() => launchUnitActivity(unit, "reader")}
                                    >
                                      <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
                                      Read stories ({unit.passageItemIds.length})
                                    </button>
                                  )}
                                  {unit.audioItemIds.length > 0 && (
                                    <button
                                      type="button"
                                      className="bhasa-btn-ghost text-xs"
                                      onClick={() => launchUnitActivity(unit, "shadowing")}
                                    >
                                      <Mic className="h-3.5 w-3.5" aria-hidden="true" />
                                      Shadow audio ({unit.audioItemIds.length})
                                    </button>
                                  )}
                                </div>

                                {/* Expandable Item Preview Chips */}
                                {expanded && (
                                  <div
                                    className="border-t pt-3"
                                    style={{ borderColor: "var(--border-subtle)" }}
                                  >
                                    <p className="bhasa-cap mb-2">Items in this unit</p>
                                    <div className="grid gap-2 sm:grid-cols-2">
                                      {unit.items.map(({ item, state, label, sublabel }) => {
                                        const badge = stateBadgeStyle(state);
                                        return (
                                          <div
                                            key={item.item_id}
                                            className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs"
                                            style={{
                                              background: "var(--surface-2)",
                                              borderColor: "var(--border-subtle)",
                                            }}
                                          >
                                            <div className="min-w-0">
                                              <div className="truncate font-medium" lang={pack.locale}>
                                                {label}
                                              </div>
                                              <div
                                                className="truncate text-[11px]"
                                                style={{ color: "var(--ink-muted)" }}
                                              >
                                                {sublabel}
                                              </div>
                                            </div>
                                            <span
                                              className="shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px]"
                                              style={{ background: badge.bg, color: badge.fg }}
                                            >
                                              {badge.label}
                                            </span>
                                          </div>
                                        );
                                      })}
                                    </div>
                                  </div>
                                )}
                              </div>
                            </li>
                          );
                        })}

                        {/* Stage Milestone Gate: Unseen Atma Level Exam */}
                        <li className="relative">
                          <span
                            aria-hidden="true"
                            className="absolute -left-[1.85rem] top-4 flex h-6 w-6 items-center justify-center rounded-full border"
                            style={{
                              background: stageHint?.ready_for_atma_exam ? "var(--lime)" : "var(--surface-1)",
                              borderColor: stageHint?.ready_for_atma_exam
                                ? "var(--lime)"
                                : "var(--border-subtle)",
                              color: stageHint?.ready_for_atma_exam ? "#101110" : "var(--lime)",
                            }}
                          >
                            <GraduationCap className="h-3.5 w-3.5" />
                          </span>
                          <div className="bhasa-card space-y-2 p-5">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <GraduationCap
                                  className="h-4 w-4"
                                  style={{ color: "var(--lime)" }}
                                  aria-hidden="true"
                                />
                                <h3 className="text-sm font-semibold">
                                  Stage Gate · Unseen Atma {formatLevelBadge(stage.level)} Level Exam
                                </h3>
                              </div>
                              <span
                                className="font-mono text-xs"
                                style={{
                                  color: stageHint?.ready_for_atma_exam ? "var(--lime)" : "var(--ink-muted)",
                                }}
                              >
                                {stageHint
                                  ? `${stageHint.stable_items}/${stageHint.total_items} stabilized (${stageHint.readiness_pct}%)`
                                  : `${stage.stabilizedCount}/${stage.totalCount} stabilized (${stage.pct}%)`}
                              </span>
                            </div>
                            <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                              {stageHint?.note ??
                                "Stabilize 80% of this stage’s items to reach exam readiness. Atma Level Exams remain the verified stage gate."}
                            </p>
                          </div>
                        </li>
                      </ol>
                    </section>
                  );
                })
              ) : (
                /* Fallback summary when bundle hasn't loaded (e.g. offline without cached bundle) */
                <div className="bhasa-card space-y-3 p-6">
                  <div className="flex items-center gap-2">
                    <GraduationCap className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
                    <h2 className="bhasa-cap">Stage Readiness</h2>
                  </div>
                  {hints.length === 0 ? (
                    <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                      Start practicing to track FSRS stability across stages. Atma Level Exams remain the sole
                      verified stage gate.
                    </p>
                  ) : (
                    <ul className="space-y-3">
                      {hints.map((h) => (
                        <li key={`${h.pack_id}:${h.level}`} className="space-y-1">
                          <div className="flex justify-between font-mono text-xs">
                            <span>{formatLevelBadge(h.level)}</span>
                            <span
                              style={{ color: h.ready_for_atma_exam ? "var(--lime)" : "var(--ink-muted)" }}
                            >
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
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}

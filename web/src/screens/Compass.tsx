import {
  type Compass as CompassIcon,
  GitBranch,
  Layers,
  Pin,
  Plus,
  Search,
  Sparkles,
  Target,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  type CompassExploreResponse,
  type CompassItem,
  type Connection,
  type Goal,
  type GoalAnchor,
  type SkillTree,
} from "../api/client";
import { buildSoulTreeIndex } from "../components/soul-tree/treeIndex";
import { domainPalette } from "../theme/domains";

interface Props {
  conn: Connection;
  canManage: boolean;
  skillTree: SkillTree | null;
  onFlash: (message: string) => void;
  onJumpToLeaf?: (nodeId: string) => void;
}

interface TreeLeafOption {
  node_id: string;
  name: string;
  category: string;
  path: string;
}

function formatCompassBackend(backend: string | null | undefined): string {
  if (backend === "onnx") return "ONNX MiniLM";
  if (backend === "lexical_fallback") return "Lexical fallback (no local model)";
  const trimmed = backend?.trim();
  if (trimmed) return trimmed;
  return "Local search";
}

interface DraftAnchor {
  node_id: string;
  tree_id: string | null;
  name: string;
  role: "target" | "supporting";
  source: "search" | "manual";
}

function flattenTreeNodes(tree: SkillTree | null): TreeLeafOption[] {
  if (!tree) return [];
  return buildSoulTreeIndex(tree)
    .nodes.filter((n) => n.kind === "tag" && n.id.includes("/"))
    .map((n) => ({
      node_id: n.id,
      name: n.name,
      category: n.category,
      path: n.path,
    }));
}

export function Compass({ conn, canManage, skillTree, onFlash, onJumpToLeaf }: Props) {
  const [explore, setExplore] = useState<CompassExploreResponse | null>(null);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Selected source node override (null = default to user's completed/point-bearing nodes)
  const [focusedNodeId, setFocusedNodeId] = useState<string | null>(null);

  // Local node search for inspecting any node without goals
  const [inspectQuery, setInspectQuery] = useState("");
  const [inspectResults, setInspectResults] = useState<CompassItem[]>([]);
  const [inspectBackend, setInspectBackend] = useState<string | null>(null);
  const [inspectTreeId, setInspectTreeId] = useState<string | null>(null);
  const [inspecting, setInspecting] = useState(false);

  // Goal creation form state (local node-picker + manual tree browse, zero LLM)
  const [showGoalForm, setShowGoalForm] = useState(false);
  const [goalTitle, setGoalTitle] = useState("");
  const [goalDescription, setGoalDescription] = useState("");
  const [goalPriority, setGoalPriority] = useState<"primary" | "exploring">("exploring");
  const [pickerQuery, setPickerQuery] = useState("");
  const [pickerResults, setPickerResults] = useState<CompassItem[]>([]);
  const [pickerBackend, setPickerBackend] = useState<string | null>(null);
  const [pickerTreeId, setPickerTreeId] = useState<string | null>(null);
  const [pickerSearching, setPickerSearching] = useState(false);
  const [draftAnchors, setDraftAnchors] = useState<DraftAnchor[]>([]);
  const [savingGoal, setSavingGoal] = useState(false);

  const activeTreeId = explore?.tree_id ?? null;
  const treeOptions = useMemo(() => flattenTreeNodes(skillTree), [skillTree]);

  const activeGoalNodeSet = useMemo(() => {
    const set = new Set<string>();
    if (!activeTreeId) return set;
    for (const g of goals) {
      if (g.status !== "active") continue;
      for (const a of g.anchors ?? []) {
        if (a.tree_id === activeTreeId) {
          set.add(a.node_id);
        }
      }
    }
    return set;
  }, [activeTreeId, goals]);

  const loadCompass = useCallback(
    async (nodeOverride: string | null) => {
      setLoading(true);
      setError(null);
      try {
        const [exp, goalResp] = await Promise.all([
          api.compassExplore(conn, nodeOverride ? { node_ids: [nodeOverride] } : {}),
          api.listGoals(conn),
        ]);
        setExplore(exp);
        setGoals(goalResp.goals ?? []);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not load Atma Compass.");
      } finally {
        setLoading(false);
      }
    },
    [conn],
  );

  useEffect(() => {
    void loadCompass(focusedNodeId);
  }, [focusedNodeId, loadCompass]);

  const runInspectSearch = async (query: string) => {
    const q = query.trim();
    if (!q) {
      setInspectResults([]);
      return;
    }
    setInspecting(true);
    try {
      const res = await api.compassSearch(conn, q, 6);
      setInspectResults(res.results ?? []);
      setInspectBackend(res.backend ?? null);
      setInspectTreeId(res.tree_id ?? null);
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Search failed.");
    } finally {
      setInspecting(false);
    }
  };

  const runPickerSearch = async (query: string) => {
    const q = query.trim();
    if (!q) {
      setPickerResults([]);
      setPickerBackend(null);
      setPickerTreeId(null);
      return;
    }
    setPickerSearching(true);
    try {
      const res = await api.compassSearch(conn, q, 8);
      setPickerResults(res.results ?? []);
      setPickerBackend(res.backend ?? null);
      setPickerTreeId(res.tree_id ?? null);
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Node search failed.");
    } finally {
      setPickerSearching(false);
    }
  };

  const addDraftAnchor = (
    nodeId: string,
    name: string,
    source: "search" | "manual",
    treeId: string | null = activeTreeId,
    role: "target" | "supporting" = "target",
  ) => {
    const resolvedTreeId = treeId ?? activeTreeId;
    setDraftAnchors((prev) => {
      if (prev.some((a) => a.node_id === nodeId && (a.tree_id ?? null) === (resolvedTreeId ?? null))) {
        return prev;
      }
      return [...prev, { node_id: nodeId, tree_id: resolvedTreeId, name, role, source }];
    });
  };

  const pinItemToGoalDraft = (item: CompassItem, treeId: string | null = activeTreeId) => {
    setShowGoalForm(true);
    if (!goalTitle.trim()) {
      setGoalTitle(`Explore ${item.name}`);
    }
    addDraftAnchor(item.node_id, item.name, "search", treeId, "target");
  };

  const handleCreateGoal = async () => {
    if (!goalTitle.trim()) return;
    setSavingGoal(true);
    try {
      await api.createGoal(conn, {
        title: goalTitle.trim(),
        description: goalDescription.trim(),
        priority: goalPriority,
        status: "active",
        anchors: draftAnchors.map((a) => ({
          node_id: a.node_id,
          ...(a.tree_id ? { tree_id: a.tree_id } : {}),
          role: a.role,
          source: a.source,
        })),
      });
      setGoalTitle("");
      setGoalDescription("");
      setDraftAnchors([]);
      setPickerQuery("");
      setPickerResults([]);
      setShowGoalForm(false);
      onFlash("Goal saved.");
      await loadCompass(focusedNodeId);
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Could not save goal.");
    } finally {
      setSavingGoal(false);
    }
  };

  const handleGoalStatus = async (goalId: number, status: Goal["status"]) => {
    try {
      await api.updateGoal(conn, goalId, { status });
      await loadCompass(focusedNodeId);
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Could not update goal.");
    }
  };

  const handleDeleteGoal = async (goalId: number) => {
    try {
      await api.deleteGoal(conn, goalId);
      await loadCompass(focusedNodeId);
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Could not delete goal.");
    }
  };

  const renderLane = (
    title: string,
    subtitle: string,
    icon: typeof CompassIcon,
    items: CompassItem[],
    emptyText: string,
  ) => {
    const Icon = icon;
    return (
      <section
        className="rounded-lg border p-4"
        style={{ background: "var(--surface-1)", borderColor: "var(--border-subtle)" }}
      >
        <div className="mb-3 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Icon className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
            <h2 className="font-display text-sm font-semibold" style={{ color: "var(--ink-primary)" }}>
              {title}
            </h2>
          </div>
          <span className="studio-cap">{subtitle}</span>
        </div>

        {items.length === 0 ? (
          <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
            {emptyText}
          </p>
        ) : (
          <div className="space-y-2">
            {items.map((item) => {
              const palette = domainPalette(item.category);
              const isGoalAnchor = activeGoalNodeSet.has(item.node_id);
              return (
                <div
                  key={`${title}-${item.node_id}`}
                  className="rounded-md border p-3 transition-colors"
                  style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          className="inline-block h-2 w-2 rounded-full"
                          style={{ backgroundColor: palette.base }}
                          aria-hidden="true"
                        />
                        <span className="text-sm font-medium" style={{ color: "var(--ink-primary)" }}>
                          {item.name}
                        </span>
                        <span className="studio-cap" style={{ color: palette.base }}>
                          {item.category}
                        </span>
                        {isGoalAnchor && (
                          <span
                            className="rounded px-1.5 py-0.5 font-mono text-[10px]"
                            style={{ background: "var(--surface-active)", color: "var(--lime)" }}
                          >
                            Goal focus
                          </span>
                        )}
                      </div>
                      <div
                        className="mt-0.5 truncate font-mono text-[11px]"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        {item.path.join(" › ")}
                      </div>
                      <p className="mt-1.5 text-xs" style={{ color: "var(--ink-secondary)" }}>
                        {item.reason}
                      </p>
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <span
                        className="rounded px-1.5 py-0.5 font-mono text-[11px]"
                        style={{ background: "var(--bg-canvas)", color: "var(--ink-secondary)" }}
                      >
                        {item.score.toFixed(2)}
                      </span>
                      <button
                        type="button"
                        onClick={() => setFocusedNodeId(item.node_id)}
                        className="rounded border px-2 py-1 text-xs font-medium transition-colors"
                        style={{
                          borderColor: "var(--border-subtle)",
                          color: "var(--ink-primary)",
                          background: "var(--bg-canvas)",
                        }}
                      >
                        Explore
                      </button>
                      {canManage && (
                        <button
                          type="button"
                          onClick={() => pinItemToGoalDraft(item)}
                          title="Pin node to a goal"
                          className="rounded border px-2 py-1 text-xs font-medium transition-colors"
                          style={{
                            borderColor: "var(--border-subtle)",
                            color: "var(--lime)",
                            background: "var(--bg-canvas)",
                          }}
                        >
                          <Pin className="inline h-3 w-3" aria-hidden="true" /> Pin
                        </button>
                      )}
                      {onJumpToLeaf && (
                        <button
                          type="button"
                          onClick={() => onJumpToLeaf(item.node_id)}
                          className="rounded border px-2 py-1 text-xs transition-colors"
                          style={{
                            borderColor: "var(--border-subtle)",
                            color: "var(--ink-muted)",
                          }}
                        >
                          Tree
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    );
  };

  return (
    <div className="mx-auto w-full max-w-5xl space-y-6 px-5 py-6 pb-24 md:pb-10">
      {/* Header & Node Inspector */}
      <header
        className="rounded-lg border p-5"
        style={{ background: "var(--surface-1)", borderColor: "var(--border-subtle)" }}
      >
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="studio-cap">Atma Compass · Read-Only Orientation</div>
            <h1 className="font-display mt-1 text-2xl font-bold" style={{ color: "var(--ink-primary)" }}>
              Explore your Soul Tree
            </h1>
            <p className="mt-1 max-w-2xl text-sm" style={{ color: "var(--ink-secondary)" }}>
              See what unlocks next from what you already practice, round out adjacent skills, and spark
              curiosity across domains. Goals orient without hiding the rest of the tree.
            </p>
          </div>
          {focusedNodeId && (
            <button
              type="button"
              onClick={() => setFocusedNodeId(null)}
              className="rounded border px-3 py-1.5 text-xs font-medium"
              style={{
                borderColor: "var(--border-subtle)",
                background: "var(--surface-2)",
                color: "var(--ink-primary)",
              }}
            >
              Reset to my completed nodes
            </button>
          )}
        </div>

        {/* Local Node Search (Inspect any node, works with zero goals) */}
        <form
          className="mt-4 flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void runInspectSearch(inspectQuery);
          }}
        >
          <div className="relative min-w-[220px] flex-1">
            <Search
              className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2"
              style={{ color: "var(--ink-muted)" }}
              aria-hidden="true"
            />
            <input
              type="text"
              value={inspectQuery}
              onChange={(e) => setInspectQuery(e.target.value)}
              placeholder="Inspect any topic with local search (e.g. chain rule, logic, piano)..."
              aria-label="Inspect any node"
              className="w-full rounded-md border py-1.5 pr-3 pl-8 text-sm"
              style={{
                background: "var(--bg-canvas)",
                borderColor: "var(--border-subtle)",
                color: "var(--ink-primary)",
              }}
            />
          </div>
          <button
            type="submit"
            disabled={inspecting}
            className="rounded-md px-3 py-1.5 text-xs font-semibold"
            style={{ background: "var(--lime)", color: "#101110" }}
          >
            {inspecting ? "Searching..." : "Search tree"}
          </button>
        </form>
        <div className="mt-2 flex items-center gap-2 text-xs" style={{ color: "var(--ink-muted)" }}>
          <span className="studio-cap">Search backend:</span>
          <span className="font-mono text-[11px]" style={{ color: "var(--ink-secondary)" }}>
            {formatCompassBackend(inspectBackend ?? explore?.backend)}
          </span>
        </div>

        {inspectResults.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-1.5">
            {inspectResults.map((item) => {
              const otherTree = Boolean(inspectTreeId && activeTreeId && inspectTreeId !== activeTreeId);
              return (
                <div
                  key={`${inspectTreeId ?? ""}:${item.node_id}`}
                  className="inline-flex items-center gap-1"
                >
                  {otherTree ? (
                    <span
                      className="rounded-md border px-2.5 py-1 text-xs"
                      title={`Belongs to ${inspectTreeId}, not active tree ${activeTreeId}`}
                      style={{
                        borderColor: "var(--border-subtle)",
                        background: "var(--surface-2)",
                        color: "var(--ink-muted)",
                      }}
                    >
                      {item.name} ({inspectTreeId})
                    </span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => {
                        setFocusedNodeId(item.node_id);
                        setInspectResults([]);
                      }}
                      className="rounded-md border px-2.5 py-1 text-xs transition-colors"
                      style={{
                        borderColor: "var(--border-subtle)",
                        background: "var(--surface-2)",
                        color: "var(--ink-primary)",
                      }}
                    >
                      {item.name} <span style={{ color: "var(--ink-muted)" }}>({item.score.toFixed(2)})</span>
                    </button>
                  )}
                  {canManage && (
                    <button
                      type="button"
                      onClick={() => pinItemToGoalDraft(item, inspectTreeId ?? activeTreeId)}
                      title="Pin search result to a goal"
                      className="rounded-md border px-2 py-1 text-xs"
                      style={{
                        borderColor: "var(--border-subtle)",
                        background: "var(--bg-canvas)",
                        color: "var(--lime)",
                      }}
                    >
                      <Pin className="inline h-3 w-3" aria-hidden="true" />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {explore && (
          <div
            className="mt-3 flex flex-wrap items-center gap-2 text-xs"
            style={{ color: "var(--ink-muted)" }}
          >
            <span className="studio-cap">Exploring from:</span>
            {explore.source_nodes.length === 0 ? (
              <span>No completed nodes yet — search any topic above to start exploring.</span>
            ) : (
              explore.source_nodes.map((nid) => (
                <span
                  key={nid}
                  className="rounded border px-2 py-0.5 font-mono text-[11px]"
                  style={{
                    borderColor: "var(--border-subtle)",
                    background: "var(--bg-canvas)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  {nid}
                </span>
              ))
            )}
          </div>
        )}
      </header>

      {error && (
        <div
          role="alert"
          className="rounded-lg border p-4 text-sm"
          style={{
            background: "var(--surface-1)",
            borderColor: "var(--accent-amber)",
            color: "var(--ink-primary)",
          }}
        >
          {error}
        </div>
      )}

      {/* Goals Panel ("Compass, not a cage") */}
      <section
        className="rounded-lg border p-5"
        style={{ background: "var(--surface-1)", borderColor: "var(--border-subtle)" }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Target className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
            <h2 className="font-display text-base font-semibold" style={{ color: "var(--ink-primary)" }}>
              Goals
            </h2>
            <span className="studio-cap">Optional orientation</span>
          </div>
          {canManage && (
            <button
              type="button"
              onClick={() => setShowGoalForm((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-semibold"
              style={{ background: "var(--lime)", color: "#101110" }}
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              {showGoalForm ? "Close" : "New goal"}
            </button>
          )}
        </div>

        {showGoalForm && canManage && (
          <div
            className="mt-4 space-y-3 rounded-md border p-4"
            style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
          >
            <div className="grid gap-3 sm:grid-cols-3">
              <input
                type="text"
                value={goalTitle}
                onChange={(e) => setGoalTitle(e.target.value)}
                placeholder="Goal title (e.g. Build a GPT from scratch)"
                aria-label="Goal title"
                className="rounded-md border px-3 py-1.5 text-sm sm:col-span-2"
                style={{
                  background: "var(--bg-canvas)",
                  borderColor: "var(--border-subtle)",
                  color: "var(--ink-primary)",
                }}
              />
              <select
                value={goalPriority}
                onChange={(e) => setGoalPriority(e.target.value as "primary" | "exploring")}
                aria-label="Goal priority"
                className="rounded-md border px-3 py-1.5 text-sm"
                style={{
                  background: "var(--bg-canvas)",
                  borderColor: "var(--border-subtle)",
                  color: "var(--ink-primary)",
                }}
              >
                <option value="exploring">Exploring</option>
                <option value="primary">Primary focus</option>
              </select>
            </div>
            <input
              type="text"
              value={goalDescription}
              onChange={(e) => setGoalDescription(e.target.value)}
              placeholder="Optional notes (what matters to you about this goal)"
              aria-label="Goal description"
              className="w-full rounded-md border px-3 py-1.5 text-sm"
              style={{
                background: "var(--bg-canvas)",
                borderColor: "var(--border-subtle)",
                color: "var(--ink-primary)",
              }}
            />

            {/* Local Node Picker */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="studio-cap">Anchor nodes (local search or tree browse)</div>
                <span className="font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  {formatCompassBackend(pickerBackend ?? explore?.backend)}
                </span>
              </div>
              <div className="flex flex-wrap gap-2">
                <input
                  type="text"
                  value={pickerQuery}
                  onChange={(e) => setPickerQuery(e.target.value)}
                  placeholder="Find Soul Tree nodes..."
                  aria-label="Search nodes for goal"
                  className="min-w-[200px] flex-1 rounded-md border px-3 py-1.5 text-xs"
                  style={{
                    background: "var(--bg-canvas)",
                    borderColor: "var(--border-subtle)",
                    color: "var(--ink-primary)",
                  }}
                />
                <button
                  type="button"
                  disabled={pickerSearching}
                  onClick={() => void runPickerSearch(pickerQuery)}
                  className="rounded-md border px-3 py-1.5 text-xs font-medium"
                  style={{
                    borderColor: "var(--border-subtle)",
                    background: "var(--bg-canvas)",
                    color: "var(--ink-primary)",
                  }}
                >
                  {pickerSearching ? "Finding..." : "Find nodes"}
                </button>
                {treeOptions.length > 0 && (
                  <select
                    aria-label="Browse Soul Tree node"
                    defaultValue=""
                    onChange={(e) => {
                      const opt = treeOptions.find((o) => o.node_id === e.target.value);
                      if (opt) addDraftAnchor(opt.node_id, opt.name, "manual", activeTreeId);
                      e.target.value = "";
                    }}
                    className="max-w-xs rounded-md border px-2 py-1.5 text-xs"
                    style={{
                      background: "var(--bg-canvas)",
                      borderColor: "var(--border-subtle)",
                      color: "var(--ink-secondary)",
                    }}
                  >
                    <option value="">Browse tree node...</option>
                    {treeOptions.map((o) => (
                      <option key={o.node_id} value={o.node_id}>
                        {o.path}
                      </option>
                    ))}
                  </select>
                )}
              </div>

              {pickerResults.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {pickerResults.map((item) => (
                    <button
                      key={`${pickerTreeId ?? ""}:${item.node_id}`}
                      type="button"
                      onClick={() =>
                        addDraftAnchor(item.node_id, item.name, "search", pickerTreeId ?? activeTreeId)
                      }
                      className="rounded border px-2 py-1 text-xs"
                      style={{
                        borderColor: "var(--border-subtle)",
                        background: "var(--bg-canvas)",
                        color: "var(--ink-primary)",
                      }}
                    >
                      + {item.name}
                    </button>
                  ))}
                </div>
              )}

              {draftAnchors.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {draftAnchors.map((a) => (
                    <span
                      key={`${a.tree_id ?? ""}:${a.node_id}`}
                      className="inline-flex items-center gap-1 rounded px-2 py-0.5 font-mono text-[11px]"
                      style={{ background: "var(--surface-active)", color: "var(--lime)" }}
                    >
                      {a.name}
                      {a.tree_id && a.tree_id !== activeTreeId ? ` · ${a.tree_id}` : ""}
                      <button
                        type="button"
                        aria-label={`Remove anchor ${a.name}`}
                        onClick={() =>
                          setDraftAnchors((prev) =>
                            prev.filter(
                              (x) =>
                                !(x.node_id === a.node_id && (x.tree_id ?? null) === (a.tree_id ?? null)),
                            ),
                          )
                        }
                      >
                        <X className="h-3 w-3" aria-hidden="true" />
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>

            <div className="flex justify-end gap-2">
              <button
                type="button"
                disabled={savingGoal || !goalTitle.trim()}
                onClick={() => void handleCreateGoal()}
                className="rounded-md px-4 py-1.5 text-xs font-semibold"
                style={{ background: "var(--lime)", color: "#101110" }}
              >
                {savingGoal ? "Saving..." : "Save goal"}
              </button>
            </div>
          </div>
        )}

        {goals.length === 0 ? (
          <p className="mt-3 text-xs" style={{ color: "var(--ink-muted)" }}>
            No goals set yet — and that is completely fine. Browse the lanes below until something inspires
            you, or add a goal to orient your Compass and Guiding Agents.
          </p>
        ) : (
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            {goals.map((g) => (
              <div
                key={g.id}
                className="rounded-md border p-3"
                style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium" style={{ color: "var(--ink-primary)" }}>
                        {g.title}
                      </span>
                      <span
                        className="studio-cap"
                        style={{ color: g.priority === "primary" ? "var(--lime)" : "var(--ink-muted)" }}
                      >
                        {g.priority} · {g.status}
                      </span>
                    </div>
                    {g.description && (
                      <p className="mt-0.5 text-xs" style={{ color: "var(--ink-secondary)" }}>
                        {g.description}
                      </p>
                    )}
                  </div>
                  {canManage && (
                    <div className="flex items-center gap-1">
                      {g.status === "active" ? (
                        <button
                          type="button"
                          onClick={() => void handleGoalStatus(g.id, "paused")}
                          className="rounded border px-2 py-0.5 text-[11px]"
                          style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
                        >
                          Pause
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => void handleGoalStatus(g.id, "active")}
                          className="rounded border px-2 py-0.5 text-[11px]"
                          style={{ borderColor: "var(--border-subtle)", color: "var(--lime)" }}
                        >
                          Resume
                        </button>
                      )}
                      <button
                        type="button"
                        aria-label={`Delete goal ${g.title}`}
                        onClick={() => void handleDeleteGoal(g.id)}
                        className="rounded border p-1"
                        style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
                      >
                        <Trash2 className="h-3 w-3" aria-hidden="true" />
                      </button>
                    </div>
                  )}
                </div>
                {(g.anchors ?? []).length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {(g.anchors ?? []).map((a: GoalAnchor) => {
                      const onActiveTree = activeTreeId !== null && a.tree_id === activeTreeId;
                      if (!onActiveTree) {
                        return (
                          <span
                            key={`${a.tree_id}:${a.node_id}`}
                            title={`Anchored on ${a.tree_id} (not the active tree)`}
                            className="rounded border px-2 py-0.5 font-mono text-[11px]"
                            style={{
                              borderColor: "var(--border-subtle)",
                              background: "var(--bg-canvas)",
                              color: "var(--ink-muted)",
                            }}
                          >
                            {a.node_id} · {a.tree_id} (other tree)
                          </span>
                        );
                      }
                      return (
                        <button
                          key={`${a.tree_id}:${a.node_id}`}
                          type="button"
                          onClick={() => setFocusedNodeId(a.node_id)}
                          className="rounded px-2 py-0.5 font-mono text-[11px]"
                          style={{ background: "var(--bg-canvas)", color: "var(--ink-secondary)" }}
                        >
                          {a.node_id}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Discovery Lanes */}
      {loading ? (
        <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
          Loading Compass...
        </p>
      ) : (
        explore && (
          <div className="space-y-4">
            {explore.goal_bridges.length > 0 &&
              renderLane(
                "Toward Your Goals",
                "Additive bridges · never hides other lanes",
                Target,
                explore.goal_bridges,
                "No bridges computed yet.",
              )}

            <div className="grid gap-4 lg:grid-cols-2">
              {renderLane(
                "Progression",
                "What unlocks next",
                GitBranch,
                explore.progression,
                "Complete or focus a node with prerequisites or sub-skills to see next steps.",
              )}
              {renderLane(
                "Subspace & Siblings",
                "Round out the topic",
                Layers,
                explore.subspace_siblings,
                "Pick or complete a node to see adjacent craft and sibling skills.",
              )}
            </div>

            {renderLane(
              "Cross-Domain Sparks",
              "Thirst for knowledge across branches",
              Sparkles,
              explore.cross_domain_sparks,
              "Pick or complete a node to surface unexpected cross-domain connections.",
            )}
          </div>
        )
      )}
    </div>
  );
}

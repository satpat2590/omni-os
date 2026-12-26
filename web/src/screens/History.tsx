import { Bot, Check, Clock, GitBranch, Search, ShieldAlert, Sparkles, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type Completion,
  type Connection,
  newRequestId,
  Offline,
  type Reclassify,
  type SkillTree,
  type Task,
} from "../api/client";
import type { QueuedCheckIn } from "../store/queue";
import { CREDIT_LABELS, CREDIT_OPTIONS, type Credit, creditOf } from "../tasks";
import { computeAtmaAura, domainPalette } from "../theme/domains";
import { type Picked, SoulTreePicker, tagLabel } from "./TaskForm";

interface Props {
  conn: Connection;
  completions: Completion[] | null;
  skillTree?: SkillTree | null;
  queued: QueuedCheckIn[];
  canConfirm: boolean;
  onConfirmed: (completion: Completion) => void;
  /** Whether this connection may change a task's Soul Tree node (the manage permission). */
  canManage?: boolean;
  onReclassified?: (task: Task) => void;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
}

const DOMAIN_ORDER = ["physical", "mental", "social", "financial"];

function when(iso: string) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function failureText(failure: unknown, offline: string) {
  return failure instanceof Offline ? offline : (failure as Error).message;
}

function guideAttribution(completion: Completion): string | null {
  const name = completion.connection_name?.trim();
  if (name && !name.toLowerCase().startsWith("web:")) {
    return `via ${name}`;
  }
  if (completion.source === "mcp") {
    return `via ${completion.source}`;
  }
  return null;
}

function creditBadgeStyle(credit: Credit): React.CSSProperties {
  if (credit === "verified") {
    return {
      background: "var(--accent-emerald-soft)",
      borderColor: "color-mix(in srgb, var(--accent-emerald) 45%, transparent)",
      color: "var(--accent-emerald)",
    };
  }
  if (credit === "self_verified") {
    return {
      background: "var(--accent-sapphire-soft)",
      borderColor: "color-mix(in srgb, var(--accent-sapphire) 40%, transparent)",
      color: "var(--accent-sapphire)",
    };
  }
  if (credit === "needs_owner") {
    return {
      background: "var(--accent-amber-soft)",
      borderColor: "color-mix(in srgb, var(--accent-amber) 45%, transparent)",
      color: "var(--accent-amber)",
    };
  }
  return {
    background: "var(--surface-2)",
    borderColor: "var(--border-subtle)",
    color: "var(--ink-secondary)",
  };
}

/**
 * Move a task to another Soul Tree node, clear it, or ask Atma to suggest again. Works on a
 * completed task too: completing a one-off archives it, and its points follow the node it is on.
 */
export function ReclassifyPanel({
  conn,
  taskId,
  title,
  onDone,
  onClose,
}: {
  conn: Connection;
  taskId: number;
  title: string;
  onDone: (task: Task) => void;
  onClose: () => void;
}) {
  const [task, setTask] = useState<Task | null>(null);
  const [picked, setPicked] = useState<Picked | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmResuggest, setConfirmResuggest] = useState(false);
  // One request id per distinct change: a retry of the same change reuses it.
  const attempt = useRef<{ key: string; body: string } | null>(null);

  useEffect(() => {
    let live = true;
    api.getTask(conn, taskId).then(
      (found) => live && setTask(found),
      (failure) => live && setError(failureText(failure, "Reading the task needs the bridge.")),
    );
    return () => {
      live = false;
    };
  }, [conn, taskId]);

  async function run(change: Reclassify) {
    const body = JSON.stringify(change);
    if (!attempt.current || attempt.current.body !== body) attempt.current = { key: newRequestId(), body };
    setBusy(true);
    setError(null);
    try {
      onDone(await api.reclassifyTask(conn, taskId, change, attempt.current.key));
    } catch (failure) {
      setError(failureText(failure, "Changing the Soul Tree node needs the bridge."));
    } finally {
      setBusy(false);
    }
  }

  const errand = task?.kind === "errand";
  const paths = task?.soul_tree_paths ?? [];
  const now = paths.length
    ? paths.map((p) => tagLabel({ category: p.category ?? "", path: p.path })).join(", ")
    : errand
      ? "An errand: no Soul Tree node"
      : "Not on the Soul Tree";

  return (
    <section
      className="mt-3 space-y-3 rounded-xl p-4"
      style={{
        background: "var(--surface-2)",
        border: "1px solid var(--border-hover)",
      }}
      aria-label={`Soul Tree node for ${title}`}
    >
      <p className="text-xs">
        <span style={{ color: "var(--ink-muted)" }}>Now: </span>
        <span className="font-medium" style={{ color: "var(--ink-primary)" }}>
          {task ? now : "Loading…"}
        </span>
      </p>
      <SoulTreePicker
        conn={conn}
        title={title}
        value={picked}
        onChange={setPicked}
        legend="Move to"
        emptyHint="Pick a path, or ask Atma to suggest one again."
      />
      {error && (
        <p role="alert" className="text-xs" style={{ color: "var(--accent-rose)" }}>
          {error}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="sanctuary-btn-primary px-3 py-1.5 text-xs"
          disabled={!picked || busy}
          onClick={() => picked && run({ action: "set", tag_id: picked.tagId })}
        >
          Move here
        </button>
        {!errand && (
          <button
            type="button"
            className="sanctuary-btn-ghost px-3 py-1.5 text-xs"
            disabled={busy || !task}
            onClick={() => {
              if (task && task.is_active === false && !confirmResuggest) {
                setConfirmResuggest(true);
                return;
              }
              setConfirmResuggest(false);
              void run({ action: "resuggest" });
            }}
          >
            {task?.is_active === false && confirmResuggest ? "Confirm suggest again" : "Suggest again"}
          </button>
        )}
        {task?.is_active === false && confirmResuggest && (
          <p className="basis-full text-xs" style={{ color: "var(--ink-muted)" }}>
            This replaces the current classification. If the suggestion needs confirmation, the task
            contributes no Soul Tree points until you choose a tag.
          </p>
        )}
        {!errand && paths.length > 0 && (
          <button
            type="button"
            className="sanctuary-btn-ghost px-3 py-1.5 text-xs"
            disabled={busy}
            onClick={() => run({ action: "clear" })}
          >
            Clear node
          </button>
        )}
        <button type="button" className="sanctuary-btn-ghost px-3 py-1.5 text-xs" onClick={onClose}>
          Close
        </button>
      </div>
    </section>
  );
}

function Row({
  conn,
  completion,
  canConfirm,
  onConfirmed,
  canManage,
  onReclassified,
}: {
  conn: Connection;
  completion: Completion;
  canConfirm: boolean;
  onConfirmed: Props["onConfirmed"];
  canManage: boolean;
  onReclassified?: Props["onReclassified"];
}) {
  const credit = creditOf(completion);
  const attribution = guideAttribution(completion);
  const domain = completion.task_category ? domainPalette(completion.task_category) : null;
  const [moving, setMoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const key = useRef(newRequestId()); // the same id for every retry of this confirmation

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const done = await api.confirm(conn, completion.id, key.current);
      onConfirmed({ ...completion, credit_state: done.credit_state, verdict: done.verdict });
    } catch (failure) {
      setError(failure instanceof Offline ? "Confirming needs the bridge." : (failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <li
      className="sanctuary-card sanctuary-card-interactive p-4 sm:px-5"
      data-testid={`completion-${completion.id}`}
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className="break-words text-[0.95rem] font-semibold"
              style={{ color: "var(--ink-primary)" }}
            >
              {completion.task_title}
            </span>
            {domain && (
              <span
                className="sanctuary-pill"
                style={{
                  background: `rgba(${domain.rgb[0]}, ${domain.rgb[1]}, ${domain.rgb[2]}, 0.12)`,
                  borderColor: `rgba(${domain.rgb[0]}, ${domain.rgb[1]}, ${domain.rgb[2]}, 0.28)`,
                  color: "var(--ink-primary)",
                }}
              >
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ backgroundColor: domain.base }}
                  aria-hidden="true"
                />
                {domain.label}
              </span>
            )}
          </div>

          <div
            className="flex flex-wrap items-center gap-2 text-xs"
            style={{ color: "var(--ink-secondary)" }}
          >
            <span className={`sanctuary-pill credit ${credit}`} style={creditBadgeStyle(credit)}>
              {CREDIT_LABELS[credit]}
            </span>
            <span
              className="inline-flex items-center gap-1 font-mono-num"
              style={{ color: "var(--ink-muted)" }}
            >
              <Clock className="h-3 w-3" aria-hidden="true" />
              {when(completion.completed_at)}
            </span>
            {completion.points !== 0 && (
              <span className="font-mono-num font-semibold" style={{ color: "var(--ink-primary)" }}>
                +{completion.points} pts
              </span>
            )}
            {attribution && (
              <span
                className="sanctuary-pill"
                style={{
                  background: "var(--surface-2)",
                  borderColor: "var(--border-hover)",
                  color: "var(--ink-secondary)",
                }}
              >
                <Bot className="h-3 w-3" style={{ color: "var(--accent-sapphire)" }} aria-hidden="true" />
                {attribution}
              </span>
            )}
          </div>

          {completion.notes && (
            <p
              className="whitespace-pre-wrap text-sm leading-relaxed"
              style={{ color: "var(--ink-secondary)" }}
            >
              {completion.notes}
            </p>
          )}

          {credit === "needs_owner" && completion.rationale && (
            <p
              className="rounded-lg px-3 py-2 text-xs"
              style={{
                background: "var(--accent-amber-soft)",
                color: "var(--ink-primary)",
              }}
            >
              <span style={{ color: "var(--accent-amber)" }} className="font-semibold">
                Waiting for you:{" "}
              </span>
              {completion.rationale}
            </p>
          )}

          {error && (
            <p role="alert" className="text-xs" style={{ color: "var(--accent-rose)" }}>
              {error}
            </p>
          )}

          {moving && (
            <ReclassifyPanel
              conn={conn}
              taskId={completion.task_id}
              title={completion.task_title}
              onDone={(task) => {
                setMoving(false);
                onReclassified?.(task);
              }}
              onClose={() => setMoving(false)}
            />
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          {canManage && !moving && (
            <button
              type="button"
              className="sanctuary-btn-ghost px-2.5 py-1.5 text-xs"
              onClick={() => setMoving(true)}
              aria-label={`Change the Soul Tree node of ${completion.task_title}`}
            >
              <GitBranch className="h-3.5 w-3.5" />
              Soul Tree…
            </button>
          )}
          {credit === "needs_owner" && canConfirm && (
            <button
              type="button"
              className="sanctuary-btn-primary px-3 py-1.5 text-xs"
              onClick={confirm}
              disabled={busy}
              aria-label={`Confirm ${completion.task_title}`}
            >
              <Check className="h-3.5 w-3.5" />
              {busy ? "Confirming…" : "Confirm"}
            </button>
          )}
        </div>
      </div>
    </li>
  );
}

export function History({
  conn,
  completions,
  skillTree,
  queued,
  canConfirm,
  onConfirmed,
  canManage = false,
  onReclassified,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
}: Props) {
  const [search, setSearch] = useState("");
  const [domainFilter, setDomainFilter] = useState<string>("all");
  const [creditFilter, setCreditFilter] = useState<"all" | Credit>("all");

  const aura = useMemo(() => computeAtmaAura(skillTree), [skillTree]);

  const activeDomains = useMemo(
    () =>
      (skillTree?.children ?? []).filter(
        (d) =>
          d.points !== 0 ||
          d.verified_points !== 0 ||
          d.self_verified_points !== 0 ||
          d.unverified_points !== 0,
      ),
    [skillTree],
  );

  const filterDomains = useMemo(() => {
    const keys = new Set<string>();
    for (const c of completions ?? []) {
      if (c.task_category) keys.add(c.task_category.trim().toLowerCase());
    }
    for (const d of activeDomains) {
      const k = (d.category ?? d.name).trim().toLowerCase();
      if (k) keys.add(k);
    }
    return Array.from(keys).sort((a, b) => {
      const ia = DOMAIN_ORDER.indexOf(a);
      const ib = DOMAIN_ORDER.indexOf(b);
      if (ia !== -1 && ib !== -1) return ia - ib;
      if (ia !== -1) return -1;
      if (ib !== -1) return 1;
      return a.localeCompare(b);
    });
  }, [completions, activeDomains]);

  const creditCounts = useMemo(() => {
    const counts: Record<"all" | Credit, number> = {
      all: 0,
      needs_owner: 0,
      verified: 0,
      self_verified: 0,
      unverified: 0,
    };
    for (const c of completions ?? []) {
      counts.all += 1;
      counts[creditOf(c)] += 1;
    }
    return counts;
  }, [completions]);

  const filteredCompletions = useMemo(() => {
    if (!Array.isArray(completions)) return null;
    const needle = search.trim().toLowerCase();
    return completions.filter((c) => {
      if (creditFilter !== "all" && creditOf(c) !== creditFilter) return false;
      if (domainFilter !== "all" && (c.task_category ?? "").trim().toLowerCase() !== domainFilter) {
        return false;
      }
      if (needle) {
        const inTitle = c.task_title.toLowerCase().includes(needle);
        const inNotes = (c.notes ?? "").toLowerCase().includes(needle);
        const inConn = (c.connection_name ?? "").toLowerCase().includes(needle);
        if (!inTitle && !inNotes && !inConn) return false;
      }
      return true;
    });
  }, [completions, creditFilter, domainFilter, search]);

  const hasActiveFilters = search.trim() !== "" || domainFilter !== "all" || creditFilter !== "all";

  return (
    <section
      aria-labelledby="history-title"
      className="mx-auto max-w-4xl space-y-6 px-4 py-6 pb-24 sm:px-6 md:pb-12"
    >
      <div>
        <p className="sanctuary-section-label mb-1 inline-flex items-center gap-1.5">
          <Clock className="h-3 w-3" style={{ color: "var(--accent-sapphire)" }} />
          Chronicle
        </p>
        <h1 id="history-title" className="font-display text-3xl font-semibold tracking-tight">
          History
        </h1>
      </div>

      {/* Subtle, non-blocking Dokim attention banner ONLY when needs_owner check-ins exist */}
      {creditCounts.needs_owner > 0 && (
        <section
          aria-label="Pending Dokim confirmations"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl px-4 py-3"
          style={{
            background: "var(--accent-amber-soft)",
            border: "1px solid color-mix(in srgb, var(--accent-amber) 35%, transparent)",
          }}
        >
          <div className="flex items-center gap-2.5 text-sm">
            <ShieldAlert className="h-4 w-4 shrink-0" style={{ color: "var(--accent-amber)" }} />
            <span className="font-medium">
              {`${creditCounts.needs_owner} check-in${creditCounts.needs_owner === 1 ? "" : "s"} awaiting your confirmation`}
            </span>
          </div>
          <button
            type="button"
            className="sanctuary-btn-ghost px-3 py-1 text-xs"
            onClick={() => setCreditFilter((cur) => (cur === "needs_owner" ? "all" : "needs_owner"))}
          >
            {creditFilter === "needs_owner" ? "Show all" : "Review pending"}
          </button>
        </section>
      )}

      {/* Compact Soul Tree Credit Summary card with live Atma Aura bar */}
      {skillTree && skillTree.completed_tasks > 0 && (
        <section
          aria-label="Soul Tree credit summary"
          className="sanctuary-glass space-y-3.5 rounded-2xl p-4 sm:p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <span
                className="h-7 w-7 shrink-0 rounded-full"
                style={{
                  background: aura.orbCss,
                  boxShadow: aura.dormant ? undefined : `0 0 18px -2px ${aura.primaryColor}`,
                }}
                aria-hidden="true"
              />
              <div>
                <div className="flex items-center gap-2">
                  <strong className="font-display text-base font-semibold">
                    Soul Tree Points ·{" "}
                    {CREDIT_OPTIONS.find((option) => option.value === skillTree.credit)?.label ?? "All"}
                  </strong>
                  {!aura.dormant && (
                    <span className="text-xs" style={{ color: "var(--ink-secondary)" }}>
                      · {aura.label}
                    </span>
                  )}
                </div>
              </div>
            </div>
            <span className="font-mono-num text-lg font-semibold" style={{ color: "var(--ink-primary)" }}>
              {skillTree.points} pts
            </span>
          </div>

          {/* Live proportional Atma Aura color bar */}
          {aura.shares.length > 0 && (
            <div
              className="flex h-2 w-full overflow-hidden rounded-full"
              style={{ background: "var(--surface-2)" }}
              aria-hidden="true"
            >
              {aura.shares.map((s) => (
                <div
                  key={s.palette.key}
                  style={{
                    width: `${Math.max(4, s.share * 100)}%`,
                    backgroundColor: s.palette.base,
                  }}
                />
              ))}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span style={{ color: "var(--ink-secondary)" }}>Recorded awards across all filters</span>
            <span className="sanctuary-pill font-mono-num" style={creditBadgeStyle("verified")}>
              Verified: {skillTree.verified_points} pts
            </span>
            <span className="sanctuary-pill font-mono-num" style={creditBadgeStyle("self_verified")}>
              Self-verified: {skillTree.self_verified_points} pts
            </span>
            <span className="sanctuary-pill font-mono-num" style={creditBadgeStyle("unverified")}>
              Unverified: {skillTree.unverified_points} pts
            </span>
          </div>

          {activeDomains.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-0.5">
              {activeDomains.map((d) => {
                const palette = domainPalette(d.category ?? d.name);
                return (
                  <span key={d.category ?? d.name} className="sanctuary-pill font-mono-num">
                    <span
                      className="h-1.5 w-1.5 rounded-full"
                      style={{ backgroundColor: palette.base }}
                      aria-hidden="true"
                    />
                    {d.name}: {d.points} counted · {d.verified_points} verified
                  </span>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* Queued offline check-ins */}
      {queued.length > 0 && (
        <section aria-label="Waiting to send" className="space-y-2.5">
          <h2 className="sanctuary-section-label">Waiting to send</h2>
          <ul className="space-y-2">
            {queued.map((q) => (
              <li key={q.requestId} className="sanctuary-card flex items-center justify-between gap-3 p-4">
                <div className="min-w-0">
                  <div className="font-semibold">{q.taskTitle}</div>
                  <div className="mt-1">
                    <span
                      className="sanctuary-pill font-mono-num"
                      style={{
                        background: "var(--accent-sapphire-soft)",
                        borderColor: "color-mix(in srgb, var(--accent-sapphire) 40%, transparent)",
                        color: "var(--accent-sapphire)",
                      }}
                    >
                      Queued {when(q.queuedAt)}
                    </span>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Sleek Filter Bar */}
      {Array.isArray(completions) && completions.length > 0 && (
        <section className="sanctuary-card space-y-3 p-3.5 sm:p-4" aria-label="Filter history">
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2"
              style={{ color: "var(--ink-muted)" }}
            />
            <input
              type="search"
              className="sanctuary-input pl-9 text-sm"
              aria-label="Search history"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search check-ins, notes, or guides…"
            />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ["all", `All (${creditCounts.all})`],
                ["needs_owner", `Needs you (${creditCounts.needs_owner})`],
                ["verified", `Verified (${creditCounts.verified})`],
                ["self_verified", `Self-verified (${creditCounts.self_verified})`],
                ["unverified", `Unverified (${creditCounts.unverified})`],
              ] as const
            ).map(([key, label]) => {
              const active = creditFilter === key;
              return (
                <button
                  key={key}
                  type="button"
                  aria-pressed={active}
                  className="rounded-full px-3 py-1 text-xs font-medium transition-colors"
                  style={{
                    background: active ? "var(--accent-emerald-soft)" : "var(--surface-2)",
                    border: `1px solid ${active ? "var(--accent-emerald)" : "var(--border-subtle)"}`,
                    color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                  }}
                  onClick={() => setCreditFilter(key)}
                >
                  {label}
                </button>
              );
            })}
          </div>

          {filterDomains.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                aria-pressed={domainFilter === "all"}
                className="rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
                style={{
                  background: domainFilter === "all" ? "var(--surface-hover)" : "transparent",
                  border: `1px solid ${domainFilter === "all" ? "var(--border-hover)" : "var(--border-subtle)"}`,
                  color: domainFilter === "all" ? "var(--ink-primary)" : "var(--ink-muted)",
                }}
                onClick={() => setDomainFilter("all")}
              >
                All domains
              </button>
              {filterDomains.map((domainKey) => {
                const palette = domainPalette(domainKey);
                const active = domainFilter === domainKey;
                const [r, g, b] = palette.rgb;
                return (
                  <button
                    key={domainKey}
                    type="button"
                    aria-pressed={active}
                    className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
                    style={{
                      background: active ? `rgba(${r}, ${g}, ${b}, 0.16)` : "transparent",
                      border: `1px solid ${active ? `rgba(${r}, ${g}, ${b}, 0.45)` : "var(--border-subtle)"}`,
                      color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                    }}
                    onClick={() => setDomainFilter(active ? "all" : domainKey)}
                  >
                    <span
                      className="h-1.5 w-1.5 rounded-full"
                      style={{ backgroundColor: palette.base }}
                      aria-hidden="true"
                    />
                    {palette.label}
                  </button>
                );
              })}

              {hasActiveFilters && (
                <button
                  type="button"
                  className="ml-auto inline-flex items-center gap-1 text-xs hover:underline"
                  style={{ color: "var(--ink-muted)" }}
                  onClick={() => {
                    setSearch("");
                    setDomainFilter("all");
                    setCreditFilter("all");
                  }}
                >
                  <X className="h-3 w-3" />
                  Clear filters
                </button>
              )}
            </div>
          )}
        </section>
      )}

      {/* Completion list */}
      {completions === null && (
        <div className="space-y-2.5">
          <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
            Loading…
          </p>
          <div className="h-20 animate-pulse rounded-2xl" style={{ background: "var(--surface-1)" }} />
          <div className="h-20 animate-pulse rounded-2xl" style={{ background: "var(--surface-1)" }} />
        </div>
      )}

      {Array.isArray(filteredCompletions) &&
        (completions?.length === 0 ? (
          <div className="sanctuary-card p-8 text-center">
            <Sparkles className="mx-auto mb-2 h-6 w-6" style={{ color: "var(--ink-muted)" }} />
            <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
              No check-ins yet.
            </p>
          </div>
        ) : filteredCompletions.length === 0 ? (
          <div className="sanctuary-card p-6 text-center">
            <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
              No check-ins match these filters.
            </p>
          </div>
        ) : (
          <ul className="space-y-2.5">
            {filteredCompletions.map((c) => (
              <Row
                key={c.id}
                conn={conn}
                completion={c}
                canConfirm={canConfirm}
                onConfirmed={onConfirmed}
                canManage={canManage}
                onReclassified={onReclassified}
              />
            ))}
          </ul>
        ))}

      {hasMore && onLoadMore && (
        <div className="flex justify-center pt-2">
          <button
            type="button"
            className="sanctuary-btn-ghost px-5"
            disabled={loadingMore}
            onClick={onLoadMore}
          >
            {loadingMore ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
    </section>
  );
}

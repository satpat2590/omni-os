import {
  Activity,
  CheckCircle2,
  Clock,
  Cpu,
  ExternalLink,
  GraduationCap,
  Moon,
  Music2,
  Plug,
  Plus,
  Search,
  Server,
  SlidersHorizontal,
  Sun,
  Trees,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { SkillTree, SkillTreeNode } from "../api/client";
import type { HostInstalledDomain } from "../api/host";
import { domainPalette } from "../theme/domains";

export type StudioRoute =
  | "tree"
  | "today"
  | "history"
  | "exams"
  | "raga"
  | "host-overview"
  | "host-jobs"
  | "plugins"
  | "host-classifier"
  | "settings";

export interface CommandItem {
  id: string;
  group: "Workspaces" | "Actions" | "Soul Tree";
  label: string;
  subtitle?: string;
  shortcut?: string;
  accent?: string;
  icon: typeof Trees;
  onSelect: () => void;
}

interface Props {
  open: boolean;
  onClose: () => void;
  onNavigate: (route: StudioRoute) => void;
  onAddTask?: () => void;
  onToggleTheme: () => void;
  theme: "dark" | "light";
  canManage: boolean;
  skillTree: SkillTree | null;
  onJumpToLeaf: (nodeId: string) => void;
  domains: HostInstalledDomain[];
  onLaunchRaga?: () => void;
  ragaInstalled?: boolean;
}

function collectSkillNodes(
  tree: SkillTree | null,
): Array<{ id: string; name: string; path: string; category: string; points: number }> {
  if (!tree) return [];
  const results: Array<{ id: string; name: string; path: string; category: string; points: number }> = [];

  const visit = (node: SkillTreeNode, parentPath: string[], categoryFallback: string) => {
    const cat = (node.category ?? categoryFallback).toLowerCase();
    if (cat === "errand") return;
    const id = node.tag_id !== null && node.tag_id !== undefined ? `tag:${node.tag_id}` : `cat:${cat}`;
    const nextPath = [...parentPath, node.name];
    results.push({
      id,
      name: node.name,
      path: nextPath.join(" / "),
      category: cat,
      points: Number(node.points) || 0,
    });
    for (const child of node.children ?? []) {
      visit(child, nextPath, cat);
    }
  };

  for (const child of tree.children ?? []) {
    visit(child, [], child.category ?? child.name);
  }
  return results.sort((a, b) => b.points - a.points);
}

export function CommandPalette({
  open,
  onClose,
  onNavigate,
  onAddTask,
  onToggleTheme,
  theme,
  canManage,
  skillTree,
  onJumpToLeaf,
  domains,
  onLaunchRaga,
  ragaInstalled = false,
}: Props) {
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) {
      setQuery("");
      setCursor(0);
      window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  }, [open]);

  const leafNodes = useMemo(() => collectSkillNodes(skillTree), [skillTree]);

  const allItems = useMemo<CommandItem[]>(() => {
    const hasRaga = domains.some((d) => d.slug === "raga");
    const workspaces: CommandItem[] = [
      {
        id: "ws-tree",
        group: "Workspaces",
        label: "Soul Tree",
        subtitle: "Atma living skill canopy",
        shortcut: "G T",
        icon: Trees,
        onSelect: () => onNavigate("tree"),
      },
      {
        id: "ws-today",
        group: "Workspaces",
        label: "Dharma",
        subtitle: "Daily routines, tasks, and errands",
        shortcut: "G D",
        icon: CheckCircle2,
        onSelect: () => onNavigate("today"),
      },
      {
        id: "ws-history",
        group: "Workspaces",
        label: "History",
        subtitle: "Check-in stream and Dokim confirmations",
        shortcut: "G H",
        icon: Clock,
        onSelect: () => onNavigate("history"),
      },
      {
        id: "ws-exams",
        group: "Workspaces",
        label: "Exams",
        subtitle: "Test your level in a language, or check one skill",
        icon: GraduationCap,
        onSelect: () => onNavigate("exams"),
      },
      ...(hasRaga
        ? [
            {
              id: "ws-raga",
              group: "Workspaces" as const,
              label: "Raga",
              subtitle: "Music listening telemetry & Raga Studio launcher",
              icon: Music2,
              onSelect: () => onNavigate("raga"),
            },
          ]
        : []),
      {
        id: "ws-host-overview",
        group: "Workspaces",
        label: "Host Overview",
        subtitle: "System health, release sync, and registered domains",
        icon: Server,
        onSelect: () => onNavigate("host-overview"),
      },
      {
        id: "ws-host-jobs",
        group: "Workspaces",
        label: "Jobs & Ledger",
        subtitle: "Scheduled agents, manual runs, and cost ledger",
        icon: Activity,
        onSelect: () => onNavigate("host-jobs"),
      },
      {
        id: "ws-plugins",
        group: "Workspaces",
        label: "Plugins",
        subtitle: "External data streams and health checks",
        icon: Plug,
        onSelect: () => onNavigate("plugins"),
      },
      {
        id: "ws-classifier",
        group: "Workspaces",
        label: "Classifier",
        subtitle: "Task routing model, endpoint, and budget",
        icon: Cpu,
        onSelect: () => onNavigate("host-classifier"),
      },
      {
        id: "ws-settings",
        group: "Workspaces",
        label: "Settings & Access",
        subtitle: "Account, theme, profiles, guides, and viewer access",
        icon: SlidersHorizontal,
        onSelect: () => onNavigate("settings"),
      },
    ];

    const actions: CommandItem[] = [
      ...(canManage && onAddTask
        ? [
            {
              id: "act-add-task",
              group: "Actions" as const,
              label: "Add task",
              subtitle: "Create a new Atma routine, task, or errand",
              shortcut: "N",
              icon: Plus,
              onSelect: onAddTask,
            },
          ]
        : []),
      {
        id: "act-theme",
        group: "Actions",
        label: theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
        subtitle: theme === "dark" ? "Omni Daylight Paper" : "Omni Obsidian Studio",
        icon: theme === "dark" ? Sun : Moon,
        onSelect: onToggleTheme,
      },
      ...(ragaInstalled && onLaunchRaga
        ? [
            {
              id: "act-open-raga",
              group: "Actions" as const,
              label: "Open Raga Studio",
              subtitle: "Launch native Raga desktop application",
              icon: ExternalLink,
              onSelect: onLaunchRaga,
            },
          ]
        : []),
    ];

    const leaves: CommandItem[] = leafNodes.map((n) => ({
      id: `leaf-${n.id}`,
      group: "Soul Tree",
      label: n.name,
      subtitle: `${n.path}${n.points > 0 ? ` · ${Math.round(n.points)} pts` : ""}`,
      accent: domainPalette(n.category).base,
      icon: Trees,
      onSelect: () => onJumpToLeaf(n.id),
    }));

    return [...workspaces, ...actions, ...leaves];
  }, [
    canManage,
    domains,
    leafNodes,
    onAddTask,
    onJumpToLeaf,
    onLaunchRaga,
    onNavigate,
    onToggleTheme,
    ragaInstalled,
    theme,
  ]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) {
      return allItems
        .filter((item) => item.group !== "Soul Tree")
        .concat(allItems.filter((item) => item.group === "Soul Tree").slice(0, 6));
    }
    return allItems
      .filter(
        (item) =>
          item.label.toLowerCase().includes(q) ||
          (item.subtitle?.toLowerCase().includes(q) ?? false) ||
          item.group.toLowerCase().includes(q),
      )
      .slice(0, 14);
  }, [allItems, query]);

  useEffect(() => {
    setCursor((c) => (filtered.length === 0 ? 0 : Math.min(c, filtered.length - 1)));
  }, [filtered.length]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setCursor((c) => (filtered.length ? (c + 1) % filtered.length : 0));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setCursor((c) => (filtered.length ? (c - 1 + filtered.length) % filtered.length : 0));
      } else if (e.key === "Enter" && filtered[cursor]) {
        e.preventDefault();
        filtered[cursor].onSelect();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cursor, filtered, onClose, open]);

  if (!open) return null;

  const groups: Array<CommandItem["group"]> = ["Workspaces", "Actions", "Soul Tree"];

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[12vh]">
      <button
        type="button"
        aria-label="Close command palette backdrop"
        className="fixed inset-0 border-0 p-0"
        style={{ background: "rgba(8, 9, 10, 0.72)", backdropFilter: "blur(8px)" }}
        onClick={onClose}
      />
      <section
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        className="studio-dialog relative z-10 w-full max-w-xl overflow-hidden"
      >
        <div
          className="flex items-center gap-2.5 border-b px-4 py-3"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <Search className="h-4 w-4 shrink-0" style={{ color: "var(--lime)" }} aria-hidden="true" />
          <input
            ref={inputRef}
            type="search"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setCursor(0);
            }}
            placeholder="Jump to workspace, Soul Tree leaf, or action…"
            aria-label="Search commands"
            className="w-full border-0 bg-transparent text-sm outline-none"
            style={{ color: "var(--ink-primary)" }}
          />
          <kbd className="studio-kbd">ESC</kbd>
          <button
            type="button"
            aria-label="Close command palette"
            onClick={onClose}
            className="rounded p-1 transition-colors hover:opacity-80"
            style={{ color: "var(--ink-muted)" }}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="max-h-[56vh] overflow-y-auto p-2">
          {filtered.length === 0 ? (
            <p className="px-3 py-6 text-center text-sm" style={{ color: "var(--ink-muted)" }}>
              No matching workspaces, leaves, or actions.
            </p>
          ) : (
            groups.map((groupName) => {
              const items = filtered.filter((i) => i.group === groupName);
              if (items.length === 0) return null;
              return (
                <div key={groupName} className="mb-2 last:mb-0">
                  <div className="studio-cap px-2.5 py-1.5">{groupName}</div>
                  <div role="listbox" aria-label={groupName}>
                    {items.map((item) => {
                      const flatIndex = filtered.indexOf(item);
                      const active = flatIndex === cursor;
                      const Icon = item.icon;
                      return (
                        <button
                          key={item.id}
                          type="button"
                          role="option"
                          aria-selected={active}
                          onMouseEnter={() => setCursor(flatIndex)}
                          onClick={() => {
                            item.onSelect();
                            onClose();
                          }}
                          className="flex w-full items-center justify-between gap-3 rounded-md px-2.5 py-2 text-left transition-colors"
                          style={{
                            background: active ? "var(--surface-active)" : "transparent",
                            color: active ? "var(--lime)" : "var(--ink-primary)",
                          }}
                        >
                          <span className="flex min-w-0 items-center gap-2.5">
                            {item.accent ? (
                              <span
                                className="h-2.5 w-2.5 shrink-0 rounded-full"
                                style={{ backgroundColor: item.accent }}
                                aria-hidden="true"
                              />
                            ) : (
                              <Icon
                                className="h-4 w-4 shrink-0"
                                style={{ color: active ? "var(--lime)" : "var(--ink-muted)" }}
                                aria-hidden="true"
                              />
                            )}
                            <span className="min-w-0">
                              <span className="block truncate text-sm font-medium">{item.label}</span>
                              {item.subtitle && (
                                <span
                                  className="block truncate text-xs"
                                  style={{ color: active ? "var(--ink-secondary)" : "var(--ink-muted)" }}
                                >
                                  {item.subtitle}
                                </span>
                              )}
                            </span>
                          </span>
                          {item.shortcut && <kbd className="studio-kbd shrink-0">{item.shortcut}</kbd>}
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </section>
    </div>
  );
}

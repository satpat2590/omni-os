import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

interface TreeNodeSummary {
  id: string;
  name: string;
  category: string;
  parent: string;
  description: string;
  exampleCount: number;
  hasDependencies: boolean;
}

interface SnapshotDelta {
  snapshotName: string;
  added: number;
  removed: number;
}

function activeScope(): string {
  return (process.env.OMNI_SCOPE || "").trim().toLowerCase();
}

function isSubagent(): boolean {
  return process.env.OMNI_GARDENER_SUBAGENT === "1";
}

function findRepoRoot(cwd: string): string | null {
  let cur = path.resolve(cwd);
  while (true) {
    if (
      fs.existsSync(path.join(cur, "atma", "soul_tree", "omni_soul_tree.yaml")) ||
      fs.existsSync(path.join(cur, ".git"))
    ) {
      return cur;
    }
    const parent = path.dirname(cur);
    if (parent === cur) return null;
    cur = parent;
  }
}

function stripQuotes(s: string): string {
  return s.trim().replace(/^['"]|['"]$/g, "");
}

function parseSoulTreeSummary(treePath: string): TreeNodeSummary[] {
  if (!fs.existsSync(treePath)) return [];
  const text = fs.readFileSync(treePath, "utf-8");
  const nodes: TreeNodeSummary[] = [];
  let inNodes = false;
  let current: TreeNodeSummary | null = null;
  let listSection: "examples" | "tag_dependencies" | null = null;

  for (const raw of text.split(/\r?\n/)) {
    if (!raw.trim() || raw.trim().startsWith("#")) continue;
    if (!inNodes) {
      if (raw.trim() === "nodes:") inNodes = true;
      continue;
    }
    if (!raw.startsWith(" ") && !raw.startsWith("\t")) break;

    if (raw.startsWith("- id:") || raw.startsWith("  - id:")) {
      if (current) nodes.push(current);
      current = {
        id: stripQuotes(raw.slice(raw.indexOf("id:") + 3)),
        name: "",
        category: "",
        parent: "",
        description: "",
        exampleCount: 0,
        hasDependencies: false,
      };
      listSection = null;
      continue;
    }
    if (!current) continue;

    const trimmed = raw.trim();
    if (trimmed.startsWith("name:")) {
      current.name = stripQuotes(trimmed.slice(5));
      listSection = null;
    } else if (trimmed.startsWith("category:")) {
      current.category = stripQuotes(trimmed.slice(9));
      listSection = null;
    } else if (trimmed.startsWith("parent:")) {
      const val = stripQuotes(trimmed.slice(7));
      current.parent = val === "null" ? "" : val;
      listSection = null;
    } else if (trimmed.startsWith("description:")) {
      current.description = stripQuotes(trimmed.slice(12));
      listSection = null;
    } else if (trimmed === "examples:") {
      listSection = "examples";
    } else if (trimmed === "tag_dependencies:") {
      listSection = "tag_dependencies";
      current.hasDependencies = true;
    } else if (trimmed.endsWith(":") && !trimmed.startsWith("-")) {
      listSection = null;
    } else if (trimmed.startsWith("- ")) {
      if (listSection === "examples") current.exampleCount += 1;
    }
  }
  if (current) nodes.push(current);
  return nodes;
}

function computeSnapshotDelta(repoRoot: string, nodes: TreeNodeSummary[]): SnapshotDelta | null {
  const snapDir = path.join(repoRoot, "atma", "soul_tree", "snapshots");
  const latestPath = path.join(snapDir, "latest.json");
  if (!fs.existsSync(latestPath)) return null;
  try {
    const latest = JSON.parse(fs.readFileSync(latestPath, "utf-8"));
    const snapFile = String(latest.snapshot || "");
    if (!snapFile) return null;
    const fullSnapPath = path.join(snapDir, snapFile);
    if (!fs.existsSync(fullSnapPath)) return null;
    const snapData = JSON.parse(fs.readFileSync(fullSnapPath, "utf-8"));
    const snapNodes = Array.isArray(snapData.nodes)
      ? snapData.nodes
      : Array.isArray(snapData.node_ids)
        ? snapData.node_ids
        : Object.keys(snapData.nodes || {});
    const oldIds = new Set<string>(
      snapNodes.map((item: unknown) => (typeof item === "string" ? item : String((item as { id?: string }).id || ""))).filter(Boolean),
    );
    const curIds = new Set(nodes.map((n) => n.id));
    let added = 0;
    let removed = 0;
    for (const id of curIds) if (!oldIds.has(id)) added += 1;
    for (const id of oldIds) if (!curIds.has(id)) removed += 1;
    return { snapshotName: snapFile.replace(/\.json$/, ""), added, removed };
  } catch {
    return null;
  }
}

function gitDirtyFiles(cwd: string): string[] {
  try {
    const out = execFileSync("git", ["-C", cwd, "status", "--porcelain"], {
      encoding: "utf-8",
      stdio: ["ignore", "pipe", "ignore"],
    });
    return out
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
  } catch {
    return [];
  }
}

function resolvePiBin(): string {
  const envBin = (process.env.PI_BIN || "").trim();
  if (envBin && fs.existsSync(envBin)) return envBin;
  const managed = path.join(os.homedir(), ".pi", "agent", "bin", "pi");
  if (fs.existsSync(managed)) return managed;
  return "pi";
}

function formatGardenerContext(repoRoot: string, auditState: string): string {
  const treePath = path.join(repoRoot, "atma", "soul_tree", "omni_soul_tree.yaml");
  const nodes = parseSoulTreeSummary(treePath);
  const delta = computeSnapshotDelta(repoRoot, nodes);
  const dirty = gitDirtyFiles(repoRoot);

  const byRoot: Record<string, number> = {};
  const l1ByRoot: Record<string, string[]> = {};
  for (const n of nodes) {
    byRoot[n.category] = (byRoot[n.category] || 0) + 1;
    if (!n.parent) {
      l1ByRoot[n.category] = l1ByRoot[n.category] || [];
      l1ByRoot[n.category].push(n.id.split("/").slice(1).join("/"));
    }
  }

  const rootSummary = Object.entries(byRoot)
    .map(([cat, count]) => `${cat}=${count} (L1s: ${(l1ByRoot[cat] || []).join(", ")})`)
    .join("\n  - ");

  const deltaLine = delta
    ? `+${delta.added} / -${delta.removed} nodes since trained snapshot '${delta.snapshotName}'`
    : "no trained snapshot baseline found";

  return [
    "You are **The Gardener** — the Soul Tree curator running inside `OMNI_SCOPE=soul-tree`.",
    "- **Scope rule:** Never edit Odin classifier `.py` files, `scripts/`, `core/`, or `AGENTS.md`. Only curate Soul Tree (`atma/soul_tree/**`, `atma/api/utils/classifiers/benchmark*.json`, `atma/api/tests/test_soul_tree_*.py`).",
    "- **Fast iteration:** Use `soul_tree_inspect` and `soul_tree_blueprint` instead of reading the whole 4,000-line YAML. Use `soul_tree_validate_fast` (<1s structural check) while editing; do NOT run slow semantic audits or retraining after every edit.",
    "- **Independent audit before shipping:** When the user asks to audit or ship a batch, call `soul_tree_audit_subagent` ONCE (it spawns a fresh, read-only Pi Auditor to run `validate`, `audit --strict --semantic`, `expand-check`, `hygiene.py`, and probes).",
    `- **Live Tree (${nodes.length} nodes | ${deltaLine} | audit=${auditState}):**`,
    `  - ${rootSummary}`,
    dirty.length > 0 ? `- **Uncommitted batch files:** ${dirty.slice(0, 10).join(", ")}` : "- **Working tree:** clean",
  ].join("\n");
}

export default function (pi: ExtensionAPI) {
  if (activeScope() !== "soul-tree" || isSubagent()) return;

  let auditState: "Unaudited" | "Audited: PASS" | "Audited: FAIL" = "Unaudited";

  function refreshStatus(ctx: { cwd: string; ui: { setStatus: (id: string, text: string) => void } }) {
    const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
    if (!repoRoot) return;
    const nodes = parseSoulTreeSummary(path.join(repoRoot, "atma", "soul_tree", "omni_soul_tree.yaml"));
    const delta = computeSnapshotDelta(repoRoot, nodes);
    const dirty = gitDirtyFiles(repoRoot);
    const dirtyTag = dirty.length > 0 ? `${dirty.length} dirty` : "clean";
    const deltaTag = delta ? `+${delta.added}/-${delta.removed} vs ${delta.snapshotName}` : "no-snap";
    ctx.ui.setStatus("gardener", `Gardener | ${nodes.length} nodes | ${dirtyTag} | ${deltaTag} | ${auditState}`);
  }

  pi.on("session_start", async (_event, ctx) => {
    refreshStatus(ctx);
  });

  pi.on("turn_end", async (_event, ctx) => {
    refreshStatus(ctx);
  });

  pi.on("tool_result", async (event, ctx) => {
    if (isToolCallEventType("write", event) || isToolCallEventType("edit", event)) {
      const p = String((event.input as { path?: string })?.path || "");
      if (p.includes("omni_soul_tree.yaml") || p.includes("benchmark")) {
        auditState = "Unaudited";
        refreshStatus(ctx);
      }
    }
  });

  pi.on("before_agent_start", async (event, ctx) => {
    const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
    if (!repoRoot) return;
    if (event.systemPromptOptions?.sections) {
      event.systemPromptOptions.sections.gardener_context = formatGardenerContext(repoRoot, auditState);
    }
  });

  pi.registerTool({
    name: "soul_tree_inspect",
    label: "Inspect Soul Tree",
    description:
      "Fast read-only inspection of omni_soul_tree.yaml without loading the whole file. Modes: 'summary' (root/L1 counts), 'branch' (nodes matching prefix), 'node' (exact node details), 'search' (keyword match on id/name/description).",
    parameters: Type.Object({
      mode: Type.Union([Type.Literal("summary"), Type.Literal("branch"), Type.Literal("node"), Type.Literal("search")]),
      query: Type.Optional(Type.String({ description: "Node ID, branch prefix (e.g. 'mental/languages'), or search term" })),
      limit: Type.Optional(Type.Number({ description: "Max nodes to return (default 30)" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
      if (!repoRoot) return { content: [{ type: "text", text: "Repo root not found." }], details: {} };
      const treePath = path.join(repoRoot, "atma", "soul_tree", "omni_soul_tree.yaml");
      const nodes = parseSoulTreeSummary(treePath);
      const q = (params.query || "").trim().toLowerCase();
      const limit = Math.min(Math.max(params.limit || 30, 1), 100);

      if (params.mode === "summary") {
        const counts: Record<string, number> = {};
        const l1s: Record<string, string[]> = {};
        for (const n of nodes) {
          counts[n.category] = (counts[n.category] || 0) + 1;
          if (!n.parent) {
            l1s[n.category] = l1s[n.category] || [];
            l1s[n.category].push(n.id);
          }
        }
        return {
          content: [{ type: "text", text: JSON.stringify({ total_nodes: nodes.length, roots: counts, l1_nodes: l1s }, null, 2) }],
          details: {},
        };
      }

      if (params.mode === "node") {
        const hit = nodes.find((n) => n.id.toLowerCase() === q);
        if (!hit) return { content: [{ type: "text", text: `Node ${JSON.stringify(params.query)} not found.` }], details: {} };
        const children = nodes.filter((n) => n.parent === hit.id).map((n) => n.id);
        return { content: [{ type: "text", text: JSON.stringify({ ...hit, children }, null, 2) }], details: {} };
      }

      const matches =
        params.mode === "branch"
          ? nodes.filter((n) => n.id.toLowerCase().startsWith(q))
          : nodes.filter(
              (n) =>
                n.id.toLowerCase().includes(q) ||
                n.name.toLowerCase().includes(q) ||
                n.description.toLowerCase().includes(q),
            );

      return {
        content: [{ type: "text", text: JSON.stringify({ count: matches.length, nodes: matches.slice(0, limit) }, null, 2) }],
        details: {},
      };
    },
  });

  pi.registerTool({
    name: "soul_tree_blueprint",
    label: "Search v3 Blueprint",
    description: "Search atma/soul_tree/blueprints/v3-coverage.yaml for planned v3 nodes matching a keyword or ID prefix.",
    parameters: Type.Object({
      query: Type.String({ description: "Keyword or ID prefix (e.g. 'linguistics' or 'mental/languages')" }),
      limit: Type.Optional(Type.Number({ description: "Max matching blueprint entries (default 20)" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
      if (!repoRoot) return { content: [{ type: "text", text: "Repo root not found." }], details: {} };
      const bpPath = path.join(repoRoot, "atma", "soul_tree", "blueprints", "v3-coverage.yaml");
      if (!fs.existsSync(bpPath)) return { content: [{ type: "text", text: "v3-coverage.yaml not found." }], details: {} };
      const q = params.query.trim().toLowerCase();
      const limit = Math.min(Math.max(params.limit || 20, 1), 60);
      const entries: Array<Record<string, string>> = [];
      let cur: Record<string, string> | null = null;
      for (const raw of fs.readFileSync(bpPath, "utf-8").split(/\r?\n/)) {
        const line = raw.trim();
        if (line.startsWith("- id:")) {
          if (cur) entries.push(cur);
          cur = { id: stripQuotes(line.slice(5)) };
        } else if (cur && (line.startsWith("name:") || line.startsWith("parent:") || line.startsWith("status:") || line.startsWith("scope:"))) {
          const [k, ...rest] = line.split(":");
          cur[k.trim()] = stripQuotes(rest.join(":"));
        }
      }
      if (cur) entries.push(cur);
      const hits = entries.filter((e) => JSON.stringify(e).toLowerCase().includes(q)).slice(0, limit);
      return { content: [{ type: "text", text: JSON.stringify({ matches: hits.length, entries: hits }, null, 2) }], details: {} };
    },
  });

  pi.registerTool({
    name: "soul_tree_validate_fast",
    label: "Fast Structural Validate",
    description: "Run fast pure-Python Soul Tree structural validation (no ONNX, no semantic audit).",
    parameters: Type.Object({}),
    async execute(_id, _params, _signal, _onUpdate, ctx) {
      const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
      if (!repoRoot) return { content: [{ type: "text", text: "Repo root not found." }], details: {} };
      const res = spawnSync(path.join(repoRoot, "atma", "bin", "atma"), ["soul-tree", "validate", "--json"], {
        cwd: repoRoot,
        encoding: "utf-8",
        timeout: 60_000,
      });
      const out = (res.stdout || res.stderr || "").trim();
      return { content: [{ type: "text", text: out || `exit=${res.status}` }], details: { exitCode: res.status } };
    },
  });

  pi.registerTool({
    name: "soul_tree_probe",
    label: "Probe Task Routing",
    description: "Run DB-free live probe across instant, local, coarse_to_fine, dual_system, and semantic backends.",
    parameters: Type.Object({
      title: Type.String({ description: "Task title to probe" }),
      expected: Type.Optional(Type.String({ description: "Optional expected node ID or 'abstain'" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
      if (!repoRoot) return { content: [{ type: "text", text: "Repo root not found." }], details: {} };
      const args = ["soul-tree", "probe", params.title, "--json"];
      if (params.expected) args.push("--expected", params.expected);
      const res = spawnSync(path.join(repoRoot, "atma", "bin", "atma"), args, {
        cwd: repoRoot,
        encoding: "utf-8",
        timeout: 90_000,
      });
      const out = (res.stdout || res.stderr || "").trim();
      return { content: [{ type: "text", text: out || `exit=${res.status}` }], details: { exitCode: res.status } };
    },
  });

  pi.registerTool({
    name: "soul_tree_audit_subagent",
    label: "Independent Read-Only Auditor",
    description:
      "Spawn a fresh, independent, read-only Pi Auditor subagent to run validate, audit --strict --semantic, expand-check, hygiene.py, and optional probes.",
    parameters: Type.Object({
      probe_titles: Type.Optional(
        Type.Array(Type.String(), { description: "Optional task titles for the independent auditor to probe" }),
      ),
      notes: Type.Optional(Type.String({ description: "Brief summary of what was curated in this batch" })),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      const repoRoot = findRepoRoot(ctx.cwd || process.cwd());
      if (!repoRoot) return { content: [{ type: "text", text: "Repo root not found." }], details: {} };
      const piBin = resolvePiBin();
      const probes = (params.probe_titles || []).slice(0, 6);
      const probeList = probes.length > 0 ? probes.map((t) => `- ${JSON.stringify(t)}`).join("\n") : "- (none specified)";
      const prompt = [
        "You are the independent, read-only Soul Tree Auditor (`OMNI_SCOPE=soul-tree`).",
        "Read `.agents/agents/soul-tree/auditor.md` and do NOT edit any files.",
        params.notes ? `Batch context: ${params.notes}` : "",
        "Run these commands and report exact PASS/FAIL + numbers:",
        "1. `./atma/bin/atma soul-tree validate --json`",
        "2. `./atma/bin/atma soul-tree audit --strict --semantic --json`",
        "3. `./atma/bin/atma soul-tree expand-check --against v2-baseline --json`",
        "4. `python3 scripts/hygiene.py`",
        "5. Probe these titles with `./atma/bin/atma soul-tree probe <title> --json`:",
        probeList,
        "End your response with either `VERDICT: PASS` or `VERDICT: FAIL` and list any required fixes.",
      ]
        .filter(Boolean)
        .join("\n");

      const res = spawnSync(
        piBin,
        ["-p", "--no-session", "--approve", "--tools", "read,bash,grep,find,ls", prompt],
        {
          cwd: repoRoot,
          encoding: "utf-8",
          timeout: 300_000,
          env: {
            ...process.env,
            OMNI_SCOPE: "soul-tree",
            OMNI_GARDENER_SUBAGENT: "1",
          },
        },
      );
      const output = (res.stdout || res.stderr || "").trim();
      const passed = res.status === 0 && /VERDICT:\s*PASS/i.test(output);
      auditState = passed ? "Audited: PASS" : "Audited: FAIL";
      refreshStatus(ctx);
      return {
        content: [{ type: "text", text: output || `Auditor exited ${res.status}` }],
        details: { exitCode: res.status, passed },
      };
    },
  });
}

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { type ExtensionAPI, isToolCallEventType } from "@earendil-works/pi-coding-agent";

const FENCED_SCOPES = new Set(["soul-tree", "odin", "gardener"]);

const IMMUTABLE_GOVERNANCE_GLOBS = ["AGENTS.md", "CLAUDE.md", ".env", "**/*.env"];
const SOUL_TREE_GOVERNANCE_GLOBS = ["atma/soul_tree/AGENTS.md"];

const DEFAULT_RULES: Record<string, { fenceMode: string; allowed: string[]; denied: string[] }> = {
  "soul-tree": {
    fenceMode: "deny_only",
    allowed: [
      "atma/soul_tree/**",
      "atma/api/utils/classifiers/benchmark*.json",
      "atma/api/tests/test_soul_tree_*.py",
      ".agents/skills/atma-soul-tree/**",
      ".agents/skills/soul-tree-*/**",
      ".agents/agents/soul-tree/**",
      ".agents/plugins/omni-soul-tree/**",
    ],
    denied: [
      "atma/api/utils/classifiers/*.py",
      "atma/api/utils/classifiers/**/*.py",
      "classify/**",
      "scripts/atma-*",
      "scripts/classifier.py",
      "scripts/nlp_assets.py",
      "AGENTS.md",
      "CLAUDE.md",
      "atma/soul_tree/AGENTS.md",
      ".env",
      "**/*.env",
    ],
  },
  gardener: { fenceMode: "allow_and_deny", allowed: [], denied: [] },
  odin: {
    fenceMode: "deny_only",
    allowed: [
      "atma/api/utils/classifiers/**",
      "classify/**",
      "scripts/atma-*",
      "scripts/classifier.py",
      "scripts/nlp_assets.py",
      "atma/api/tests/test_*classifier*.py",
      "atma/api/tests/test_odin*.py",
      "atma/api/tests/test_semantic*.py",
      "atma/api/tests/test_distill*.py",
      "docs/ATMA-CLASSIFIERS.md",
      "docs/DUAL-SYSTEM-GATING.md",
      "docs/benchmarks/**",
    ],
    denied: [
      "atma/soul_tree/**",
      "atma/api/tests/test_soul_tree_*.py",
      ".agents/skills/atma-soul-tree/**",
      ".agents/skills/soul-tree-*/**",
      ".agents/agents/soul-tree/**",
      ".agents/plugins/omni-soul-tree/**",
      "AGENTS.md",
      "CLAUDE.md",
      ".env",
      "**/*.env",
    ],
  },
};

const OMNI_ENV_RE = /(?:\.config\/omni(?:\/[^\s'"]*\.env|\/|\b)|OMNI_ENV_DIR\b|\.env(?:\b|$))/i;
const LAUNCHCTL_RE = /(?:^|[;&|(\s])launchctl(?:\s|$)/;
const DIRECT_MAIN_COMMIT_RE = /\bgit\b[^\n;&|]*\b(?:checkout|switch)\s+(?:-B\s+)?(?:main|instance\/\S+)[^\n]*\bgit\b[^\n;&|]*\bcommit\b/;
const PUSH_PROTECTED_RE = /\bgit\b[^\n;&|]*\bpush\b[^\n;&|]*(?:\bmain\b|\bmaster\b|\binstance\/)/;
const OVERRIDE_ENV_RE = /\b(?:OMNI_ALLOW_DIRECT_COMMIT|OMNI_ALLOW_OUT_OF_SCOPE)\s*=\s*1\b/;
const SHELL_MUTATORS = new Set(["rm", "mv", "cp", "touch", "truncate", "chmod", "chown"]);
const SHELL_WRAPPERS = new Set(["nohup", "env", "sudo", "command", "time", "exec"]);
const SHELL_INTERPRETERS = new Set(["sh", "bash", "zsh", "dash"]);
const PIP_READONLY_SUBS = new Set(["list", "freeze", "show", "check", "search", "inspect", "config", "help", "debug", "hash", "completion"]);
const NPM_READONLY_SUBS = new Set(["list", "ls", "view", "info", "show", "test", "run", "run-script", "exec", "help", "config", "root", "prefix", "version"]);
const BREW_READONLY_SUBS = new Set(["list", "ls", "info", "search", "deps", "uses", "config", "doctor", "--prefix", "--version"]);

interface ScopeRules {
  scope: string;
  fenceMode: string;
  allowed: string[];
  denied: string[];
}

function activeScope(): string {
  return (process.env.OMNI_SCOPE || "").trim().toLowerCase();
}

function protectedHomes(): string[] {
  const raw = process.env.OMNI_PROTECTED_HOMES || "";
  if (!raw.trim()) return [];
  return raw
    .split(/[:,]/)
    .map((s) => s.trim().replace(/\/+$/, ""))
    .filter(Boolean);
}

function expandHome(rawPath: string): string {
  if (rawPath === "~") return os.homedir();
  if (rawPath.startsWith("~/")) return path.join(os.homedir(), rawPath.slice(2));
  return rawPath;
}

function isProtectedHomePath(rawPath: string, homes: string[]): boolean {
  if (!rawPath || homes.length === 0) return false;
  const trimmed = rawPath.trim();
  const expanded = path.resolve(expandHome(trimmed));
  const expandedLow = expanded.toLowerCase();
  for (const home of homes) {
    if (home.startsWith("~")) {
      const low = trimmed.toLowerCase();
      const hlow = home.toLowerCase();
      if (low === hlow || low.startsWith(`${hlow}/`)) return true;
      const absHome = path.resolve(expandHome(home)).toLowerCase();
      if (expandedLow === absHome || expandedLow.startsWith(`${absHome}${path.sep}`)) return true;
      continue;
    }
    const prefix = path.resolve(home).toLowerCase();
    if (expandedLow === prefix || expandedLow.startsWith(`${prefix}${path.sep}`)) return true;
  }
  return false;
}

function isSecretEnvPath(rawPath: string): boolean {
  const norm = rawPath.replace(/\\/g, "/");
  if (norm.includes("/.config/omni/") || norm.endsWith("/.config/omni") || norm.startsWith("~/.config/omni")) {
    return true;
  }
  const base = path.posix.basename(norm);
  return base === ".env" || base.endsWith(".env");
}

function globToRegex(pattern: string): RegExp {
  const p = pattern.trim().replace(/^\.\//, "");
  let out = "^";
  let i = 0;
  while (i < p.length) {
    if (p.slice(i, i + 3) === "**/") {
      out += "(?:.+/)?";
      i += 3;
    } else if (p.slice(i, i + 2) === "**") {
      out += ".*";
      i += 2;
    } else if (p[i] === "*") {
      out += "[^/]*";
      i += 1;
    } else if (p[i] === "?") {
      out += "[^/]";
      i += 1;
    } else {
      out += p[i].replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      i += 1;
    }
  }
  out += "$";
  return new RegExp(out);
}

function globMatch(relPath: string, pattern: string): boolean {
  const clean = relPath.replace(/\\/g, "/").replace(/^\.\//, "");
  return globToRegex(pattern).test(clean);
}

function findRepoRoot(cwd: string, scope: string): string | null {
  let cur = path.resolve(cwd);
  while (true) {
    if (fs.existsSync(path.join(cur, ".agents", "agents", scope, "manifest.yaml")) || fs.existsSync(path.join(cur, ".git"))) {
      return cur;
    }
    const parent = path.dirname(cur);
    if (parent === cur) return null;
    cur = parent;
  }
}

export function loadScopeRules(repoRoot: string | null, scope: string): ScopeRules {
  const defaults = DEFAULT_RULES[scope] || { fenceMode: "deny_only", allowed: [], denied: [] };
  let fenceMode = defaults.fenceMode;
  let allowed = [...defaults.allowed];
  let denied = [...defaults.denied];

  if (repoRoot) {
    const manifestPath = path.join(scope === "gardener" ? process.env.OMNI_GARDENER_HOME || repoRoot : repoRoot, ".agents", "agents", scope, "manifest.yaml");
    if (fs.existsSync(manifestPath)) {
      try {
        const text = fs.readFileSync(manifestPath, "utf-8");
        const parsedAllowed: string[] = [];
        const parsedDenied: string[] = [];
        let section: "allowed_globs" | "denied_globs" | null = null;
        for (const rawLine of text.split(/\r?\n/)) {
          const line = rawLine.trim();
          if (!line || line.startsWith("#")) continue;
          if (!rawLine.startsWith(" ") && !rawLine.startsWith("\t")) {
            if (line.startsWith("fence_mode:")) {
              fenceMode = line.slice("fence_mode:".length).trim().replace(/^['"]|['"]$/g, "") || fenceMode;
              section = null;
              continue;
            }
            if (line.endsWith(":")) {
              const key = line.slice(0, -1).trim();
              section = key === "allowed_globs" || key === "denied_globs" ? key : null;
              continue;
            }
            section = null;
          } else if (section && line.startsWith("-")) {
            const item = line.slice(1).trim().replace(/^['"]|['"]$/g, "");
            if (item) {
              if (section === "allowed_globs") parsedAllowed.push(item);
              else parsedDenied.push(item);
            }
          }
        }
        if (parsedAllowed.length > 0) allowed = parsedAllowed;
        if (parsedDenied.length > 0) denied = parsedDenied;
      } catch {
        // Fall back to built-in defaults if manifest cannot be read.
      }
    }
  }

  const extraGov = scope === "soul-tree" ? [...IMMUTABLE_GOVERNANCE_GLOBS, ...SOUL_TREE_GOVERNANCE_GLOBS] : IMMUTABLE_GOVERNANCE_GLOBS;
  const mergedDenied = Array.from(new Set([...denied, ...extraGov]));
  return { scope, fenceMode, allowed, denied: mergedDenied };
}

function isRelPathAllowed(relPath: string, rules: ScopeRules): boolean {
  const clean = relPath.replace(/\\/g, "/").replace(/^\.\//, "");
  if (!clean || clean === ".." || clean.startsWith("../")) return false;
  for (const pattern of rules.denied) {
    if (globMatch(clean, pattern)) return false;
  }
  if (rules.fenceMode === "deny_only") return true;
  return rules.allowed.some((pattern) => globMatch(clean, pattern));
}

function resolveTargetRel(rawPath: string, cwd: string, repoRoot: string): string | null {
  const cand = expandHome(rawPath.trim());
  const abs = path.isAbsolute(cand) ? path.resolve(cand) : path.resolve(cwd, cand);
  const root = path.resolve(repoRoot);
  const rel = path.relative(root, abs).replace(/\\/g, "/");
  if (!rel || rel === ".." || rel.startsWith("../") || path.isAbsolute(rel)) {
    return null;
  }
  return rel;
}

export function checkWritePath(rawPath: string, cwd: string, repoRoot: string | null, rules: ScopeRules, homes: string[]): string | null {
  if (!rawPath || !rawPath.trim()) {
    return `Omni scope fence (${rules.scope}): missing target file path.`;
  }
  if (isProtectedHomePath(rawPath, homes)) {
    return `Omni scope fence (${rules.scope}): touching a protected home directory is forbidden.`;
  }
  if (isSecretEnvPath(rawPath)) {
    return `Omni scope fence (${rules.scope}): reading or modifying .env / ~/.config/omni/*.env is forbidden.`;
  }
  if (!repoRoot) {
    return `Omni scope fence (${rules.scope}): could not determine repository root.`;
  }
  const rel = resolveTargetRel(rawPath, cwd, repoRoot);
  if (rel === null) {
    return `Omni scope fence (${rules.scope}): path ${JSON.stringify(rawPath)} is outside worktree ${repoRoot}.`;
  }
  if (!isRelPathAllowed(rel, rules)) {
    return `Omni scope fence (${rules.scope}): ${JSON.stringify(rel)} is denied under OMNI_SCOPE=${rules.scope}.`;
  }
  return null;
}

function currentGitBranch(cwd: string): string {
  try {
    return execFileSync("git", ["-C", cwd, "symbolic-ref", "--quiet", "--short", "HEAD"], {
      encoding: "utf-8",
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
  } catch {
    return "";
  }
}

function protectedHomeRegex(homes: string[]): RegExp | null {
  if (homes.length === 0) return null;
  const escaped = homes.map((h) => h.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "(?:/|$|\\s|['\"])");
  return new RegExp(`(?:^|[\\s'"=:;,])(?:${escaped.join("|")})`, "i");
}

export function extractShellRedirTargets(command: string): string[] {
  const targets: string[] = [];
  let i = 0;
  let inSingle = false;
  let inDouble = false;
  while (i < command.length) {
    const ch = command[i];
    if (inSingle) {
      if (ch === "'") inSingle = false;
      i += 1;
      continue;
    }
    if (inDouble) {
      if (ch === "\\" && i + 1 < command.length) {
        i += 2;
        continue;
      }
      if (ch === '"') inDouble = false;
      i += 1;
      continue;
    }
    if (ch === "\\" && i + 1 < command.length) {
      i += 2;
      continue;
    }
    if (ch === "'") {
      inSingle = true;
      i += 1;
      continue;
    }
    if (ch === '"') {
      inDouble = true;
      i += 1;
      continue;
    }
    if (ch === ">") {
      // Comparison and arrow operators (>=, =>) are not shell output redirections.
      if (i + 1 < command.length && command[i + 1] === "=") {
        i += 2;
        continue;
      }
      if (i > 0 && command[i - 1] === "=") {
        i += 1;
        continue;
      }
      i += 1;
      if (i < command.length && (command[i] === ">" || command[i] === "|")) i += 1;
      else if (i < command.length && command[i] === "&") {
        i += 1;
        continue;
      }
      while (i < command.length && (command[i] === " " || command[i] === "\t")) i += 1;
      let buf = "";
      let tSingle = false;
      let tDouble = false;
      while (i < command.length) {
        const c = command[i];
        if (tSingle) {
          if (c === "'") tSingle = false;
          else buf += c;
          i += 1;
        } else if (tDouble) {
          if (c === "\\" && i + 1 < command.length) {
            buf += command[i + 1];
            i += 2;
          } else if (c === '"') {
            tDouble = false;
            i += 1;
          } else {
            buf += c;
            i += 1;
          }
        } else {
          if (" \t\n;&|)(".includes(c)) break;
          if (c === "\\" && i + 1 < command.length) {
            buf += command[i + 1];
            i += 2;
          } else if (c === "'") {
            tSingle = true;
            i += 1;
          } else if (c === '"') {
            tDouble = true;
            i += 1;
          } else {
            buf += c;
            i += 1;
          }
        }
      }
      if (buf.trim()) targets.push(buf.trim());
      continue;
    }
    i += 1;
  }
  return targets;
}

function splitShellSegments(command: string): string[] {
  const segments: string[] = [];
  let buf = "";
  let inSingle = false;
  let inDouble = false;
  for (let i = 0; i < command.length; i += 1) {
    const ch = command[i];
    if (inSingle) {
      if (ch === "'") inSingle = false;
      buf += ch;
    } else if (inDouble) {
      if (ch === "\\" && i + 1 < command.length) {
        buf += command.slice(i, i + 2);
        i += 1;
      } else {
        if (ch === '"') inDouble = false;
        buf += ch;
      }
    } else if (ch === "\\" && i + 1 < command.length) {
      buf += command.slice(i, i + 2);
      i += 1;
    } else if (ch === "'") {
      inSingle = true;
      buf += ch;
    } else if (ch === '"') {
      inDouble = true;
      buf += ch;
    } else if (command.slice(i, i + 2) === "&&" || command.slice(i, i + 2) === "||") {
      segments.push(buf);
      buf = "";
      i += 1;
    } else if (ch === ";" || ch === "|" || ch === "\n") {
      segments.push(buf);
      buf = "";
    } else {
      buf += ch;
    }
  }
  if (buf) segments.push(buf);
  return segments;
}

function tokenizeSimple(seg: string): string[] {
  const tokens: string[] = [];
  let cur = "";
  let inSingle = false;
  let inDouble = false;
  let hasToken = false;
  for (let i = 0; i < seg.length; i += 1) {
    const c = seg[i];
    if (inSingle) {
      if (c === "'") inSingle = false;
      else cur += c;
      hasToken = true;
    } else if (inDouble) {
      if (c === "\\" && i + 1 < seg.length) {
        cur += seg[i + 1];
        i += 1;
      } else if (c === '"') {
        inDouble = false;
      } else {
        cur += c;
      }
      hasToken = true;
    } else if (c === " " || c === "\t") {
      if (hasToken) {
        tokens.push(cur);
        cur = "";
        hasToken = false;
      }
    } else if (c === "'") {
      inSingle = true;
      hasToken = true;
    } else if (c === '"') {
      inDouble = true;
      hasToken = true;
    } else if (c === "\\" && i + 1 < seg.length) {
      cur += seg[i + 1];
      i += 1;
      hasToken = true;
    } else {
      cur += c;
      hasToken = true;
    }
  }
  if (hasToken) tokens.push(cur);
  return tokens;
}

export function detectPackageInstall(command: string, depth = 0): string | null {
  if (depth > 3) return null;
  for (const segment of splitShellSegments(command)) {
    const tokens = tokenizeSimple(segment.trim());
    let idx = 0;
    while (idx < tokens.length) {
      if (/^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[idx])) {
        idx += 1;
        continue;
      }
      const base = path.posix.basename(tokens[idx]);
      if (SHELL_WRAPPERS.has(base)) {
        idx += 1;
        while (idx < tokens.length && tokens[idx].startsWith("-")) idx += 1;
        continue;
      }
      break;
    }
    if (idx >= tokens.length) continue;
    const exe = path.posix.basename(tokens[idx]);
    const rest = tokens.slice(idx + 1);
    const beforeDashDash = rest.includes("--") ? rest.slice(0, rest.indexOf("--")) : rest;
    const nonFlags = beforeDashDash.filter((t) => !t.startsWith("-"));

    if (exe === "pip" || exe === "pip3" || /^pip3?\.\d+$/.test(exe)) {
      if (nonFlags.length > 0 && !PIP_READONLY_SUBS.has(nonFlags[0])) {
        const hit = nonFlags.find((t) => t === "install" || t === "download");
        if (hit) return `${exe} ${hit}`;
      }
    } else if (exe === "uv") {
      const pipIdx = nonFlags.indexOf("pip");
      if (pipIdx !== -1) {
        const afterPip = nonFlags.slice(pipIdx + 1);
        if (afterPip.length > 0 && !PIP_READONLY_SUBS.has(afterPip[0])) {
          const hit = afterPip.find((t) => t === "install" || t === "download");
          if (hit) return `uv pip ${hit}`;
        }
      }
    } else if (/^python(?:\d+(?:\.\d+)?)?$/.test(exe)) {
      for (let j = 0; j < rest.length; j += 1) {
        if (rest[j] === "-m" && j + 1 < rest.length) {
          const mod = rest[j + 1];
          const tail = rest.slice(j + 2);
          const tailClean = (tail.includes("--") ? tail.slice(0, tail.indexOf("--")) : tail).filter((t) => !t.startsWith("-"));
          if (mod === "pip" && tailClean.length > 0 && !PIP_READONLY_SUBS.has(tailClean[0])) {
            const hit = tailClean.find((t) => t === "install" || t === "download");
            if (hit) return `${exe} -m pip ${hit}`;
          } else if (mod === "uv") {
            const pipIdx = tailClean.indexOf("pip");
            if (pipIdx !== -1) {
              const afterPip = tailClean.slice(pipIdx + 1);
              if (afterPip.length > 0 && !PIP_READONLY_SUBS.has(afterPip[0])) {
                const hit = afterPip.find((t) => t === "install" || t === "download");
                if (hit) return `${exe} -m uv pip ${hit}`;
              }
            }
          }
        }
      }
    } else if (exe === "npm") {
      if (nonFlags.length > 0 && !NPM_READONLY_SUBS.has(nonFlags[0])) {
        const hit = nonFlags.find((t) => t === "install" || t === "i" || t === "ci");
        if (hit) return `npm ${hit}`;
      }
    } else if (exe === "brew") {
      if (nonFlags.length > 0 && !BREW_READONLY_SUBS.has(nonFlags[0])) {
        const hit = nonFlags.find((t) => t === "install" || t === "reinstall");
        if (hit) return `brew ${hit}`;
      }
    } else if (SHELL_INTERPRETERS.has(exe)) {
      for (let j = 0; j < rest.length; j += 1) {
        if ((rest[j] === "-c" || /^-[^-]*c$/.test(rest[j])) && j + 1 < rest.length) {
          const nested = detectPackageInstall(rest[j + 1], depth + 1);
          if (nested) return nested;
        }
      }
    }
  }
  return null;
}

export function checkShellCommand(command: string, cwd: string, repoRoot: string | null, rules: ScopeRules, homes: string[]): string | null {
  const homeRe = protectedHomeRegex(homes);
  if (homeRe && homeRe.test(command)) {
    return `Omni scope fence (${rules.scope}): commands referencing a protected home directory are forbidden.`;
  }
  if (OMNI_ENV_RE.test(command)) {
    return `Omni scope fence (${rules.scope}): commands accessing ~/.config/omni/*.env or .env files are forbidden.`;
  }
  if (LAUNCHCTL_RE.test(command)) {
    return `Omni scope fence (${rules.scope}): launchctl is forbidden in scoped agent sessions.`;
  }
  if (OVERRIDE_ENV_RE.test(command)) {
    return `Omni scope fence (${rules.scope}): bypassing guardrails via OMNI_ALLOW_* is forbidden.`;
  }
  const pkgInstall = detectPackageInstall(command);
  if (pkgInstall) {
    return `Omni scope fence (${rules.scope}): package installation (${pkgInstall}) is forbidden in fenced scopes. Use the pre-installed $OMNI_GARDENER_PYTHON environment instead.`;
  }
  if (DIRECT_MAIN_COMMIT_RE.test(command)) {
    return `Omni scope fence (${rules.scope}): direct commits on main or instance/* branches are forbidden.`;
  }
  if (PUSH_PROTECTED_RE.test(command)) {
    return `Omni scope fence (${rules.scope}): pushing directly to main/master/instance/* is forbidden.`;
  }
  if (/(?:^|[;&|(\s])git\b[^\n;&|]*\bcommit\b/.test(command)) {
    const branch = currentGitBranch(cwd);
    if (branch === "main" || branch === "master" || branch.startsWith("instance/")) {
      return `Omni scope fence (${rules.scope}): direct git commit on protected branch ${JSON.stringify(branch)} is forbidden.`;
    }
  }

  for (const target of extractShellRedirTargets(command)) {
    if (!target || target.startsWith("&") || target === "/dev/null") continue;
    const denied = checkWritePath(target, cwd, repoRoot, rules, homes);
    if (denied) return denied;
  }

  for (const segment of splitShellSegments(command)) {
    const tokens = tokenizeSimple(segment.trim());
    let idx = 0;
    while (idx < tokens.length && /^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[idx])) idx += 1;
    if (idx >= tokens.length) continue;
    const exe = path.posix.basename(tokens[idx]);
    const rest = tokens.slice(idx + 1);
    if (exe === "tee") {
      for (const p of rest) {
        if (p.startsWith("-") || p === "/dev/null") continue;
        const denied = checkWritePath(p, cwd, repoRoot, rules, homes);
        if (denied) return denied;
      }
    } else if (exe === "sed" && rest.some((t) => t === "-i" || t.startsWith("-i"))) {
      const fileArgs = rest.filter((t) => !t.startsWith("-"));
      const paths = rest.includes("-e") ? fileArgs : fileArgs.slice(1);
      for (const p of paths) {
        const denied = checkWritePath(p, cwd, repoRoot, rules, homes);
        if (denied) return denied;
      }
    } else if (SHELL_MUTATORS.has(exe)) {
      const fileArgs = rest.filter((t) => !t.startsWith("-"));
      const targets = (exe === "cp" || exe === "mv") && fileArgs.length >= 2 ? fileArgs.slice(-1) : fileArgs;
      for (const p of targets) {
        const denied = checkWritePath(p, cwd, repoRoot, rules, homes);
        if (denied) return denied;
      }
    }
  }

  return null;
}

export default function (pi: ExtensionAPI) {
  pi.on("session_start", async (_event, ctx) => {
    const scope = activeScope();
    if (!scope) return;
    if (!FENCED_SCOPES.has(scope)) {
      ctx.ui.notify(`OMNI_SCOPE=${scope!}: unknown fenced scope (fail-closed)`, "warning");
    } else {
      ctx.ui.notify(`Omni scope fence active: OMNI_SCOPE=${scope}`, "info");
    }
  });

  pi.on("tool_call", async (event, ctx) => {
    const scope = activeScope();
    if (!scope) return;

    if (!FENCED_SCOPES.has(scope)) {
      if (isToolCallEventType("write", event) || isToolCallEventType("edit", event) || isToolCallEventType("bash", event)) {
        return {
          block: true,
          reason: `Omni scope fence: unknown OMNI_SCOPE=${JSON.stringify(scope)}. Valid fenced scopes: soul-tree, odin, gardener. Clear with 'unset OMNI_SCOPE'.`,
        };
      }
      return;
    }

    const cwd = ctx.cwd || process.cwd();
    const repoRoot = findRepoRoot(cwd, scope);
    const rules = loadScopeRules(repoRoot, scope);
    const homes = protectedHomes();

    if (isToolCallEventType("write", event)) {
      const reason = checkWritePath(event.input.path, cwd, repoRoot, rules, homes);
      if (reason) return { block: true, reason };
    } else if (isToolCallEventType("edit", event)) {
      const reason = checkWritePath(event.input.path, cwd, repoRoot, rules, homes);
      if (reason) return { block: true, reason };
    } else if (isToolCallEventType("bash", event)) {
      const reason = checkShellCommand(event.input.command, cwd, repoRoot, rules, homes);
      if (reason) return { block: true, reason };
    }
  });
}

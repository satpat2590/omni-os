import { callAuthed, isLocalConnection } from "./api";
import type { RoadmapUnitView } from "./roadmap";
import type { HostConnection } from "./storage";

export interface SoulTreeNodeProjection {
  rank: string;
  demonstrated_score: number;
  current_score: number;
  coverage: number;
  freshness: number;
}

export interface SoulTreeNode {
  node_id: string;
  progress_mode?: string;
  projection?: SoulTreeNodeProjection;
}

export interface SoulTreeMastery {
  subtree: string;
  nodes: SoulTreeNode[];
  rollup?: {
    rank?: string;
    demonstrated_score?: number;
    current_score?: number;
  };
  milestone?: string;
}

/** Marked answers, as Atma reports them. There is no percentage: work it out from these. */
export interface ExamScore {
  correct: number;
  total: number;
  skills: Record<string, { correct: number; total: number }>;
}

export interface ExamLevelResult extends ExamScore {
  level: string;
  passed: boolean;
  not_tested: string[];
  at?: string;
}

/** A level or placement exam reports `levels`; a skill check reports a bare score. */
export type ExamResult = Partial<ExamScore> & { levels?: ExamLevelResult[] };

export interface ExamLevelInfo {
  id: string;
  name: string;
  description?: string;
  questions?: number;
  skills?: string[];
  latest?: ExamLevelResult | null;
}

export interface ExamSkillInfo {
  id: string;
  name: string;
  strand?: string;
  node?: string;
  tested?: boolean;
}

export interface ExamSummary {
  id: string;
  name: string;
  language: string;
  level?: string;
  /** The percentage a pass needs. */
  pass_overall: number;
  levels: ExamLevelInfo[];
  skills: ExamSkillInfo[];
}

export interface ExamQuestion {
  position: number;
  instruction?: string;
  prompt: string;
  choices?: string[];
  answered: boolean;
  correct?: boolean;
  answer?: string;
  why?: string;
}

export interface ExamSession {
  id: string;
  exam: string;
  kind: "check" | "level" | "placement";
  level: string;
  skill?: string | null;
  status: "open" | "finished" | "stopped";
  result?: ExamResult | null;
  questions: ExamQuestion[];
}

export interface MasteryQuizQuestion {
  position: number;
  prompt: string;
  answered: boolean;
  correct?: boolean;
  response?: string;
  answer?: string;
}

export interface MasteryQuizSession {
  id: string;
  objective_id: string;
  node_id: string;
  status: string;
  questions: MasteryQuizQuestion[];
}

export function examPercent({ correct, total }: { correct: number; total: number }): number | null {
  return total > 0 ? Math.round((100 * correct) / total) : null;
}

/** Fewer questions than this on a skill is luck: Atma's `PROOF_QUESTIONS` in `utils/exams.py`. */
const PROOF_QUESTIONS = 5;

/**
 * Whether a finished session was passed, and its score. A stage exam carries the server's verdict. A
 * skill check carries none, so Atma's rule for one is applied to the exam's own pass mark.
 */
export function examOutcome(
  session: Pick<ExamSession, "status" | "result">,
  passOverall?: number,
): { passed: boolean; percent: number | null } {
  const { levels, correct = 0, total = 0 } = session.result ?? {};
  if (levels) {
    const sum = (key: "correct" | "total") => levels.reduce((n, level) => n + level[key], 0);
    return {
      passed: levels.some((level) => level.passed),
      percent: examPercent({ correct: sum("correct"), total: sum("total") }),
    };
  }
  return {
    passed:
      session.status === "finished" &&
      passOverall !== undefined &&
      total >= PROOF_QUESTIONS &&
      100 * correct >= passOverall * total,
    percent: examPercent({ correct, total }),
  };
}

export function treeMetaForPack(packId: string): { subtree: string; examId: string } | null {
  switch (packId) {
    case "ja":
      return { subtree: "mental/languages/japanese", examId: "japanese" };
    case "hi":
      return { subtree: "mental/languages/hindi", examId: "hindi" };
    default:
      return null;
  }
}

export async function fetchSoulTreeMastery(
  conn: HostConnection | null | undefined,
  packId: string,
): Promise<SoulTreeMastery | null> {
  if (!conn || isLocalConnection(conn)) return null;
  const meta = treeMetaForPack(packId);
  if (!meta) return null;
  try {
    return await callAuthed<SoulTreeMastery>(
      conn,
      "GET",
      `/api/mastery?subtree=${encodeURIComponent(meta.subtree)}`,
    );
  } catch {
    return null;
  }
}

export async function fetchExams(conn: HostConnection | null | undefined): Promise<ExamSummary[]> {
  if (!conn || isLocalConnection(conn)) return [];
  try {
    const res = await callAuthed<ExamSummary[]>(conn, "GET", "/api/exams");
    return Array.isArray(res) ? res : [];
  } catch {
    return [];
  }
}

export function startExamSession(
  conn: HostConnection,
  input: {
    exam: string;
    kind: "check" | "level" | "placement";
    level: string;
    skill?: string;
    audio?: boolean;
  },
): Promise<ExamSession> {
  return callAuthed<ExamSession>(conn, "POST", "/api/exams/sessions", {
    exam: input.exam,
    kind: input.kind,
    level: input.level,
    skill: input.skill ?? null,
    audio: input.audio ?? false,
  });
}

export function answerExamQuestion(
  conn: HostConnection,
  sessionId: string,
  position: number,
  response: string,
): Promise<ExamSession> {
  return callAuthed<ExamSession>(
    conn,
    "POST",
    `/api/exams/sessions/${encodeURIComponent(sessionId)}/answers`,
    {
      position,
      response,
    },
  );
}

export function startMasteryQuiz(conn: HostConnection, objectiveId: string): Promise<MasteryQuizSession> {
  return callAuthed<MasteryQuizSession>(conn, "POST", "/api/mastery/quizzes", {
    objective_id: objectiveId,
  });
}

export function answerMasteryQuiz(
  conn: HostConnection,
  quizId: string,
  position: number,
  response: string,
  hinted = false,
): Promise<MasteryQuizSession> {
  return callAuthed<MasteryQuizSession>(
    conn,
    "POST",
    `/api/mastery/quizzes/${encodeURIComponent(quizId)}/answers`,
    { position, response, hinted },
  );
}

export function mapUnitToSkillTarget(
  packId: string,
  unit: Pick<RoadmapUnitView, "level" | "skills" | "items">,
): {
  soulTreeNode: string | null;
  examId: string | null;
  examLevel: string;
  examSkill: string | undefined;
} {
  const meta = treeMetaForPack(packId);
  const firstNode =
    unit.items.map((i) => i.item.soul_tree_node).find((n): n is string => Boolean(n)) ??
    meta?.subtree ??
    null;

  if (packId === "hi") {
    const isScript = firstNode?.includes("devanagari") || unit.items.every((i) => i.item.kind === "script");
    const examLevel = isScript ? "vowels" : unit.level === "a2" ? "a2" : "a1";
    const examSkill = isScript
      ? "script"
      : firstNode?.includes("listening")
        ? "listening"
        : firstNode?.includes("reading")
          ? "reading"
          : firstNode?.includes("grammar")
            ? "grammar"
            : "vocabulary";
    return {
      soulTreeNode: firstNode,
      examId: meta?.examId ?? null,
      examLevel,
      examSkill,
    };
  }

  // Japanese default mapping
  const examSkill = firstNode?.includes("katakana")
    ? "katakana"
    : firstNode?.includes("hiragana")
      ? "hiragana"
      : firstNode?.includes("kanji")
        ? "kanji"
        : firstNode?.includes("listening")
          ? "listening"
          : firstNode?.includes("reading")
            ? "reading"
            : firstNode?.includes("grammar")
              ? "grammar"
              : "vocabulary";
  // The kana level asks only hiragana and katakana, so follow the skill: kanji are "script" items too.
  const isKana = examSkill === "hiragana" || examSkill === "katakana";
  const examLevel = isKana ? "kana" : unit.level === "n4" ? "n4" : "n5";

  return {
    soulTreeNode: firstNode,
    examId: meta?.examId ?? null,
    examLevel,
    examSkill,
  };
}

export function formatRankLabel(rank?: string): string {
  if (!rank) return "Unassessed";
  return rank.charAt(0).toUpperCase() + rank.slice(1).toLowerCase();
}

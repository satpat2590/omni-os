export type Point = [number, number];

export interface GuidedStrokeResult {
  valid: boolean;
  reason?: "too_short" | "reversed" | "off_target" | "wrong_shape";
  feedback: string;
}

const TOKEN_RE = /[MmLlHhVvQqCcZz]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?/g;
const COMMAND_CHARS = new Set("MmLlHhVvQqCcZz");
const EPS = 1e-6;

function sampleQuadBezier(p0: Point, p1: Point, p2: Point, steps = 8): Point[] {
  const pts: Point[] = [];
  for (let i = 1; i <= steps; i++) {
    const t = i / steps;
    const mt = 1 - t;
    pts.push([
      mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
      mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1],
    ]);
  }
  return pts;
}

function sampleCubicBezier(p0: Point, p1: Point, p2: Point, p3: Point, steps = 10): Point[] {
  const pts: Point[] = [];
  for (let i = 1; i <= steps; i++) {
    const t = i / steps;
    const mt = 1 - t;
    pts.push([
      mt * mt * mt * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t * t * t * p3[0],
      mt * mt * mt * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t * t * t * p3[1],
    ]);
  }
  return pts;
}

export function parseSvgStroke(pathStr: string): Point[] {
  const tokens = pathStr.match(TOKEN_RE) ?? [];
  if (!tokens.length) return [];
  const points: Point[] = [];
  let idx = 0;
  let cmd: string | null = null;
  let cx = 0;
  let cy = 0;
  let sx = 0;
  let sy = 0;

  const nextFloat = (): number => {
    const raw = tokens[idx];
    if (!raw || COMMAND_CHARS.has(raw)) throw new Error(`Missing arg for ${cmd}`);
    idx += 1;
    return Number.parseFloat(raw);
  };

  while (idx < tokens.length) {
    const tok = tokens[idx];
    if (tok && COMMAND_CHARS.has(tok)) {
      cmd = tok;
      idx += 1;
    } else if (!cmd) {
      return [];
    }

    if (cmd === "M" || cmd === "m") {
      const x = nextFloat();
      const y = nextFloat();
      if (cmd === "m" && points.length) {
        cx += x;
        cy += y;
      } else {
        cx = x;
        cy = y;
      }
      sx = cx;
      sy = cy;
      points.push([cx, cy]);
      cmd = cmd === "m" ? "l" : "L";
    } else if (cmd === "L" || cmd === "l") {
      const x = nextFloat();
      const y = nextFloat();
      if (cmd === "l") {
        cx += x;
        cy += y;
      } else {
        cx = x;
        cy = y;
      }
      points.push([cx, cy]);
    } else if (cmd === "H" || cmd === "h") {
      const x = nextFloat();
      cx = cmd === "h" ? cx + x : x;
      points.push([cx, cy]);
    } else if (cmd === "V" || cmd === "v") {
      const y = nextFloat();
      cy = cmd === "v" ? cy + y : y;
      points.push([cx, cy]);
    } else if (cmd === "Q" || cmd === "q") {
      const x1 = nextFloat();
      const y1 = nextFloat();
      const x = nextFloat();
      const y = nextFloat();
      const p1: Point = cmd === "q" ? [cx + x1, cy + y1] : [x1, y1];
      const p2: Point = cmd === "q" ? [cx + x, cy + y] : [x, y];
      points.push(...sampleQuadBezier([cx, cy], p1, p2));
      cx = p2[0];
      cy = p2[1];
    } else if (cmd === "C" || cmd === "c") {
      const x1 = nextFloat();
      const y1 = nextFloat();
      const x2 = nextFloat();
      const y2 = nextFloat();
      const x = nextFloat();
      const y = nextFloat();
      const p1: Point = cmd === "c" ? [cx + x1, cy + y1] : [x1, y1];
      const p2: Point = cmd === "c" ? [cx + x2, cy + y2] : [x2, y2];
      const p3: Point = cmd === "c" ? [cx + x, cy + y] : [x, y];
      points.push(...sampleCubicBezier([cx, cy], p1, p2, p3));
      cx = p3[0];
      cy = p3[1];
    } else if (cmd === "Z" || cmd === "z") {
      if (points.length) points.push([sx, sy]);
      cx = sx;
      cy = sy;
      cmd = null;
    } else {
      return [];
    }
  }
  return points;
}

export function pathLength(points: readonly Point[]): number {
  let len = 0;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
    if (a && b) len += Math.hypot(b[0] - a[0], b[1] - a[1]);
  }
  return len;
}

export function resamplePolyline(points: readonly Point[], n = 24): Point[] {
  if (!points.length) return [];
  if (points.length === 1) return Array.from({ length: n }, () => points[0] as Point);
  const cum = [0];
  for (let i = 1; i < points.length; i++) {
    const prev = points[i - 1] as Point;
    const cur = points[i] as Point;
    cum.push((cum[i - 1] ?? 0) + Math.hypot(cur[0] - prev[0], cur[1] - prev[1]));
  }
  const total = cum[cum.length - 1] ?? 0;
  if (total <= EPS) return Array.from({ length: n }, () => points[0] as Point);

  const out: Point[] = [points[0] as Point];
  let seg = 0;
  for (let k = 1; k < n - 1; k++) {
    const target = (total * k) / (n - 1);
    while (seg < cum.length - 2 && (cum[seg + 1] ?? 0) < target) seg += 1;
    const start = cum[seg] ?? 0;
    const end = cum[seg + 1] ?? start;
    const span = end - start;
    const t = span <= EPS ? 0 : (target - start) / span;
    const p0 = points[seg] as Point;
    const p1 = points[seg + 1] as Point;
    out.push([p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1])]);
  }
  out.push(points[points.length - 1] as Point);
  return out;
}

export function discreteFrechetDistance(p: readonly Point[], q: readonly Point[]): number {
  const m = p.length;
  const n = q.length;
  if (!m || !n) return Number.POSITIVE_INFINITY;
  const dp = new Float64Array(m * n);
  const dist = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const at = (i: number, j: number) => dp[i * n + j] ?? 0;

  dp[0] = dist(p[0] as Point, q[0] as Point);
  for (let i = 1; i < m; i++) {
    dp[i * n] = Math.max(at(i - 1, 0), dist(p[i] as Point, q[0] as Point));
  }
  for (let j = 1; j < n; j++) {
    dp[j] = Math.max(at(0, j - 1), dist(p[0] as Point, q[j] as Point));
  }
  for (let i = 1; i < m; i++) {
    for (let j = 1; j < n; j++) {
      const prev = Math.min(at(i - 1, j), at(i - 1, j - 1), at(i, j - 1));
      dp[i * n + j] = Math.max(prev, dist(p[i] as Point, q[j] as Point));
    }
  }
  return at(m - 1, n - 1);
}

export function directionCosine(p: readonly Point[], q: readonly Point[]): number {
  if (p.length < 2 || q.length < 2) return 1;
  const p0 = p[0] as Point;
  const p1 = p[p.length - 1] as Point;
  const q0 = q[0] as Point;
  const q1 = q[q.length - 1] as Point;
  const vx1 = p1[0] - p0[0];
  const vy1 = p1[1] - p0[1];
  const vx2 = q1[0] - q0[0];
  const vy2 = q1[1] - q0[1];
  const len1 = Math.hypot(vx1, vy1);
  const len2 = Math.hypot(vx2, vy2);
  if (len1 <= EPS && len2 <= EPS) return 1;
  if (len1 <= EPS || len2 <= EPS) return 0;
  return Math.max(-1, Math.min(1, (vx1 * vx2 + vy1 * vy2) / (len1 * len2)));
}

/**
 * Validate one drawn stroke in the 100x100 canvas frame against the active guide stroke.
 * Rejects off-target placement, wrong length, or reversed direction before advancing the guide.
 */
export function validateGuidedStroke(
  userPoints: readonly Point[],
  referenceSvgPath: string,
): GuidedStrokeResult {
  let refRaw: Point[];
  try {
    refRaw = parseSvgStroke(referenceSvgPath);
  } catch {
    return { valid: true, feedback: "" };
  }
  if (!refRaw.length) return { valid: true, feedback: "" };

  const userLen = pathLength(userPoints);
  if (userLen < 5) {
    return {
      valid: false,
      reason: "too_short",
      feedback: "Stroke too short — trace along the full green guide.",
    };
  }

  const refLen = Math.max(pathLength(refRaw), 1);
  const uSample = resamplePolyline(userPoints, 24);
  const rSample = resamplePolyline(refRaw, 24);

  const frechet = discreteFrechetDistance(uSample, rSample);
  const revFrechet = discreteFrechetDistance([...uSample].reverse(), rSample);
  const cos = directionCosine(uSample, rSample);
  const startDist = Math.hypot(
    (uSample[0]?.[0] ?? 0) - (rSample[0]?.[0] ?? 0),
    (uSample[0]?.[1] ?? 0) - (rSample[0]?.[1] ?? 0),
  );
  const lenRatio = userLen / refLen;

  if (cos < 0.35 && revFrechet <= 25) {
    return {
      valid: false,
      reason: "reversed",
      feedback: "Reversed direction — start at the highlighted dot and follow the green guide.",
    };
  }
  if (startDist > 25) {
    return {
      valid: false,
      reason: "off_target",
      feedback: "Off-target — begin near the highlighted green guide dot.",
    };
  }
  if (frechet > 23 || lenRatio < 0.42 || lenRatio > 2.25) {
    return {
      valid: false,
      reason: "wrong_shape",
      feedback: "Trace closer to the green guide stroke.",
    };
  }
  return { valid: true, feedback: "Good stroke." };
}

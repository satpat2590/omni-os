// Botanical domain palette & weighted Atma Aura color computation (web/DESIGN.md).
import type { SkillTree } from "../api/client";

export interface DomainPalette {
  key: string;
  label: string;
  auraWord: string;
  base: string;
  core: string;
  deep: string;
  rgb: readonly [number, number, number];
  coreRgb: readonly [number, number, number];
}

const KNOWN_DOMAINS: Record<string, DomainPalette> = {
  physical: {
    key: "physical",
    label: "Physical",
    auraWord: "Emerald",
    base: "#34d399",
    core: "#a7f3d0",
    deep: "#065f46",
    rgb: [52, 211, 153],
    coreRgb: [167, 243, 208],
  },
  mental: {
    key: "mental",
    label: "Mental",
    auraWord: "Sapphire",
    base: "#38bdf8",
    core: "#bae6fd",
    deep: "#075985",
    rgb: [56, 189, 248],
    coreRgb: [186, 230, 253],
  },
  social: {
    key: "social",
    label: "Social",
    auraWord: "Amber",
    base: "#fb923c",
    core: "#fed7aa",
    deep: "#9a3412",
    rgb: [251, 146, 60],
    coreRgb: [254, 215, 170],
  },
  financial: {
    key: "financial",
    label: "Financial",
    auraWord: "Gold",
    base: "#facc15",
    core: "#fef08a",
    deep: "#854d0e",
    rgb: [250, 204, 21],
    coreRgb: [254, 240, 138],
  },
  unclassified: {
    key: "unclassified",
    label: "Unclassified",
    auraWord: "Silver",
    base: "#94a3b8",
    core: "#e2e8f0",
    deep: "#334155",
    rgb: [148, 163, 184],
    coreRgb: [226, 232, 240],
  },
};

const EXTRA_PALETTES: Omit<DomainPalette, "key" | "label">[] = [
  {
    auraWord: "Orchid",
    base: "#c084fc",
    core: "#e9d5ff",
    deep: "#581c87",
    rgb: [192, 132, 252],
    coreRgb: [233, 213, 255],
  },
  {
    auraWord: "Rose",
    base: "#fb7185",
    core: "#fecdd3",
    deep: "#881337",
    rgb: [251, 113, 133],
    coreRgb: [254, 205, 211],
  },
  {
    auraWord: "Teal",
    base: "#2dd4bf",
    core: "#99f6e4",
    deep: "#115e59",
    rgb: [45, 212, 191],
    coreRgb: [153, 246, 228],
  },
  {
    auraWord: "Indigo",
    base: "#818cf8",
    core: "#c7d2fe",
    deep: "#312e81",
    rgb: [129, 140, 248],
    coreRgb: [199, 210, 254],
  },
];

function hashSlug(slug: string): number {
  let h = 2166136261;
  for (let i = 0; i < slug.length; i += 1) {
    h ^= slug.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h);
}

export function domainPalette(category: string | null | undefined): DomainPalette {
  const key = (category ?? "unclassified").trim().toLowerCase() || "unclassified";
  const known = KNOWN_DOMAINS[key];
  if (known) return known;
  const fallback = EXTRA_PALETTES[0] as Omit<DomainPalette, "key" | "label">;
  const extra = EXTRA_PALETTES[hashSlug(key) % EXTRA_PALETTES.length] ?? fallback;
  return {
    key,
    label: key.charAt(0).toUpperCase() + key.slice(1),
    ...extra,
  };
}

export interface AuraDomainShare {
  palette: DomainPalette;
  points: number;
  share: number;
}

export interface AtmaAura {
  dormant: boolean;
  label: string;
  primaryColor: string;
  secondaryColor: string;
  tertiaryColor: string;
  gradientCss: string;
  orbCss: string;
  shares: AuraDomainShare[];
  totalPoints: number;
}

/**
 * Compute the living Atma Aura from weighted L1 domain points.
 * Uses multi-stop iridescent gradients rather than naive RGB averaging so a balanced
 * multi-domain Soul Tree glows like an aurora instead of turning muddy.
 */
export function computeAtmaAura(tree: SkillTree | null | undefined): AtmaAura {
  if (!tree) {
    return dormantAura();
  }
  const raw = tree.children
    .filter((child) => (child.category ?? child.name).trim().toLowerCase() !== "errand")
    .map((child) => ({
      palette: domainPalette(child.category ?? child.name),
      points: Math.max(0, Number(child.points) || 0),
    }))
    .filter((entry) => entry.points > 0)
    .sort((a, b) => b.points - a.points);

  const total = raw.reduce((sum, entry) => sum + entry.points, 0);
  if (total <= 0 || raw.length === 0) {
    return dormantAura();
  }

  const shares: AuraDomainShare[] = raw.map((entry) => ({
    palette: entry.palette,
    points: entry.points,
    share: entry.points / total,
  }));

  const primary = shares[0];
  if (!primary) return dormantAura();
  const secondary = shares[1] ?? primary;
  const tertiary = shares[2] ?? secondary;

  const significant = shares.filter((s) => s.share >= 0.18);
  const sig0 = significant[0];
  const sig1 = significant[1];
  let label: string;
  if (significant.length >= 3) {
    label = "Radiant Prism Aura";
  } else if (sig0 && sig1) {
    label = `${sig0.palette.auraWord} & ${sig1.palette.auraWord} Aura`;
  } else {
    label = `${primary.palette.auraWord} Aura`;
  }

  const gradientCss =
    shares.length === 1
      ? `linear-gradient(135deg, ${primary.palette.core}, ${primary.palette.base})`
      : shares.length === 2
        ? `linear-gradient(135deg, ${primary.palette.base} 0%, ${secondary.palette.base} 100%)`
        : `linear-gradient(135deg, ${primary.palette.base} 0%, ${secondary.palette.base} 52%, ${tertiary.palette.base} 100%)`;

  const orbCss = `radial-gradient(circle at 32% 30%, ${primary.palette.core} 0%, ${primary.palette.base} 46%, ${secondary.palette.base} 82%, ${tertiary.palette.deep} 100%)`;

  return {
    dormant: false,
    label,
    primaryColor: primary.palette.base,
    secondaryColor: secondary.palette.base,
    tertiaryColor: tertiary.palette.base,
    gradientCss,
    orbCss,
    shares,
    totalPoints: total,
  };
}

function dormantAura(): AtmaAura {
  return {
    dormant: true,
    label: "Dormant Seed",
    primaryColor: "#64786e",
    secondaryColor: "#334155",
    tertiaryColor: "#1e293b",
    gradientCss: "linear-gradient(135deg, #94a3b8, #475569)",
    orbCss: "radial-gradient(circle at 35% 32%, #cbd5e1 0%, #64748b 55%, #1e293b 100%)",
    shares: [],
    totalPoints: 0,
  };
}

export function recencyTier(
  lastCompletedAt: string | null | undefined,
  nowMs = Date.now(),
): "hot" | "warm" | "calm" | "none" {
  if (!lastCompletedAt) return "none";
  const ts = Date.parse(lastCompletedAt);
  if (Number.isNaN(ts)) return "none";
  const ageDays = (nowMs - ts) / 86_400_000;
  if (ageDays <= 7) return "hot";
  if (ageDays <= 30) return "warm";
  return "calm";
}

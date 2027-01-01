import "./Journey.css";
import { Award, BookOpen, Check, Headphones, MessagesSquare, PenTool, Sparkles, X } from "lucide-react";
import { useId } from "react";
import { formatLevelBadge, type RoadmapStageView, type RoadmapUnitView } from "../lib/roadmap";
import { hashForRoute } from "../lib/router";

function ChapterArt({ pack }: { pack: string }) {
  return (
    <svg aria-hidden="true" className="chapter-art" viewBox="0 0 360 160" preserveAspectRatio="xMaxYMax meet">
      <circle cx="233" cy="73" r="51" fill="currentColor" />
      <g fill="none" stroke="currentColor" strokeWidth="1.5" opacity=".6">
        <circle cx="233" cy="73" r="60" />
        <circle cx="233" cy="73" r="69" strokeDasharray="2 7" />
      </g>
      <path fill="#171f31" opacity=".45" d="M0 155Q73 47 180 103T360 48V160H0Z" />
      {pack === "ja" ? (
        <>
          <path fill="#48455f" d="M31 159L180 42 195 43 343 159Z" />
          <path
            fill="#ffebdc"
            d="M119 90L180 42 195 43 253 88 215 72 220 86 192 65 178 81 175 67 150 87 155 73Z"
          />
          <path fill="#2d3047" d="M187 48L197 100 228 126 180 115 169 142 98 148Z" />
          <g fill="#201f32" transform="translate(274 47)">
            <path d="M35 0V76M13 43H57V88H13Z" stroke="#201f32" strokeWidth="3" />
            {[0, 1, 2].map((n) => (
              <g key={n} transform={`translate(35 ${10 + n * 20}) scale(${0.72 + 0.16 * n})`}>
                <path d="M-39 20Q-15 21 0 0Q15 21 39 20L30 26H-30Z" />
                <path d="M-20 26H20V36H-20Z" />
                <path stroke="currentColor" strokeWidth="5" strokeDasharray="4 5" d="M-15 30H17" />
              </g>
            ))}
          </g>
        </>
      ) : pack === "hi" ? (
        <g fill="#613744">
          <path d="M112 140V89H140V139M126 56Q129 67 139 74Q150 85 140 91H112Q102 84 113 74Q123 66 126 56" />
          <path d="M172 145V86H263V145M217 22C213 43 158 51 181 87H254C274 55 223 42 217 22Z" />
          <path d="M277 140V74H307V140M292 37Q292 49 307 58Q317 68 307 75H277Q267 68 277 58Q289 50 292 37" />
          <path
            stroke="#613744"
            strokeWidth="4"
            d="M217 14V35M292 31V45M126 49V62M164 88H270M106 91H146M270 75H315"
          />
          {[185, 207, 229, 251, 292, 126].map((x) => (
            <path key={x} fill="currentColor" d={`M${x - 6} 118v-12q0-5 6-10q6 5 6 10v12Z`} />
          ))}
        </g>
      ) : null}
      <path fill="#181f2a" d="M0 160Q68 115 138 129T262 125T360 103V160Z" />
      <path fill="#121721" d="M0 160Q100 128 204 150T360 117V160Z" />
      <path
        stroke="currentColor"
        strokeWidth="2"
        fill="none"
        strokeLinecap="round"
        d="M56 53q8-1 12 6q3-7 12-6M83 37q5 0 8 4q3-5 8-4"
      />
    </svg>
  );
}

export function Chapter({ stage, pack, index }: { stage: RoadmapStageView; pack: string; index: number }) {
  return (
    <header className="chapter">
      <ChapterArt pack={pack} />
      <div className="relative space-y-2">
        <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-widest">
          <span>{formatLevelBadge(stage.level)}</span> Chapter {index + 1}
        </div>
        <h2 className="text-2xl font-bold tracking-tight">{stage.title.replace(/^Stage \d+ · /, "")}</h2>
        <p className="text-sm">{stage.summary || stage.units[0]?.summary}</p>
        <div className="flex items-center gap-2 text-xs font-semibold">
          <progress aria-label={stage.title} value={stage.pct} max="100" />
          {stage.pct}%
        </div>
      </div>
    </header>
  );
}

function SymbolForUnit({ unit }: { unit: RoadmapUnitView }) {
  const glyph = unit.items.find(({ item }) => item.kind === "script")?.item.payload.glyph;
  if (glyph) return <strong>{glyph}</strong>;
  const Icon = unit.passageItemIds.length
    ? BookOpen
    : unit.audioItemIds.length
      ? Headphones
      : unit.handwritingItemIds.length
        ? PenTool
        : MessagesSquare;
  return <Icon size={29} />;
}

function PaperFlight({ pack }: { pack: string }) {
  return (
    <svg className="paper-flight" aria-hidden="true" viewBox="0 0 160 124">
      <g fill="none" stroke="currentColor" strokeLinecap="round">
        <path strokeDasharray="3 6" d="M21 108C65 123 108 88 81 84C54 80 62 114 109 82" />
        <path d="M27 43h16m-8-8v16m96 24h10m-5-5v10M52 64h6m-3-3v6" />
        <circle cx="130" cy="22" r="2" />
        <circle cx="23" cy="75" r="3" />
      </g>
      {pack === "hi" ? (
        <g>
          <path d="M99 82Q121 95 131 99L116 105Z" fill="currentColor" />
          <path d="M99 82L56 42 90 11 128 38Z" fill="currentColor" />
          <path d="M90 11L99 82 56 42Z" fill="#e78162" />
          <path d="M90 11L99 82M56 42Q89 24 128 38" stroke="#ffe8c3" fill="none" strokeWidth="2" />
        </g>
      ) : (
        <g>
          <path d="M99 81L40 20 82 45 147 22 113 57 125 61 99 61Z" fill="currentColor" />
          <path d="M99 81L82 45 147 22Z" fill="#ffded0" />
          <path d="M82 45L99 81 84 66 49 72Z" fill="#d47b86" />
          <path d="M99 81L113 57 87 62Z" fill="#b2556c" />
        </g>
      )}
    </svg>
  );
}
const lanes = [50, 26, 50, 74];
export function Stone({
  unit,
  index,
  last,
  pack,
  locale,
  onCheck,
}: {
  unit: RoadmapUnitView;
  index: number;
  last: boolean;
  pack: string;
  locale: string;
  onCheck: () => void;
}) {
  const id = useId();
  const x = lanes[index % 4] ?? 50;
  const end = last ? 50 : (lanes[(index + 1) % 4] ?? 50);
  const bend = end === x ? x + 23 : x + Math.sign(end - x) * 24;
  const current = unit.status === "current";
  const complete = unit.status === "completed";
  const action = complete ? "Practice again" : unit.learnedCount ? "Continue Unit →" : "Start Unit →";
  return (
    <li className="trail-row" data-status={unit.status}>
      {index % 4 === 1 && <PaperFlight pack={pack} />}
      <svg className="trail-link" aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">
        <path d={`M${x} 0 C${bend} 13 ${end} 48 ${end} 100`} vectorEffect="non-scaling-stroke" />
      </svg>
      <button
        className="stone"
        type="button"
        style={{ left: `${x}%` }}
        aria-label={`${unit.title}, ${unit.status}, ${unit.pct}%`}
        aria-current={current ? "step" : undefined}
        popoverTarget={id}
      >
        {current && (
          <span className="callout">
            <Sparkles size={13} />
            {unit.learnedCount ? "Continue" : "Start"}
          </span>
        )}
        <span className="medal" lang={locale}>
          <svg aria-hidden="true" viewBox="0 0 80 80">
            <circle cx="40" cy="40" r="37" />
            <circle cx="40" cy="40" r="37" pathLength="100" strokeDasharray={`${unit.pct} 100`} />
          </svg>
          <SymbolForUnit unit={unit} />
          {complete && (
            <span className="tick">
              <Check size={15} strokeWidth={3} />
            </span>
          )}
        </span>
        <span className="stone-title">{unit.title}</span>
      </button>
      <div id={id} popover="auto" role="dialog" aria-label={unit.title} className="unit-sheet space-y-4">
        <button
          className="float-right rounded-full p-2"
          type="button"
          popoverTarget={id}
          popoverTargetAction="hide"
          aria-label="Close unit"
        >
          <X size={18} />
        </button>
        <div className="bhasa-cap">
          {formatLevelBadge(unit.level)} · {unit.pct}% complete
        </div>
        <h3 className="text-xl font-bold">{unit.title}</h3>
        <p className="text-sm leading-relaxed">{unit.summary}</p>
        <div className="flex flex-wrap gap-2 text-xs font-medium text-[var(--lime)]">
          {!!unit.handwritingItemIds.length && <span>Trace</span>}
          {!!unit.practiceItemIds.length && <span>Recall</span>}
          {!!unit.audioItemIds.length && <span>Listen</span>}
          {!!unit.passageItemIds.length && <span>Story</span>}
        </div>
        <ul className="flex flex-wrap gap-2">
          {unit.items.map(({ item, state, label, sublabel }) => (
            <li key={item.item_id} data-state={state} title={sublabel}>
              <span lang={locale}>{label}</span> <small>{state}</small>
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap gap-2">
          <a
            className="bhasa-btn-primary text-sm"
            href={hashForRoute({ name: "unit", packId: pack, unitId: unit.unitId })}
          >
            {action}
          </a>
          <button className="bhasa-btn-ghost text-sm" type="button" onClick={onCheck}>
            <Award size={15} />
            Skill Check
          </button>
        </div>
      </div>
    </li>
  );
}

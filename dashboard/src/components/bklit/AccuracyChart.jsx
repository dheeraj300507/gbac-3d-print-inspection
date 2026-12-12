import { useMemo } from "react";
import { area, curveStepAfter } from "d3-shape";
import { NotRecorded } from "../kokonutui/surface-card";

/**
 * BKLit UI ground-truth accuracy chart.
 * When `accuracy.has_ground_truth` is false, shows its explicit empty state and
 * never falls back to a synthetic chart.
 */
export function AccuracyChart({ accuracy }) {
  const width = 260;
  const height = 74;
  const padX = 10;
  const padBottom = 18;
  const usableH = height - padBottom - 8;

  const classes = useMemo(
    () => (accuracy?.has_ground_truth && Array.isArray(accuracy.classes) ? accuracy.classes : []),
    [accuracy]
  );

  const bars = useMemo(() => {
    if (classes.length === 0) return [];
    area().curve(curveStepAfter);
    const slotW = (width - padX * 2) / classes.length;
    return classes.map((entry, idx) => {
      const rate = entry.detection_rate;
      const missing = rate === null || rate === undefined;
      const barH = missing ? 0 : Math.max(4, rate * usableH);
      return {
        ...entry,
        missing,
        x: padX + idx * slotW + 4,
        w: Math.max(12, slotW - 8),
        y: height - padBottom - barH,
        h: barH,
      };
    });
  }, [classes, usableH]);

  if (!accuracy) {
    return (
      <div className="flex items-center justify-start py-2">
        <NotRecorded label="Loading ground truth..." />
      </div>
    );
  }

  if (!accuracy.has_ground_truth || bars.length === 0) {
    return (
      <div className="border border-[var(--hairline)] bg-[var(--bg-raised)] px-4 py-3">
        <div className="font-structure text-[13px] font-medium text-[var(--text-primary)]">
          No ground truth recorded yet
        </div>
        <p className="font-mono-duty mt-1 text-[11px] leading-[16px] text-[var(--text-secondary)]">
          {accuracy.runs_with_ground_truth} / {accuracy.runs_total} run(s) declare ground_truth.json. Detection accuracy is uncomputed.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="font-mono-duty flex items-center justify-between text-[11px] text-[var(--text-secondary)]">
        <span className="uppercase tracking-[0.06em]">
          Detection Rate ({accuracy.runs_with_ground_truth} run(s))
        </span>
        <span>0%–100%</span>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-[74px] w-full border border-[var(--hairline)] bg-[var(--bg-raised)] p-1"
        role="img"
        aria-label="Ground truth detection accuracy by defect class"
      >
        <line
          x1={padX}
          x2={width - padX}
          y1={height - padBottom}
          y2={height - padBottom}
          stroke="rgba(255,255,255,0.12)"
          strokeWidth="1"
        />

        {bars.map((bar) => (
          <g key={bar.defect_class}>
            {bar.missing ? (
              <line
                x1={bar.x}
                x2={bar.x + bar.w}
                y1={height - padBottom - 2}
                y2={height - padBottom - 2}
                stroke="#8a8580"
                strokeDasharray="2 2"
                strokeWidth="2"
              />
            ) : (
              <rect
                x={bar.x}
                y={bar.y}
                width={bar.w}
                height={bar.h}
                fill="#7fd18c"
              >
                <title>
                  {`${bar.defect_class}: ${(bar.detection_rate * 100).toFixed(1)}% (${bar.runs_count} run(s), avg ${bar.avg_latency_ms ?? "Not recorded"} ms)`}
                </title>
              </rect>
            )}
            <text
              x={bar.x + bar.w / 2}
              y={height - 4}
              textAnchor="middle"
              className="font-mono-duty fill-[#9a9186] text-[8px]"
            >
              {bar.defect_class.replace("_extrusion", "_ext")}
            </text>
          </g>
        ))}
      </svg>

      <div className="divide-y divide-[var(--hairline)] border border-[var(--hairline)] bg-[var(--bg-raised)]">
        {classes.map((entry) => {
          const hasRate =
            entry.detection_rate !== null && entry.detection_rate !== undefined;
          const pct = hasRate ? `${(entry.detection_rate * 100).toFixed(1)}%` : "Not recorded";
          const rateColor = !hasRate
            ? "text-[var(--verdict-inconclusive)]"
            : entry.detection_rate >= 0.8
            ? "text-[var(--verdict-better)]"
            : "text-[var(--verdict-worse)]";
          const latText =
            entry.avg_latency_ms !== null && entry.avg_latency_ms !== undefined
              ? `${entry.avg_latency_ms} ms`
              : "Not recorded";
          return (
            <div
              key={entry.defect_class}
              className="font-mono-duty flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[11px]"
            >
              <span className="text-[var(--text-primary)]">{entry.defect_class}</span>
              <div className="flex flex-wrap items-center gap-3 text-[var(--text-secondary)]">
                <span className={rateColor}>{pct}</span>
                <span>
                  {entry.detected_count}/{entry.seeded_count} layers
                </span>
                <span>{entry.runs_count} run(s)</span>
                <span>avg {latText}</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

import { Target } from "lucide-react";
import { useMemo } from "react";

/**
 * Ground-truth accuracy bar chart backed by `/api/accuracy`.
 * When `accuracy.has_ground_truth` is false, shows its explicit empty state and
 * never falls back to synthetic figures.
 */
export function AccuracyChart({ accuracy }) {
  const width = 420;
  const height = 84;
  const padX = 14;
  const padBottom = 20;
  const usableH = height - padBottom - 8;

  const classes = useMemo(
    () =>
      accuracy?.has_ground_truth && Array.isArray(accuracy.classes)
        ? accuracy.classes
        : [],
    [accuracy]
  );

  const bars = useMemo(() => {
    if (classes.length === 0) return [];
    const slotW = (width - padX * 2) / classes.length;
    return classes.map((entry, idx) => {
      const rate = entry.detection_rate;
      const missing = rate === null || rate === undefined;
      const barH = missing ? 0 : Math.max(4, rate * usableH);
      return {
        ...entry,
        missing,
        x: padX + idx * slotW + 6,
        w: Math.max(16, slotW - 12),
        y: height - padBottom - barH,
        h: barH,
      };
    });
  }, [classes, usableH]);

  return (
    <section
      aria-labelledby="ground-truth-accuracy-heading"
      className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 sm:p-5"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Target aria-hidden="true" className="h-4 w-4 text-emerald-400" />
          <h2
            id="ground-truth-accuracy-heading"
            className="text-[15px] font-semibold tracking-tight text-[var(--text-primary)] [text-wrap:balance]"
          >
            Ground-Truth Detection Accuracy
          </h2>
        </div>

        {accuracy && (
          <span className="font-mono-tabular text-[11.5px] text-[var(--text-secondary)]">
            {accuracy.runs_with_ground_truth} / {accuracy.runs_total} run(s) declare{" "}
            <code translate="no">ground_truth.json</code>
          </span>
        )}
      </div>

      {!accuracy ? (
        <div className="font-mono-tabular rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-4 py-3 text-[12px] text-[var(--text-muted)]">
          Loading ground truth…
        </div>
      ) : !accuracy.has_ground_truth || bars.length === 0 ? (
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-4 py-3">
          <div className="text-[13px] font-medium text-[var(--text-primary)]">
            No ground truth recorded yet
          </div>
          <p className="font-mono-tabular mt-1 text-[11.5px] text-[var(--text-secondary)]">
            {accuracy.runs_with_ground_truth} / {accuracy.runs_total} run(s) declare{" "}
            <code translate="no">ground_truth.json</code>. Detection accuracy is uncomputed.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-terminal)] p-2 lg:col-span-5">
            <svg
              viewBox={`0 0 ${width} ${height}`}
              className="h-[88px] w-full"
              role="img"
              aria-label="Ground truth detection accuracy by defect class"
            >
              <line
                x1={padX}
                x2={width - padX}
                y1={height - padBottom}
                y2={height - padBottom}
                stroke="rgba(148,163,184,0.2)"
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
                      stroke="#6b7280"
                      strokeDasharray="2 2"
                      strokeWidth="2"
                    />
                  ) : (
                    <rect
                      x={bar.x}
                      y={bar.y}
                      width={bar.w}
                      height={bar.h}
                      rx="3"
                      fill="#34d399"
                    >
                      <title>
                        {`${bar.defect_class}: ${(bar.detection_rate * 100).toFixed(1)}% (${bar.runs_count} run(s), avg ${bar.avg_latency_ms ?? "Not recorded"} ms)`}
                      </title>
                    </rect>
                  )}
                  <text
                    x={bar.x + bar.w / 2}
                    y={height - 5}
                    textAnchor="middle"
                    className="font-mono-tabular fill-[#9ca3af] text-[9px]"
                  >
                    {bar.defect_class.replace("_extrusion", "_ext")}
                  </text>
                </g>
              ))}
            </svg>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:col-span-7">
            {classes.map((entry) => {
              const hasRate =
                entry.detection_rate !== null && entry.detection_rate !== undefined;
              const pct = hasRate
                ? `${(entry.detection_rate * 100).toFixed(1)}%`
                : "Not recorded";
              const rateColor = !hasRate
                ? "text-[var(--text-muted)]"
                : entry.detection_rate >= 0.8
                  ? "text-emerald-400"
                  : "text-rose-400";
              const latText =
                entry.avg_latency_ms !== null && entry.avg_latency_ms !== undefined
                  ? `${Math.round(entry.avg_latency_ms)} ms`
                  : "Not recorded";

              return (
                <div
                  key={entry.defect_class}
                  className="font-mono-tabular flex items-center justify-between gap-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3.5 py-2 text-[12px]"
                >
                  <div className="min-w-0">
                    <div translate="no" className="truncate font-medium text-[var(--text-primary)]">
                      {entry.defect_class}
                    </div>
                    <div className="text-[11px] text-[var(--text-muted)]">
                      {entry.detected_count}/{entry.seeded_count} layers · {entry.runs_count} run(s)
                    </div>
                  </div>
                  <div className="text-right">
                    <div className={`text-[15px] font-semibold ${rateColor}`}>{pct}</div>
                    <div className="text-[10.5px] text-[var(--text-muted)]">avg {latText}</div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}

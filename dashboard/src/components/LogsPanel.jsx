import { Terminal } from "lucide-react";
import { formatTimeOnly } from "../lib/format";
import { cn } from "../lib/utils";

const TAG_COLORS = {
  INFO: "text-sky-400",
  SYS: "text-slate-300",
  CAM: "text-cyan-300",
  VLM: "text-emerald-400",
  GATE: "text-teal-300",
  GUARD: "text-amber-300",
  LLM: "text-violet-400",
  VAL: "text-indigo-300",
  CMD: "text-amber-400",
  VER: "text-emerald-300",
  WARN: "text-rose-400",
};

export function LogsPanel({ logs, activeLayerNum, autoPoll }) {
  const entries = Array.isArray(logs) ? logs : [];

  return (
    <section
      aria-labelledby="simplified-logs-heading"
      className="flex flex-1 flex-col rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 sm:p-5"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Terminal aria-hidden="true" className="h-4 w-4 text-sky-400" />
          <h2
            id="simplified-logs-heading"
            className="text-[16px] font-semibold tracking-tight text-[var(--text-primary)] [text-wrap:balance]"
          >
            Simplified Logs
          </h2>
        </div>

        <span
          translate="no"
          className="font-mono-tabular rounded-full border border-[var(--border-strong)] bg-[var(--bg-card)] px-2.5 py-0.5 text-[10.5px] font-medium tracking-wider text-emerald-300"
        >
          {autoPoll ? "LIVE AUDIT STREAM" : `${entries.length} AUDIT EVENTS`}
        </span>
      </div>

      <div
        tabIndex={0}
        role="region"
        aria-label="Chronological GBAC audit logs"
        className="gbac-scroller font-mono-tabular flex-1 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-terminal)] p-3 text-[12px] leading-relaxed max-h-[260px] min-h-[190px]"
      >
        {entries.length === 0 ? (
          <div className="text-[var(--text-muted)]">
            No audit log entries recorded for this run.
          </div>
        ) : (
          <div className="space-y-1">
            {entries.map((entry, idx) => {
              const isSelectedLayer =
                activeLayerNum !== null &&
                activeLayerNum !== undefined &&
                entry.layer === activeLayerNum;
              const tagColor = TAG_COLORS[entry.tag] ?? "text-slate-300";

              return (
                <div
                  key={`${entry.ts ?? "t"}-${entry.event}-${idx}`}
                  className={cn(
                    "rounded px-1.5 py-0.5 [overflow-wrap:anywhere]",
                    isSelectedLayer ? "bg-sky-500/10" : "hover:bg-white/[0.03]"
                  )}
                >
                  <span translate="no" className="text-[var(--text-muted)]">
                    [{formatTimeOnly(entry.ts)}]
                  </span>{" "}
                  <span translate="no" className={cn("font-semibold", tagColor)}>
                    [{entry.tag ?? "SYS"}]
                  </span>{" "}
                  <span className="text-slate-200">{entry.message}</span>
                </div>
              );
            })}
            <div aria-hidden="true" className="pt-1 text-emerald-400">
              &gt;
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

import { Terminal } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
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

export function LogsPanel({ logs, activeLayerNum, followLatest = true }) {
  const entries = useMemo(() => (Array.isArray(logs) ? logs : []), [logs]);
  const [layerOnly, setLayerOnly] = useState(false);
  const scrollerRef = useRef(null);
  const firstActiveRowRef = useRef(null);
  const userScrolledUpRef = useRef(false);
  const prevFollowLatestRef = useRef(followLatest);
  const programmaticScrollRef = useRef(false);
  const programmaticRafRef = useRef(null);

  useEffect(() => {
    return () => {
      if (programmaticRafRef.current !== null) {
        cancelAnimationFrame(programmaticRafRef.current);
      }
    };
  }, []);

  const visibleEntries = useMemo(() => {
    if (!layerOnly || activeLayerNum === null || activeLayerNum === undefined) {
      return entries;
    }
    return entries.filter((entry) => entry.layer === activeLayerNum);
  }, [entries, layerOnly, activeLayerNum]);

  const handleScroll = () => {
    if (programmaticScrollRef.current) return;
    const el = scrollerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    userScrolledUpRef.current = distanceFromBottom > 28;
  };

  useEffect(() => {
    const scroller = scrollerRef.current;
    const followJustEnabled = followLatest && !prevFollowLatestRef.current;
    prevFollowLatestRef.current = followLatest;

    if (followJustEnabled) {
      userScrolledUpRef.current = false;
    }

    if (!scroller) return;

    const scrollProgrammatically = (targetTop) => {
      const maxTop = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
      const clamped = Math.max(0, Math.min(targetTop, maxTop));
      if (Math.abs(scroller.scrollTop - clamped) < 1) {
        return;
      }
      programmaticScrollRef.current = true;
      if (programmaticRafRef.current !== null) {
        cancelAnimationFrame(programmaticRafRef.current);
      }
      scroller.scrollTop = clamped;
      programmaticRafRef.current = requestAnimationFrame(() => {
        programmaticRafRef.current = null;
        programmaticScrollRef.current = false;
      });
    };

    if (followLatest && !layerOnly) {
      if (!userScrolledUpRef.current) {
        scrollProgrammatically(scroller.scrollHeight);
      }
      return;
    }

    if (!layerOnly && firstActiveRowRef.current) {
      const targetTop = Math.max(0, firstActiveRowRef.current.offsetTop - scroller.offsetTop - 16);
      scrollProgrammatically(targetTop);
    } else if (layerOnly) {
      scrollProgrammatically(0);
    }
  }, [activeLayerNum, visibleEntries.length, layerOnly, followLatest]);

  let assignedActiveRef = false;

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

        <div
          role="group"
          aria-label="Filter logs by layer"
          className="inline-flex rounded-md border border-[var(--border-strong)] bg-[var(--bg-card)] p-0.5 text-[11px]"
        >
          <button
            type="button"
            aria-pressed={!layerOnly}
            onClick={() => {
              userScrolledUpRef.current = false;
              setLayerOnly(false);
            }}
            className={cn(
              "font-mono-tabular cursor-pointer rounded px-2 py-0.5 transition-colors",
              !layerOnly
                ? "bg-[#1f1f24] font-medium text-[var(--text-primary)]"
                : "text-[var(--text-muted)] hover:text-[var(--text-secondary)]"
            )}
          >
            All
          </button>
          <button
            type="button"
            aria-pressed={layerOnly}
            disabled={activeLayerNum === null || activeLayerNum === undefined}
            onClick={() => setLayerOnly(true)}
            className={cn(
              "font-mono-tabular cursor-pointer rounded px-2 py-0.5 transition-colors disabled:cursor-not-allowed disabled:opacity-40",
              layerOnly
                ? "bg-sky-500/20 font-medium text-sky-300"
                : "text-[var(--text-muted)] hover:text-[var(--text-secondary)]"
            )}
          >
            {activeLayerNum !== null && activeLayerNum !== undefined
              ? `L${activeLayerNum}`
              : "Layer"}
          </button>
        </div>
      </div>

      <div
        ref={scrollerRef}
        onScroll={handleScroll}
        tabIndex={0}
        role="region"
        aria-label="Chronological GBAC audit logs"
        className="gbac-scroller font-mono-tabular relative flex-1 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-terminal)] p-3 text-[12px] leading-relaxed max-h-[260px] min-h-[190px]"
      >
        {visibleEntries.length === 0 ? (
          <div className="text-[var(--text-muted)]">
            {layerOnly
              ? `No audit log entries recorded for layer ${activeLayerNum}.`
              : "No audit log entries recorded for this run."}
          </div>
        ) : (
          <div className="space-y-1">
            {visibleEntries.map((entry, idx) => {
              const isSelectedLayer =
                activeLayerNum !== null &&
                activeLayerNum !== undefined &&
                entry.layer === activeLayerNum;
              const attachRef = isSelectedLayer && !assignedActiveRef;
              if (attachRef) assignedActiveRef = true;
              const tagColor = TAG_COLORS[entry.tag] ?? "text-slate-300";

              return (
                <div
                  key={`${entry.ts ?? "t"}-${entry.event}-${idx}`}
                  ref={attachRef ? firstActiveRowRef : null}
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

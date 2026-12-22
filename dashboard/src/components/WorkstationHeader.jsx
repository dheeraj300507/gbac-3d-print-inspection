import { formatFixed1 } from "../lib/format";
import { cn } from "../lib/utils";

function statusPillClasses(outcome) {
  if (outcome === "completed") {
    return "border-emerald-500/35 bg-emerald-500/12 text-emerald-300";
  }
  if (outcome === "safety_flag" || outcome === "human_flagged" || outcome === "corrupt") {
    return "border-rose-500/40 bg-rose-500/15 text-rose-300";
  }
  return "border-amber-500/35 bg-amber-500/12 text-amber-300";
}

export function WorkstationHeader({
  run,
  runtime,
  runsList,
  activeLayer,
  layers,
  onSelectRun,
  onSelectLayer,
  followLatest = true,
  onFollowLatest,
  showLayerProgress = true,
}) {
  const activeMode = run?.mode ?? runtime?.mode ?? null;
  const outcome = run?.final_outcome ?? null;
  const printer = activeLayer?.printer_state ?? null;

  const activeIdx = layers.findIndex((l) => l.layer === activeLayer?.layer);
  const inspectedCount = layers.length;
  const totalLayers =
    typeof printer?.total_layer === "number" && printer.total_layer > 0
      ? printer.total_layer
      : null;

  let scrubPct = 0;
  if (activeLayer) {
    if (totalLayers !== null) {
      scrubPct = Math.max(
        0,
        Math.min(100, Math.round((activeLayer.layer / totalLayers) * 100))
      );
    } else if (inspectedCount > 0 && activeIdx >= 0) {
      scrubPct = Math.round(((activeIdx + 1) / inspectedCount) * 100);
    }
  }

  const layerLabel = activeLayer
    ? totalLayers !== null
      ? `Layer ${activeLayer.layer}/${totalLayers} (${scrubPct}%)`
      : `Layer ${activeLayer.layer} · ${activeIdx + 1}/${inspectedCount} inspected`
    : "No layer selected";

  const plannerTag = run
    ? `planner: ${run.planner_source ?? "not recorded"}`
    : runtime
      ? runtime.planner_url_configured
        ? "planner: remote"
        : "planner: canned"
      : "planner: not recorded";

  return (
    <header className="border-b border-[var(--border-subtle)] bg-[var(--bg-panel)]">
      <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3 px-4 py-3 xl:px-6">
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <h1 className="text-[17px] font-semibold tracking-tight text-[var(--text-primary)] [text-wrap:balance] sm:text-[18px]">
            <span translate="no">GBAC</span> Workstation
          </h1>

          <span
            translate="no"
            className="font-mono-tabular rounded-full border border-amber-500/35 bg-amber-500/12 px-2.5 py-0.5 text-[11px] font-medium text-amber-300"
          >
            mode: {activeMode ?? "unknown"}
          </span>

          <span
            translate="no"
            className={cn(
              "font-mono-tabular inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
              statusPillClasses(outcome)
            )}
          >
            <span
              aria-hidden="true"
              className="h-1.5 w-1.5 rounded-full bg-current"
            />
            status: {outcome ?? "idle"}
          </span>

          <span
            translate="no"
            className="font-mono-tabular hidden rounded-full border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-0.5 text-[11px] text-[var(--text-secondary)] sm:inline-flex"
          >
            {plannerTag}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-3 sm:gap-4">
          {runsList.length > 0 && (() => {
            const isAuditCorrupt = (entry) =>
              Boolean(
                entry?.audit_truncated ||
                  (typeof entry?.corrupt_lines === "number" && entry.corrupt_lines > 0) ||
                  entry?.final_outcome === "corrupt"
              );
            const selectedEntry = runsList.find((entry) => entry.run_id === run?.run_id) ?? null;
            const selectedHasAuditWarning =
              Boolean(run?.audit_truncated) || isAuditCorrupt(selectedEntry);

            return (
              <div className="flex items-center gap-2">
                <label htmlFor="gbac-run-select" className="sr-only">
                  Select recorded run
                </label>
                <select
                  id="gbac-run-select"
                  value={run?.run_id ?? ""}
                  onChange={(e) => onSelectRun(e.target.value)}
                  translate="no"
                  className={cn(
                    "font-mono-tabular max-w-[260px] cursor-pointer truncate rounded-md border px-2.5 py-1.5 text-[12px] transition-colors",
                    selectedHasAuditWarning
                      ? "border-amber-500/40 bg-amber-500/12 text-amber-200 hover:border-amber-400/70"
                      : "border-[var(--border-strong)] bg-[var(--bg-card)] text-[var(--text-primary)] hover:border-sky-400/60"
                  )}
                >
                  {runsList.map((entry) => {
                    const auditWarning = isAuditCorrupt(entry);
                    const corruptCount =
                      typeof entry.corrupt_lines === "number" && entry.corrupt_lines > 0
                        ? entry.corrupt_lines
                        : null;
                    const frameTag = entry.frames_recorded ? "frames" : "no frames";
                    const warningTag = auditWarning
                      ? corruptCount !== null
                        ? ` · ⚠ ${corruptCount} corrupt`
                        : " · ⚠ corrupt audit"
                      : "";

                    return (
                      <option
                        key={entry.run_id}
                        value={entry.run_id}
                        className={auditWarning ? "bg-amber-950 text-amber-200" : undefined}
                        title={
                          auditWarning
                            ? `Truncated/corrupt audit.jsonl (${corruptCount ?? "unknown"} line(s) skipped)`
                            : undefined
                        }
                      >
                        {auditWarning ? "⚠ " : ""}
                        {entry.run_id} ({frameTag}
                        {warningTag})
                      </option>
                    );
                  })}
                </select>
              </div>
            );
          })()}

          {showLayerProgress && activeLayer && (
            <div className="flex min-w-[180px] flex-col gap-1.5">
              <div className="flex items-center justify-between gap-2">
                <label
                  htmlFor="gbac-layer-progress-range"
                  className="font-mono-tabular text-[12px] font-medium text-[var(--text-primary)]"
                >
                  {layerLabel}
                </label>
                {!followLatest && onFollowLatest && (
                  <button
                    type="button"
                    onClick={onFollowLatest}
                    className="font-mono-tabular cursor-pointer rounded border border-sky-400/45 bg-sky-500/12 px-1.5 py-0.5 text-[10px] font-medium text-sky-300 transition-colors hover:bg-sky-500/20"
                  >
                    Follow latest
                  </button>
                )}
                {followLatest && typeof printer?.sd_progress === "number" && (
                  <span className="font-mono-tabular text-[10.5px] text-[var(--text-muted)]">
                    SD {formatFixed1(printer.sd_progress * 100)}%
                  </span>
                )}
              </div>

              <div className="relative flex h-4 w-full items-center rounded-full focus-within:ring-2 focus-within:ring-sky-400 focus-within:ring-offset-2 focus-within:ring-offset-[var(--bg-panel)]">
                <div
                  aria-hidden="true"
                  className="h-1.5 w-full overflow-hidden rounded-full bg-[#1f1f24]"
                >
                  <div
                    className="h-full rounded-full bg-sky-400 transition-[width] duration-200"
                    style={{ width: `${scrubPct}%` }}
                  />
                </div>
                {inspectedCount > 1 && (
                  <>
                    <span
                      aria-hidden="true"
                      className="pointer-events-none absolute h-3 w-3 -translate-x-1/2 rounded-full border border-slate-950 bg-sky-300"
                      style={{ left: `${scrubPct}%` }}
                    />
                    <input
                      id="gbac-layer-progress-range"
                      type="range"
                      min={0}
                      max={inspectedCount - 1}
                      step={1}
                      value={activeIdx >= 0 ? activeIdx : 0}
                      aria-label="Scrub inspected layers"
                      aria-valuetext={layerLabel}
                      onChange={(e) => {
                        const next = layers[Number(e.target.value)];
                        if (next) onSelectLayer(next.layer);
                      }}
                      className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                    />
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}

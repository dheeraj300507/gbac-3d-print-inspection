import {
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  FileSearch,
  Sparkles,
  Eye,
} from "lucide-react";
import { cn } from "../lib/utils";

function formatRecommendation(decision, plan, verifier) {
  if (verifier?.verdict && verifier.verdict !== "better") {
    return `ROLLBACK & HUMAN REVIEW (${verifier.verdict})`;
  }
  const next = decision?.next ?? plan?.decision ?? null;
  if (next === "resume") return "CONTINUE PRINT";
  if (next === "plan") return "APPLY BOUNDED FIX";
  if (next === "wait") return "OBSERVE NEXT CHECKPOINT";
  if (next === "escalate_human" || next === "human_flag") return "ESCALATE TO HUMAN";
  if (next === "cancel" || next === "stop") return "HALT & CANCEL PRINT";
  if (next) return String(next).replace(/_/g, " ").toUpperCase();
  return "NOT RECORDED";
}

export function LayerDetailsPanel({
  run,
  layers,
  activeLayer,
  onSelectLayer,
  reportHref,
  onOpenReportPage,
}) {
  const vision = activeLayer?.vision ?? null;
  const gate = activeLayer?.gate ?? null;
  const guard = activeLayer?.guard ?? null;
  const plan = activeLayer?.plan ?? null;
  const execution = activeLayer?.execution ?? null;
  const verifier = activeLayer?.verifier ?? null;
  const decision = activeLayer?.decision ?? null;
  const frame = activeLayer?.frame ?? null;

  const activeIdx = layers.findIndex((l) => l.layer === activeLayer?.layer);
  const canPrev = activeIdx > 0;
  const canNext = activeIdx >= 0 && activeIdx < layers.length - 1;

  const hasDefect = vision?.defect_class && vision.defect_class !== "clean";

  const sentCommands =
    execution?.sent?.length > 0
      ? execution.sent
      : activeLayer?.command_sent?.length > 0
        ? activeLayer.command_sent
        : [];
  const withheldCommands = execution?.withheld_commands ?? [];

  const totalLayers =
    activeLayer?.printer_state?.total_layer ??
    (layers.length > 0 ? layers[layers.length - 1].layer : null);

  return (
    <section
      aria-labelledby="layer-details-heading"
      className="flex h-full flex-col rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 sm:p-5"
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <FileSearch
            aria-hidden="true"
            className="h-5 w-5 text-sky-400"
          />
          <h2
            id="layer-details-heading"
            className="text-[16px] font-semibold tracking-tight text-[var(--text-primary)] [text-wrap:balance]"
          >
            Previous Layer Details
          </h2>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={!canPrev}
            aria-label="Previous inspected layer"
            onClick={() => canPrev && onSelectLayer(layers[activeIdx - 1].layer)}
            className="inline-flex h-7 w-7 cursor-pointer items-center justify-center rounded-md border border-[var(--border-strong)] bg-[var(--bg-card)] text-[var(--text-secondary)] transition-colors hover:border-sky-400/60 hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
          </button>
          <span className="font-mono-tabular px-2 text-[12px] text-[var(--text-secondary)]">
            L{activeLayer.layer}
          </span>
          <button
            type="button"
            disabled={!canNext}
            aria-label="Next inspected layer"
            onClick={() => canNext && onSelectLayer(layers[activeIdx + 1].layer)}
            className="inline-flex h-7 w-7 cursor-pointer items-center justify-center rounded-md border border-[var(--border-strong)] bg-[var(--bg-card)] text-[var(--text-secondary)] transition-colors hover:border-sky-400/60 hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      </div>

      <div className="grid flex-1 grid-cols-1 gap-4 md:grid-cols-12">
        {/* Left Sub-column: Camera Frame (clean, no overlays) + Metadata + Commands */}
        <div className="flex min-w-0 flex-col gap-4 md:col-span-5">
          <div className="overflow-hidden rounded-lg border border-[var(--border-strong)] bg-[var(--bg-terminal)]">
            <div className="aspect-[4/3] w-full">
              {frame?.available && frame.url ? (
                <img
                  src={frame.url}
                  width={960}
                  height={720}
                  alt={`Top-down inspection capture for layer ${activeLayer.layer}`}
                  className="h-full w-full object-contain"
                />
              ) : (
                <div className="flex h-full w-full flex-col items-center justify-center gap-1 p-4 text-center">
                  <span className="font-mono-tabular text-[12px] font-medium text-[var(--text-secondary)]">
                    Frame not recorded
                  </span>
                  <span className="text-[11px] text-[var(--text-muted)]">
                    No PNG stored for layer {activeLayer.layer}
                  </span>
                </div>
              )}
            </div>
          </div>

          <dl className="space-y-2 text-[13px]">
            <div className="flex items-baseline justify-between gap-2">
              <dt className="text-[var(--text-secondary)]">Layer No:</dt>
              <dd className="font-mono-tabular font-semibold text-[var(--text-primary)]">
                {activeLayer.layer}
                {totalLayers && totalLayers !== activeLayer.layer
                  ? ` / ${totalLayers}`
                  : ""}{" "}
                <span className="font-normal text-[var(--text-muted)]">
                  ({activeIdx + 1} of {layers.length} inspected)
                </span>
              </dd>
            </div>

            <div className="flex items-baseline justify-between gap-2">
              <dt className="shrink-0 text-[var(--text-secondary)]">Run ID:</dt>
              <dd
                translate="no"
                title={run.run_id}
                className="font-mono-tabular min-w-0 truncate text-right text-[12px] text-[var(--text-primary)]"
              >
                {run.run_id}
              </dd>
            </div>

            <div className="flex items-baseline justify-between gap-2">
              <dt className="shrink-0 text-[var(--text-secondary)]">
                Defects Detected:
              </dt>
              <dd
                className={cn(
                  "font-mono-tabular text-right font-medium",
                  hasDefect ? "text-rose-300" : "text-emerald-300"
                )}
              >
                {vision
                  ? hasDefect
                    ? `${vision.defect_class} (${vision.severity ?? "unknown"})`
                    : "0 detected (PASS)"
                  : "Not recorded"}
              </dd>
            </div>

            <div className="pt-1">
              <dt className="mb-1 text-[var(--text-secondary)]">Summary:</dt>
              <dd className="text-[12.5px] leading-relaxed text-[var(--text-primary)] [overflow-wrap:anywhere]">
                {vision?.summary ?? "No vision summary recorded for this layer."}
              </dd>
            </div>
          </dl>

          <div className="mt-auto">
            <div className="mb-1.5 text-[12.5px] font-medium text-[var(--text-secondary)]">
              Commands Executed:
            </div>
            <div
              translate="no"
              className="font-mono-tabular rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-terminal)] px-3 py-2.5 text-[12px] leading-relaxed text-slate-300"
            >
              {sentCommands.length > 0 ? (
                sentCommands.map((cmd, idx) => (
                  <div key={`${cmd}-${idx}`} className="text-amber-300">
                    {cmd};
                  </div>
                ))
              ) : withheldCommands.length > 0 ? (
                withheldCommands.map((cmd, idx) => (
                  <div key={`${cmd}-${idx}`} className="text-sky-300">
                    [DRYRUN WITHHELD] {cmd};
                  </div>
                ))
              ) : (
                <div className="text-[var(--text-muted)]">
                  No corrective commands sent on layer {activeLayer.layer}.
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Right Sub-column: VLM Model Report + LLM / Planner Report + CTA */}
        <div className="flex min-w-0 flex-col gap-3.5 md:col-span-7">
          {/* VLM Model Report Card */}
          <article className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Eye aria-hidden="true" className="h-4 w-4 text-sky-400" />
                <h3 className="text-[14px] font-semibold text-[var(--text-primary)]">
                  VLM Model Report
                </h3>
              </div>
              <span
                translate="no"
                className="font-mono-tabular max-w-[240px] truncate rounded-full border border-[var(--border-strong)] bg-[var(--bg-panel)] px-2.5 py-0.5 text-[11px] text-[var(--text-secondary)]"
                title={vision?.model ?? "Not recorded"}
              >
                {vision?.model ?? "Not recorded"}
              </span>
            </div>

            {vision ? (
              <ul className="space-y-2 text-[12.5px] text-[var(--text-secondary)]">
                <li>
                  <span className="font-medium text-[var(--text-primary)]">
                    • Primary Class:
                  </span>{" "}
                  <span translate="no" className="font-mono-tabular">
                    {vision.defect_class ?? "unassessable"}
                  </span>{" "}
                  ({vision.severity ?? "unknown"} severity,{" "}
                  {vision.confidence ?? "unknown"} confidence)
                </li>
                <li>
                  <span className="font-medium text-[var(--text-primary)]">
                    • Surface Assessable:
                  </span>{" "}
                  {vision.assessable === true
                    ? "Yes — top surface clearly visible"
                    : vision.assessable === false
                      ? "No — blocked, blurred, or unassessable"
                      : "Not recorded"}
                </li>
                <li>
                  <span className="font-medium text-[var(--text-primary)]">
                    • Region & Location:
                  </span>{" "}
                  <span translate="no" className="font-mono-tabular">
                    {vision.region ?? "unknown"}
                  </span>
                  {vision.location ? ` — ${vision.location}` : ""}
                </li>
                {vision.evidence?.length > 0 && (
                  <li>
                    <span className="font-medium text-[var(--text-primary)]">
                      • Key Evidence:
                    </span>{" "}
                    {vision.evidence.slice(0, 2).join(" ")}
                  </li>
                )}
                <li className="flex flex-wrap items-center gap-2 pt-0.5">
                  <span className="font-medium text-[var(--text-primary)]">
                    • Inspection Verdict:
                  </span>
                  <span
                    translate="no"
                    className={cn(
                      "font-mono-tabular inline-flex items-center rounded border px-2 py-0.5 text-[11px] font-semibold",
                      vision.defect_class === "clean"
                        ? "border-emerald-500/35 bg-emerald-500/15 text-emerald-300"
                        : vision.parse_ok
                          ? "border-rose-500/35 bg-rose-500/15 text-rose-300"
                          : "border-amber-500/35 bg-amber-500/15 text-amber-300"
                    )}
                  >
                    {vision.defect_class === "clean"
                      ? "PASSED"
                      : gate?.route
                        ? String(gate.route).toUpperCase()
                        : "FLAGGED"}
                  </span>
                </li>
              </ul>
            ) : (
              <p className="text-[12.5px] text-[var(--text-muted)]">
                No VLM report recorded for layer {activeLayer.layer}.
              </p>
            )}
          </article>

          {/* LLM / Planner & Supervisor Report Card */}
          <article className="flex flex-1 flex-col rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Sparkles
                  aria-hidden="true"
                  className="h-4 w-4 text-violet-400"
                />
                <h3 className="text-[14px] font-semibold text-[var(--text-primary)]">
                  LLM / Supervisor Report
                </h3>
              </div>
              <span
                translate="no"
                className="font-mono-tabular max-w-[240px] truncate rounded-full border border-[var(--border-strong)] bg-[var(--bg-panel)] px-2.5 py-0.5 text-[11px] text-[var(--text-secondary)]"
                title={plan?.model ?? run.planner_model ?? "code_rule"}
              >
                {plan?.model ?? run.planner_model ?? "code_rule"}
              </span>
            </div>

            <div className="space-y-2.5 text-[12.5px] leading-relaxed text-[var(--text-secondary)]">
              <p>
                {plan?.rationale
                  ? plan.rationale
                  : decision?.reason
                    ? `Layer ${activeLayer.layer} evaluated: ${decision.reason}.`
                    : `Layer ${activeLayer.layer} completed checkpoint inspection.`}
              </p>

              {guard && (
                <p className="font-mono-tabular text-[12px] text-slate-300">
                  <span className="text-[var(--text-muted)]">Guard:</span>{" "}
                  {guard.event === "guard_passed" ? "Passed" : "Blocked"} (
                  {guard.reason ?? "n/a"}
                  {guard.threshold_used !== undefined && guard.threshold_used !== null
                    ? `, thresh=${guard.threshold_used}`
                    : ""}
                  )
                </p>
              )}

              {plan && (
                <p className="font-mono-tabular text-[12px] text-slate-300">
                  <span className="text-[var(--text-muted)]">Validator:</span>{" "}
                  {plan.allowed === true
                    ? "Allowed within envelope"
                    : plan.allowed === false
                      ? `Rejected (${plan.failed_rule ?? "envelope"}: ${plan.failed_reason ?? ""})`
                      : "Pending / No commands"}
                </p>
              )}

              {verifier && (
                <p className="font-mono-tabular text-[12px] text-slate-300">
                  <span className="text-[var(--text-muted)]">Verifier:</span>{" "}
                  {verifier.verdict} (L{verifier.before_layer}→L{verifier.after_layer}
                  {verifier.score !== null && verifier.score !== undefined
                    ? `, score=${verifier.score}`
                    : ""}
                  )
                </p>
              )}
            </div>

            <div className="mt-auto pt-4">
              <div className="text-[12.5px] font-semibold tracking-wide text-[var(--text-primary)]">
                Recommendation:{" "}
                <span
                  translate="no"
                  className={cn(
                    "font-mono-tabular",
                    verifier?.verdict && verifier.verdict !== "better"
                      ? "text-rose-300"
                      : "text-emerald-300"
                  )}
                >
                  {formatRecommendation(decision, plan, verifier)}
                </span>
              </div>
            </div>
          </article>

          <a
            href={reportHref}
            onClick={(e) => {
              if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) {
                return;
              }
              e.preventDefault();
              onOpenReportPage();
            }}
            className="inline-flex w-full items-center justify-center gap-2 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-card)] px-4 py-2.5 text-[13px] font-medium text-[var(--text-primary)] transition-colors hover:border-sky-400/60 hover:bg-slate-800/80"
          >
            View all layer report
            <ArrowRight aria-hidden="true" className="h-4 w-4" />
          </a>
        </div>
      </div>
    </section>
  );
}

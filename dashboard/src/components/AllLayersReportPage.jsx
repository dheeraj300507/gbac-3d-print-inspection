import { ArrowLeft, Eye, Sparkles } from "lucide-react";
import { formatFixed1, formatFixed3, formatTimestamp } from "../lib/format";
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

function LayerReportCard({ run, layerData, index, onNavigateToLayer }) {
  const vision = layerData?.vision ?? null;
  const gate = layerData?.gate ?? null;
  const guard = layerData?.guard ?? null;
  const plan = layerData?.plan ?? null;
  const execution = layerData?.execution ?? null;
  const verifier = layerData?.verifier ?? null;
  const decision = layerData?.decision ?? null;
  const frame = layerData?.frame ?? null;
  const printer = layerData?.printer_state ?? null;

  const hasDefect = vision?.defect_class && vision.defect_class !== "clean";
  const sentCommands =
    execution?.sent?.length > 0
      ? execution.sent
      : layerData?.command_sent?.length > 0
        ? layerData.command_sent
        : [];
  const withheldCommands = execution?.withheld_commands ?? [];

  const nozzleVal = formatFixed1(printer?.hotend_temperature);
  const nozzleTarget = formatFixed1(printer?.hotend_target);
  const bedVal = formatFixed1(printer?.bed_temperature);
  const bedTarget = formatFixed1(printer?.bed_target);
  const flowPct =
    typeof printer?.extrude_factor === "number"
      ? formatFixed1(printer.extrude_factor * 100)
      : null;
  const speedPct =
    typeof printer?.speed_factor === "number"
      ? formatFixed1(printer.speed_factor * 100)
      : null;
  const fanPct =
    typeof printer?.fan_speed === "number"
      ? Math.round(printer.fan_speed * 100)
      : null;
  const zHeight = Array.isArray(printer?.position)
    ? formatFixed3(printer.position[2])
    : null;

  const layerHref = `/?run=${encodeURIComponent(run.run_id)}&layer=${encodeURIComponent(layerData.layer)}`;

  return (
    <article
      aria-labelledby={`report-layer-${layerData.layer}-title`}
      className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 sm:p-5"
    >
      {/* Card Header */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <h2
            id={`report-layer-${layerData.layer}-title`}
            className="font-mono-tabular text-[16px] font-semibold text-[var(--text-primary)]"
          >
            Layer {layerData.layer}
          </h2>

          <span
            translate="no"
            className={cn(
              "font-mono-tabular inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
              vision?.defect_class === "clean"
                ? "border-emerald-500/35 bg-emerald-500/12 text-emerald-300"
                : hasDefect
                  ? "border-rose-500/35 bg-rose-500/12 text-rose-300"
                  : "border-slate-600/45 bg-slate-800/50 text-slate-300"
            )}
          >
            {vision
              ? hasDefect
                ? `${vision.defect_class} (${vision.severity ?? "unknown"})`
                : "PASS · clean"
              : "No vision result"}
          </span>

          <span className="font-mono-tabular text-[12px] text-[var(--text-muted)]">
            {formatTimestamp(layerData.captured_at)}
          </span>
        </div>

        <a
          href={layerHref}
          onClick={(e) => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) {
              return;
            }
            e.preventDefault();
            onNavigateToLayer(layerData.layer);
          }}
          className="font-mono-tabular inline-flex items-center rounded-md border border-[var(--border-strong)] bg-[var(--bg-card)] px-2.5 py-1 text-[11.5px] font-medium text-sky-300 transition-colors hover:border-sky-400/60 hover:text-sky-200"
        >
          Open in Workstation
        </a>
      </div>

      {/* Card Body: Image + Metadata | VLM & Supervisor Reports | Telemetry */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Column 1: Clean Layer Image & Commands */}
        <div className="flex min-w-0 flex-col gap-3 lg:col-span-4">
          <div className="overflow-hidden rounded-lg border border-[var(--border-strong)] bg-[var(--bg-terminal)]">
            <div className="aspect-[4/3] w-full">
              {frame?.available && frame.url ? (
                <img
                  src={frame.url}
                  width={960}
                  height={720}
                  loading={index > 0 ? "lazy" : "eager"}
                  alt={`Top-down inspection capture for layer ${layerData.layer}`}
                  className="h-full w-full object-contain"
                />
              ) : (
                <div className="flex h-full w-full flex-col items-center justify-center gap-1 p-4 text-center">
                  <span className="font-mono-tabular text-[12px] font-medium text-[var(--text-secondary)]">
                    Frame not recorded
                  </span>
                  <span className="text-[11px] text-[var(--text-muted)]">
                    No PNG stored for layer {layerData.layer}
                  </span>
                </div>
              )}
            </div>
          </div>

          <div className="text-[12.5px] leading-relaxed text-[var(--text-primary)] [overflow-wrap:anywhere]">
            <span className="font-medium text-[var(--text-secondary)]">Summary: </span>
            {vision?.summary ?? "No vision summary recorded for this layer."}
          </div>

          <div>
            <div className="mb-1 text-[12px] font-medium text-[var(--text-secondary)]">
              Commands Executed:
            </div>
            <div
              translate="no"
              className="font-mono-tabular rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-terminal)] px-3 py-2 text-[11.5px] leading-relaxed text-slate-300"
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
                  No corrective commands sent.
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Column 2: VLM Model Report & LLM / Supervisor Report */}
        <div className="flex min-w-0 flex-col gap-3 lg:col-span-5">
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Eye aria-hidden="true" className="h-4 w-4 text-sky-400" />
                <h3 className="text-[13.5px] font-semibold text-[var(--text-primary)]">
                  VLM Model Report
                </h3>
              </div>
              <span
                translate="no"
                className="font-mono-tabular max-w-[210px] truncate rounded-full border border-[var(--border-strong)] bg-[var(--bg-panel)] px-2.5 py-0.5 text-[10.5px] text-[var(--text-secondary)]"
                title={vision?.model ?? "Not recorded"}
              >
                {vision?.model ?? "Not recorded"}
              </span>
            </div>

            {vision ? (
              <ul className="space-y-1.5 text-[12px] text-[var(--text-secondary)]">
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
                    • Assessable:
                  </span>{" "}
                  {vision.assessable === true
                    ? "Yes"
                    : vision.assessable === false
                      ? "No"
                      : "Not recorded"}
                  {" · "}
                  <span className="font-medium text-[var(--text-primary)]">Region:</span>{" "}
                  <span translate="no" className="font-mono-tabular">
                    {vision.region ?? "unknown"}
                  </span>
                  {vision.location ? ` (${vision.location})` : ""}
                </li>
                {vision.evidence?.length > 0 && (
                  <li>
                    <span className="font-medium text-[var(--text-primary)]">
                      • Evidence:
                    </span>{" "}
                    {vision.evidence.slice(0, 2).join(" ")}
                  </li>
                )}
                <li>
                  <span className="font-medium text-[var(--text-primary)]">
                    • Gate Route:
                  </span>{" "}
                  <span translate="no" className="font-mono-tabular">
                    {gate?.route ?? "Not recorded"}
                  </span>
                  {gate?.reason ? ` (${gate.reason})` : ""}
                </li>
              </ul>
            ) : (
              <p className="text-[12px] text-[var(--text-muted)]">
                No VLM report recorded.
              </p>
            )}
          </div>

          <div className="flex flex-1 flex-col rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Sparkles aria-hidden="true" className="h-4 w-4 text-violet-400" />
                <h3 className="text-[13.5px] font-semibold text-[var(--text-primary)]">
                  LLM / Supervisor Report
                </h3>
              </div>
              <span
                translate="no"
                className="font-mono-tabular max-w-[210px] truncate rounded-full border border-[var(--border-strong)] bg-[var(--bg-panel)] px-2.5 py-0.5 text-[10.5px] text-[var(--text-secondary)]"
                title={plan?.model ?? run.planner_model ?? "code_rule"}
              >
                {plan?.model ?? run.planner_model ?? "code_rule"}
              </span>
            </div>

            <div className="space-y-1.5 text-[12px] leading-relaxed text-[var(--text-secondary)]">
              <p>
                {plan?.rationale
                  ? plan.rationale
                  : decision?.reason
                    ? `Layer ${layerData.layer} evaluated: ${decision.reason}.`
                    : `Layer ${layerData.layer} completed checkpoint inspection.`}
              </p>

              {guard && (
                <p className="font-mono-tabular text-[11.5px] text-slate-300">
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
                <p className="font-mono-tabular text-[11.5px] text-slate-300">
                  <span className="text-[var(--text-muted)]">Validator:</span>{" "}
                  {plan.allowed === true
                    ? "Allowed within envelope"
                    : plan.allowed === false
                      ? `Rejected (${plan.failed_rule ?? "envelope"}: ${plan.failed_reason ?? ""})`
                      : "Pending / No commands"}
                </p>
              )}

              {verifier && (
                <p className="font-mono-tabular text-[11.5px] text-slate-300">
                  <span className="text-[var(--text-muted)]">Verifier:</span>{" "}
                  {verifier.verdict} (L{verifier.before_layer}→L{verifier.after_layer}
                  {verifier.score !== null && verifier.score !== undefined
                    ? `, score=${verifier.score}`
                    : ""}
                  )
                </p>
              )}
            </div>

            <div className="mt-auto pt-3 text-[12px] font-semibold text-[var(--text-primary)]">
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
        </div>

        {/* Column 3: Printer Telemetry Snapshot */}
        <div className="lg:col-span-3">
          <div className="grid h-full grid-cols-2 gap-2.5 lg:grid-cols-1">
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-2.5">
              <div className="text-[11px] text-[var(--text-secondary)]">Nozzle Temp</div>
              <div className="font-mono-tabular mt-0.5 flex items-baseline justify-between gap-2">
                <span className="text-[15px] font-semibold text-rose-400">
                  {nozzleVal !== null ? `${nozzleVal} °C` : "Not recorded"}
                </span>
                <span className="text-[10.5px] text-[var(--text-muted)]">
                  Target: {nozzleTarget !== null ? `${nozzleTarget} °C` : "—"}
                </span>
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-2.5">
              <div className="text-[11px] text-[var(--text-secondary)]">Bed Temp</div>
              <div className="font-mono-tabular mt-0.5 flex items-baseline justify-between gap-2">
                <span className="text-[15px] font-semibold text-sky-400">
                  {bedVal !== null ? `${bedVal} °C` : "Not recorded"}
                </span>
                <span className="text-[10.5px] text-[var(--text-muted)]">
                  Target: {bedTarget !== null ? `${bedTarget} °C` : "—"}
                </span>
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-2.5">
              <div className="text-[11px] text-[var(--text-secondary)]">Flow Factor</div>
              <div className="font-mono-tabular mt-0.5 text-[15px] font-semibold text-emerald-400">
                {flowPct !== null ? `${flowPct}%` : "Not recorded"}
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-2.5">
              <div className="text-[11px] text-[var(--text-secondary)]">Fan Speed</div>
              <div className="font-mono-tabular mt-0.5 text-[15px] font-semibold text-[var(--text-primary)]">
                {fanPct !== null ? `${fanPct}%` : "Not recorded"}
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-2.5">
              <div className="text-[11px] text-[var(--text-secondary)]">Z-Height</div>
              <div className="font-mono-tabular mt-0.5 text-[15px] font-semibold text-[var(--text-primary)]">
                {zHeight !== null ? `${zHeight} mm` : "Not recorded"}
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-2.5">
              <div className="text-[11px] text-[var(--text-secondary)]">Speed Factor</div>
              <div className="font-mono-tabular mt-0.5 text-[15px] font-semibold text-[var(--text-primary)]">
                {speedPct !== null ? `${speedPct}%` : "Not recorded"}
              </div>
            </div>
          </div>
        </div>
      </div>
    </article>
  );
}

export function AllLayersReportPage({
  run,
  layers,
  onBackToWorkstation,
  onNavigateToLayer,
}) {
  // Reverse order: Layer N, Layer N-1, Layer N-2, ...
  const descendingLayers = [...layers].sort((a, b) => b.layer - a.layer);
  const backHref = `/?run=${encodeURIComponent(run.run_id)}`;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-4 py-3 sm:px-5">
        <div>
          <h2 className="text-[16px] font-semibold tracking-tight text-[var(--text-primary)] [text-wrap:balance]">
            All Layer Inspection Reports
          </h2>
          <p className="font-mono-tabular mt-0.5 text-[12px] text-[var(--text-secondary)]">
            Run <span translate="no">{run.run_id}</span> · {descendingLayers.length}{" "}
            inspected layers (newest first)
          </p>
        </div>

        <a
          href={backHref}
          onClick={(e) => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) {
              return;
            }
            e.preventDefault();
            onBackToWorkstation();
          }}
          className="inline-flex items-center gap-2 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-card)] px-3.5 py-2 text-[12.5px] font-medium text-[var(--text-primary)] transition-colors hover:border-sky-400/60 hover:bg-slate-800/80"
        >
          <ArrowLeft aria-hidden="true" className="h-4 w-4" />
          Back to Workstation
        </a>
      </div>

      <div className="space-y-4">
        {descendingLayers.map((layerData, index) => (
          <LayerReportCard
            key={layerData.layer}
            run={run}
            layerData={layerData}
            index={index}
            onNavigateToLayer={onNavigateToLayer}
          />
        ))}
      </div>
    </div>
  );
}

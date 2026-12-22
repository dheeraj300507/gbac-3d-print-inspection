import { Activity } from "lucide-react";
import { formatFixed1, formatFixed3 } from "../lib/format";
import { cn } from "../lib/utils";

export function TelemetryPanel({ activeLayer, transport = null }) {
  const printer = activeLayer?.printer_state ?? null;
  const execution = activeLayer?.execution ?? null;
  const sentCommands =
    execution?.sent?.length > 0
      ? execution.sent
      : activeLayer?.command_sent?.length > 0
        ? activeLayer.command_sent
        : [];
  const isPreFixSnapshot = sentCommands.length > 0;
  const readbackCheck = execution?.readback_check ?? null;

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
  const hasPosition = Array.isArray(printer?.position) && printer.position.length >= 3;
  const xPos = hasPosition ? formatFixed1(printer.position[0]) : null;
  const yPos = hasPosition ? formatFixed1(printer.position[1]) : null;
  const zHeight = hasPosition ? formatFixed3(printer.position[2]) : null;

  const isSerialPrimary = transport === "serial" || fanPct === null;

  const flowCmd = readbackCheck?.commanded?.flow_pct;
  const flowObs = readbackCheck?.observed?.flow_pct;
  const flowDisplay =
    flowObs !== undefined
      ? readbackCheck?.source === "command_readback"
        ? `${formatFixed1(flowObs)}%`
        : flowPct !== null && Number(flowPct) !== flowObs
          ? `${flowPct}% → ${formatFixed1(flowObs)}%`
          : `${formatFixed1(flowObs)}%`
      : flowCmd !== undefined && flowPct !== null
        ? `${flowPct}% → ${formatFixed1(flowCmd)}%`
        : flowPct !== null
          ? `${flowPct}%`
          : "Not recorded";

  const speedCmd = readbackCheck?.commanded?.speed_pct;
  const speedObs = readbackCheck?.observed?.speed_pct;
  const speedDisplay =
    speedObs !== undefined
      ? readbackCheck?.source === "command_readback"
        ? `${formatFixed1(speedObs)}%`
        : speedPct !== null && Number(speedPct) !== speedObs
          ? `${speedPct}% → ${formatFixed1(speedObs)}%`
          : `${formatFixed1(speedObs)}%`
      : speedCmd !== undefined && speedPct !== null
        ? `${speedPct}% → ${formatFixed1(speedCmd)}%`
        : speedPct !== null
          ? `${speedPct}%`
          : "Not recorded";

  const hotendCmd = readbackCheck?.commanded?.hotend_target_c;
  const hotendObs = readbackCheck?.observed?.hotend_target_c;

  return (
    <section
      aria-labelledby="live-telemetry-heading"
      className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] p-4 sm:p-5"
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity aria-hidden="true" className="h-5 w-5 text-sky-400" />
          <h2
            id="live-telemetry-heading"
            className="text-[16px] font-semibold tracking-tight text-[var(--text-primary)] [text-wrap:balance]"
          >
            Telemetry
          </h2>
        </div>

        {isPreFixSnapshot && (
          <span
            translate="no"
            className="font-mono-tabular rounded-full border border-amber-500/35 bg-amber-500/12 px-2.5 py-0.5 text-[10.5px] font-medium text-amber-300"
          >
            Pre-fix + post-fix ({sentCommands.join(", ")})
          </span>
        )}
      </div>

      {/* 3x2 Printer Telemetry Grid */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Nozzle Temp
          </div>
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-rose-400">
            {nozzleVal !== null ? `${nozzleVal} °C` : "Not recorded"}
          </div>
          <div className="font-mono-tabular mt-1 text-[11px] text-[var(--text-muted)]">
            Target:{" "}
            {hotendObs !== undefined
              ? `${formatFixed1(hotendObs)} °C`
              : hotendCmd !== undefined
                ? `${formatFixed1(hotendCmd)} °C (cmd)`
                : nozzleTarget !== null
                  ? `${nozzleTarget} °C`
                  : "Not recorded"}
          </div>
        </div>

        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Bed Temp
          </div>
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-sky-400">
            {bedVal !== null ? `${bedVal} °C` : "Not recorded"}
          </div>
          <div className="font-mono-tabular mt-1 text-[11px] text-[var(--text-muted)]">
            Target: {bedTarget !== null ? `${bedTarget} °C` : "Not recorded"}
          </div>
        </div>

        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Flow Factor
          </div>
          <div className="font-mono-tabular mt-1.5 text-[18px] font-semibold text-emerald-400 sm:text-[19px]">
            {flowDisplay}
          </div>
          <div
            className={cn(
              "font-mono-tabular mt-1 text-[11px]",
              readbackCheck?.status === "mismatch"
                ? "text-rose-300"
                : flowCmd !== undefined
                  ? "text-amber-300"
                  : "text-[var(--text-muted)]"
            )}
          >
            {flowCmd !== undefined
              ? flowObs !== undefined
                ? `Verified L${readbackCheck.layer} readback`
                : `Cmd ${flowCmd}% (readback pending)`
              : "M221 extrude %"}
          </div>
        </div>

        {isSerialPrimary ? (
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
            <div className="text-[12px] text-[var(--text-secondary)]">
              {xPos !== null && yPos !== null ? "XY Position" : "Printer State"}
            </div>
            <div className="font-mono-tabular mt-1.5 text-[17px] font-semibold text-[var(--text-primary)] sm:text-[18px]">
              {xPos !== null && yPos !== null
                ? `${xPos}, ${yPos}`
                : printer?.state ?? "Not recorded"}
            </div>
            <div className="font-mono-tabular mt-1 text-[11px] text-[var(--text-muted)]">
              {xPos !== null && yPos !== null ? "M114 X, Y mm" : "Serial state"}
            </div>
          </div>
        ) : (
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
            <div className="text-[12px] text-[var(--text-secondary)]">
              Fan Speed
            </div>
            <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-[var(--text-primary)]">
              {fanPct !== null ? `${fanPct}%` : "Not recorded"}
            </div>
          </div>
        )}

        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Z-Height
          </div>
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-[var(--text-primary)]">
            {zHeight !== null ? `${zHeight} mm` : "Not recorded"}
          </div>
        </div>

        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Speed Factor
          </div>
          <div className="font-mono-tabular mt-1.5 text-[18px] font-semibold text-[var(--text-primary)] sm:text-[19px]">
            {speedDisplay}
          </div>
          {speedCmd !== undefined && (
            <div className="font-mono-tabular mt-1 text-[11px] text-amber-300">
              {speedObs !== undefined
                ? `Verified L${readbackCheck.layer} readback`
                : `Cmd ${speedCmd}%`}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}

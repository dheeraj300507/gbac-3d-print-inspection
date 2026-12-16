import { Activity } from "lucide-react";
import { formatFixed1, formatFixed3 } from "../lib/format";

export function TelemetryPanel({ activeLayer, autoPoll }) {
  const printer = activeLayer?.printer_state ?? null;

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
            Live Telemetry
          </h2>
        </div>

        <span
          translate="no"
          className="font-mono-tabular rounded-full border border-[var(--border-strong)] bg-[var(--bg-card)] px-2.5 py-0.5 text-[10.5px] font-medium tracking-wider text-sky-300"
        >
          {autoPoll ? "POLLING · 3S" : "CHECKPOINT SNAPSHOT"}
        </span>
      </div>

      {/* 3x2 Live Printer Telemetry Grid */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Nozzle Temp
          </div>
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-rose-400">
            {nozzleVal !== null ? `${nozzleVal} °C` : "Not recorded"}
          </div>
          <div className="font-mono-tabular mt-1 text-[11px] text-[var(--text-muted)]">
            Target: {nozzleTarget !== null ? `${nozzleTarget} °C` : "Not recorded"}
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
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-emerald-400">
            {flowPct !== null ? `${flowPct}%` : "Not recorded"}
          </div>
          <div className="font-mono-tabular mt-1 text-[11px] text-[var(--text-muted)]">
            M221 extrude %
          </div>
        </div>

        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="text-[12px] text-[var(--text-secondary)]">
            Fan Speed
          </div>
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-[var(--text-primary)]">
            {fanPct !== null ? `${fanPct}%` : "Not recorded"}
          </div>
        </div>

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
          <div className="font-mono-tabular mt-1.5 text-[20px] font-semibold text-[var(--text-primary)]">
            {speedPct !== null ? `${speedPct}%` : "Not recorded"}
          </div>
        </div>
      </div>
    </section>
  );
}

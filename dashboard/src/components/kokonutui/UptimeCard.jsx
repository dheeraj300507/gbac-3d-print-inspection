import { cn } from "../../lib/utils";
import { AnimatedCounter } from "../AnimatedCounter";
import { NotRecorded } from "./surface-card";
import { TextRewind } from "./TextRewind";

function blockTone(layerObj) {
  const verdict = layerObj.verifier?.verdict;
  if (verdict === "better") return "bg-[var(--verdict-better)]";
  if (verdict === "worse") return "bg-[var(--verdict-worse)]";
  if (verdict === "inconclusive") return "bg-[var(--verdict-inconclusive)]";
  return "bg-[var(--text-secondary)]/45";
}

/**
 * Kokonut UI `UptimeCard` pattern adapted to strict Phase 9 palette and flat chapter geometry.
 */
export function UptimeCard({
  layers,
  selectedLayer,
  printerState,
  hotendLive,
  bedLive,
  printTimeLive,
  flowLivePct,
  speedLivePct,
  onSelectLayer,
  isSimulated = false,
}) {
  const zOffset = printerState?.z_offset_mm;

  return (
    <div className="space-y-4">
      {isSimulated && (
        <div className="border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-3 py-2">
          <div className="font-mono-duty text-[10px] font-semibold tracking-[0.06em] text-[var(--text-primary)] uppercase">
            SIMULATED · MOCK TRANSPORT (NO PRINTER ATTACHED)
          </div>
          <div className="font-structure mt-0.5 text-[11px] text-[var(--text-secondary)]">
            Readings below come from in-process MockTransport stub state, not real Klipper hardware.
          </div>
        </div>
      )}
      <div>
        <div className="mb-1.5 flex items-center justify-between text-[11px]">
          <span className="font-structure uppercase tracking-[0.06em] text-[var(--text-secondary)]">
            Checkpoint Strip
          </span>
          <TextRewind
            text={printerState?.state ?? null}
            fallback="Not recorded"
            className="text-[11px] uppercase text-[var(--text-primary)]"
          />
        </div>
        <div
          className="grid gap-1.5"
          style={{ gridTemplateColumns: `repeat(${Math.max(1, layers.length)}, minmax(0, 1fr))` }}
        >
          {layers.map((item) => {
            const active = item.layer === selectedLayer;
            return (
              <button
                key={item.layer}
                type="button"
                onClick={() => onSelectLayer(item.layer)}
                title={`Layer ${item.layer}: ${item.vision?.defect_class ?? "Not recorded"}`}
                className={cn(
                  "h-3 cursor-pointer border transition-opacity",
                  blockTone(item),
                  active
                    ? "border-[var(--accent)] opacity-100"
                    : "border-transparent opacity-65 hover:opacity-100"
                )}
              />
            );
          })}
        </div>
      </div>

      <div className="grid grid-cols-3 gap-x-4 gap-y-3 border-t border-[var(--hairline)] pt-3">
        <div>
          <div className="font-structure text-[11px] text-[var(--text-secondary)]">
            Hotend
          </div>
          <div className="font-mono-duty mt-0.5 text-[14px] font-medium text-[var(--text-primary)]">
            {hotendLive !== null && hotendLive !== undefined ? (
              <span>{hotendLive.toFixed(1)} °C</span>
            ) : (
              <NotRecorded />
            )}
          </div>
        </div>

        <div>
          <div className="font-structure text-[11px] text-[var(--text-secondary)]">
            Bed
          </div>
          <div className="font-mono-duty mt-0.5 text-[14px] font-medium text-[var(--text-primary)]">
            {bedLive !== null && bedLive !== undefined ? (
              <span>{bedLive.toFixed(1)} °C</span>
            ) : (
              <NotRecorded />
            )}
          </div>
        </div>

        <div>
          <div className="font-structure text-[11px] text-[var(--text-secondary)]">
            Print Time
          </div>
          <div className="mt-0.5 text-[14px] font-medium text-[var(--text-primary)]">
            {printTimeLive !== null && printTimeLive !== undefined ? (
              <AnimatedCounter value={printTimeLive} decimals={1} suffix=" s" />
            ) : (
              <NotRecorded />
            )}
          </div>
        </div>

        <div>
          <div className="font-structure text-[11px] text-[var(--text-secondary)]">
            Flow
          </div>
          <div className="mt-0.5 text-[14px] font-medium text-[var(--text-primary)]">
            <AnimatedCounter value={flowLivePct} decimals={0} suffix="%" />
          </div>
        </div>

        <div>
          <div className="font-structure text-[11px] text-[var(--text-secondary)]">
            Speed
          </div>
          <div className="mt-0.5 text-[14px] font-medium text-[var(--text-primary)]">
            <AnimatedCounter value={speedLivePct} decimals={0} suffix="%" />
          </div>
        </div>

        <div>
          <div className="font-structure text-[11px] text-[var(--text-secondary)]">
            Z Offset
          </div>
          <div className="mt-0.5 text-[14px] font-medium text-[var(--text-primary)]">
            {zOffset !== null && zOffset !== undefined ? (
              <AnimatedCounter value={zOffset} decimals={2} suffix=" mm" />
            ) : (
              <NotRecorded />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

import { useState } from "react";
import { cn } from "../lib/utils";
import { AnimatedBackground } from "./motion-primitives/AnimatedBackground";

function verdictTone(layerObj) {
  const verdict = layerObj.verifier?.verdict ?? null;
  if (verdict === "better") {
    return {
      square: "bg-[var(--verdict-better)]",
      text: "text-[var(--verdict-better)]",
      label: "better",
    };
  }
  if (verdict === "worse") {
    return {
      square: "bg-[var(--verdict-worse)]",
      text: "text-[var(--verdict-worse)]",
      label: "worse",
    };
  }
  if (verdict === "inconclusive") {
    return {
      square: "bg-[var(--verdict-inconclusive)]",
      text: "text-[var(--verdict-inconclusive)]",
      label: "inconclusive",
    };
  }
  return {
    square: "bg-[var(--text-secondary)]",
    text: "text-[var(--text-secondary)]",
    label: layerObj.vision?.defect_class ?? "Not recorded",
  };
}

/**
 * Inspected checkpoint selector band below sticky control bar.
 * Amber (#ffb454) highlights ONLY the touchable active checkpoint; verdict squares remain strictly #7fd18c / #8a8580 / #e2685c.
 */
export function LayerTimeline({
  layers,
  selectedLayer,
  onSelectLayer,
}) {
  const [hoveredId, setHoveredId] = useState(null);

  const items = layers.map((layerObj) => ({
    id: layerObj.layer,
    data: layerObj,
  }));

  return (
    <section
      aria-label="Inspected checkpoints"
      className="relative z-30 border border-[var(--hairline)] bg-[var(--bg-raised)] px-4 py-2.5"
    >
      <AnimatedBackground
        items={items}
        selectedId={selectedLayer}
        className="grid gap-2"
        style={{ gridTemplateColumns: `repeat(${Math.max(1, layers.length)}, minmax(0, 1fr))` }}
        renderItem={({ data: layerObj }, isSelected) => {
          const tone = verdictTone(layerObj);
          const isHovered = hoveredId === layerObj.layer;
          const scoreVal = layerObj.verifier?.score;

          return (
            <div
              className="relative"
              onMouseEnter={() => setHoveredId(layerObj.layer)}
              onMouseLeave={() => setHoveredId(null)}
            >
              <button
                type="button"
                role="tab"
                aria-selected={isSelected}
                onClick={() => onSelectLayer(layerObj.layer)}
                className={cn(
                  "flex h-9 w-full cursor-pointer items-center justify-between gap-2 border px-2.5 text-[12px] transition-colors",
                  isSelected
                    ? "border-transparent bg-transparent text-[var(--accent)]"
                    : "border-[var(--hairline)] bg-[var(--bg-base)] text-[var(--text-secondary)] hover:border-[var(--accent)] hover:text-[var(--text-primary)]"
                )}
              >
                <span className="flex items-center gap-2">
                  <span className={cn("h-2 w-2 shrink-0", tone.square)} />
                  <span className="font-mono-duty font-semibold">
                    L{String(layerObj.layer).padStart(2, "0")}
                  </span>
                </span>

                <span
                  className={cn(
                    "font-mono-duty truncate text-[11px] uppercase",
                    isSelected ? tone.text : "text-[var(--text-secondary)]"
                  )}
                >
                  {tone.label}
                </span>
              </button>

              {isHovered && (
                <div
                  role="tooltip"
                  className="pointer-events-none absolute top-full left-1/2 z-50 mt-1 w-52 -translate-x-1/2 border border-[var(--hairline-strong)] bg-[var(--bg-raised)] px-3 py-2"
                >
                  <div className="font-mono-duty flex items-center justify-between text-[10px] uppercase">
                    <span className="text-[var(--text-secondary)]">
                      Layer {layerObj.layer}
                    </span>
                    <span className={tone.text}>{tone.label}</span>
                  </div>
                  <div className="font-mono-duty mt-1.5 space-y-1 text-[11px]">
                    <div className="flex justify-between gap-2">
                      <span className="text-[var(--text-secondary)]">Defect</span>
                      <span className="truncate text-[var(--text-primary)]">
                        {layerObj.vision?.defect_class ?? "Not recorded"}
                      </span>
                    </div>
                    <div className="flex justify-between gap-2">
                      <span className="text-[var(--text-secondary)]">Score</span>
                      <span className="text-[var(--text-primary)]">
                        {scoreVal !== null && scoreVal !== undefined
                          ? scoreVal.toFixed(4)
                          : "Not recorded"}
                      </span>
                    </div>
                  </div>
                </div>
              )}
            </div>
          );
        }}
      />
    </section>
  );
}

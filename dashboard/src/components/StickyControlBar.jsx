import { animate } from "animejs";
import { MoveHorizontal, Pause, Play } from "lucide-react";
import { useEffect, useRef } from "react";
import { useReducedMotion } from "../hooks/useReducedMotion";
import { cn } from "../lib/utils";
import { AttractButton } from "./kokonutui/AttractButton";
import { SplitFlapText } from "./kokonutui/SplitFlapText";

/**
 * Sticky top workstation control bar pinned while scrolling.
 * Holds: layer scrubber, Play button, before/after wipe toggle, and current layer number in mono.
 * On narrow screens (< 768px), collapses strictly to the scrubber and Play button.
 */
export function StickyControlBar({
  layers,
  totalLayers,
  selectedLayer,
  onSelectLayer,
  isPlaying,
  onTogglePlay,
  canWipe,
  compareMode,
  onToggleWipe,
}) {
  const reduced = useReducedMotion();
  const trackRef = useRef(null);
  const needleRef = useRef(null);

  const selectedIndex = Math.max(
    0,
    layers.findIndex((item) => item.layer === selectedLayer)
  );
  const pct =
    totalLayers > 0
      ? Math.min(100, Math.max(0, (selectedLayer / totalLayers) * 100))
      : 0;

  useEffect(() => {
    const track = trackRef.current;
    const needle = needleRef.current;
    if (!track || !needle) return undefined;

    const updateNeedle = () => {
      const targetX = (pct / 100) * track.clientWidth;
      if (reduced) {
        needle.style.transform = `translateX(${targetX}px)`;
        return;
      }
      animate(needle, {
        x: targetX,
        duration: 240,
        ease: "outCubic",
      });
    };

    updateNeedle();
    const observer = new ResizeObserver(updateNeedle);
    observer.observe(track);
    return () => observer.disconnect();
  }, [pct, reduced]);

  const handleTrackClick = (event) => {
    const track = trackRef.current;
    if (!track || layers.length === 0) return;
    const rect = track.getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const estimate = ratio * totalLayers;

    let nearest = layers[0].layer;
    let bestDist = Infinity;
    for (const item of layers) {
      const d = Math.abs(item.layer - estimate);
      if (d < bestDist) {
        bestDist = d;
        nearest = item.layer;
      }
    }
    onSelectLayer(nearest);
  };

  const handleKeyDown = (event) => {
    if (layers.length === 0) return;
    if (event.key === "ArrowRight") {
      event.preventDefault();
      onSelectLayer(layers[Math.min(layers.length - 1, selectedIndex + 1)].layer);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      onSelectLayer(layers[Math.max(0, selectedIndex - 1)].layer);
    }
  };

  const ticks = Array.from({ length: totalLayers }, (_, idx) => idx + 1);

  return (
    <div
      role="region"
      aria-label="Sticky layer control bar"
      onKeyDown={handleKeyDown}
      className="sticky top-0 z-40 border-b border-[var(--hairline-strong)] bg-[var(--bg-raised)]"
    >
      <div className="mx-auto flex h-12 max-w-[1440px] items-center gap-4 px-4 xl:px-6">
        {/* Layer Scrubber — always visible */}
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <div
            ref={trackRef}
            onClick={handleTrackClick}
            tabIndex={0}
            aria-label="Layer scrubber track"
            className="relative h-6 flex-1 cursor-pointer select-none"
          >
            <div className="absolute top-3 right-0 left-0 h-[2px] bg-[var(--hairline-strong)]" />
            <div
              style={{ width: `${pct}%` }}
              className="pointer-events-none absolute top-3 left-0 h-[2px] bg-[var(--accent)]"
            />

            {ticks.map((tick) => {
              const tickPct = (tick / totalLayers) * 100;
              const isCheckpoint = layers.some((l) => l.layer === tick);
              const passed = tick <= selectedLayer;
              return (
                <div
                  key={tick}
                  style={{ left: `${tickPct}%` }}
                  className="pointer-events-none absolute top-2 -translate-x-1/2"
                >
                  <div
                    className={cn(
                      "w-px",
                      isCheckpoint ? "h-2.5" : "mt-0.5 h-1.5",
                      passed
                        ? "bg-[var(--accent)]"
                        : isCheckpoint
                          ? "bg-[var(--text-secondary)]"
                          : "bg-[var(--hairline)]"
                    )}
                  />
                </div>
              );
            })}

            <div
              ref={needleRef}
              className="pointer-events-none absolute top-0.5 left-0 z-10 -ml-[4px] flex flex-col items-center"
            >
              <div className="h-2 w-2 border border-[var(--bg-base)] bg-[var(--accent)]" />
              <div className="h-3 w-[2px] bg-[var(--accent)]" />
            </div>
          </div>
        </div>

        {/* Play Button — always visible */}
        <div data-play-control="true" className="shrink-0">
          <AttractButton
            active={isPlaying && !reduced}
            disabled={reduced || layers.length === 0}
            onClick={onTogglePlay}
            ariaLabel={isPlaying ? "Pause playback" : "Play layer sequence"}
          >
            {isPlaying && !reduced ? (
              <>
                <Pause className="h-3 w-3" />
                <span>Pause</span>
              </>
            ) : (
              <>
                <Play className="h-3 w-3" />
                <span>Play</span>
              </>
            )}
          </AttractButton>
        </div>

        {/* Before/After Wipe Toggle — collapsed on narrow viewports */}
        <button
          type="button"
          disabled={!canWipe}
          onClick={onToggleWipe}
          className={cn(
            "font-structure hidden shrink-0 cursor-pointer items-center gap-1.5 border px-3 py-1.5 text-[12px] font-medium transition-colors md:inline-flex disabled:cursor-not-allowed disabled:opacity-45",
            compareMode && canWipe
              ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-on)]"
              : "border-[var(--hairline-strong)] bg-[var(--bg-base)] text-[var(--accent)] hover:border-[var(--accent)]"
          )}
        >
          <MoveHorizontal className="h-3 w-3" />
          <span>{compareMode ? "Exit Wipe" : "Before / After Wipe"}</span>
        </button>

        {/* Current Layer Number in Mono — collapsed on narrow viewports */}
        <div className="hidden shrink-0 items-center gap-2 md:flex">
          <span className="font-structure text-[11px] uppercase tracking-[0.06em] text-[var(--text-secondary)]">
            Layer
          </span>
          <SplitFlapText
            text={`L${String(selectedLayer).padStart(2, "0")}`}
            className="text-[12px] text-[var(--accent)]"
          />
        </div>
      </div>
    </div>
  );
}

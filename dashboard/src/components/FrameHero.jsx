import { animate } from "animejs";
import { MoveHorizontal, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useReducedMotion } from "../hooks/useReducedMotion";
import { cn } from "../lib/utils";
import { AnimatedCounter } from "./AnimatedCounter";
import { NotRecorded } from "./kokonutui/surface-card";
import { TextRewind } from "./kokonutui/TextRewind";
import { MorphingPopover } from "./motion-primitives/MorphingPopover";

const REGION_BOXES = {
  top_left: { left: "16%", top: "14%", width: "26%", height: "28%" },
  top_right: { left: "58%", top: "14%", width: "26%", height: "28%" },
  bottom_left: { left: "16%", top: "58%", width: "26%", height: "28%" },
  bottom_right: { left: "58%", top: "58%", width: "26%", height: "28%" },
  center: { left: "36%", top: "35%", width: "28%", height: "30%" },
  full: { left: "14%", top: "12%", width: "72%", height: "76%" },
};

function getAnnotationStyle(layerObj) {
  const verdict = layerObj.verifier?.verdict ?? null;
  if (verdict === "better") {
    return {
      border: "border-[var(--verdict-better)]",
      bg: "bg-[var(--verdict-better-dim)]",
      badgeText: "text-[var(--verdict-better)]",
      badgeBg: "bg-[var(--bg-raised)] border-[var(--verdict-better)]",
    };
  }
  if (verdict === "worse") {
    return {
      border: "border-[var(--verdict-worse)]",
      bg: "bg-[var(--verdict-worse-dim)]",
      badgeText: "text-[var(--verdict-worse)]",
      badgeBg: "bg-[var(--bg-raised)] border-[var(--verdict-worse)]",
    };
  }
  if (verdict === "inconclusive") {
    return {
      border: "border-[var(--verdict-inconclusive)]",
      bg: "bg-[var(--verdict-inconclusive-dim)]",
      badgeText: "text-[var(--verdict-inconclusive)]",
      badgeBg: "bg-[var(--bg-raised)] border-[var(--verdict-inconclusive)]",
    };
  }
  return {
    border: "border-[var(--text-secondary)]",
    bg: "bg-transparent",
    badgeText: "text-[var(--text-primary)]",
    badgeBg: "bg-[var(--bg-raised)] border-[var(--hairline-strong)]",
  };
}

/**
 * Co-hero frame stage:
 * - Warm black/raised flat surface, zero radius/shadow/gradients
 * - Verdict-only reticle coloring (#7fd18c / #8a8580 / #e2685c)
 * - 600ms scan sweep + double reticle pulse on layer change
 * - Interactive region opens MorphingPopover with full Vision Report
 * - Supports draggable before/after wipe when verified pair frames exist
 */
export function FrameHero({
  layerData,
  verifiedPair,
  compareMode,
  highlighted = false,
  softwareLoop = false,
  plannerSource = null,
  plannerModel = null,
}) {
  const reduced = useReducedMotion();
  const scanRef = useRef(null);
  const reticleRef = useRef(null);
  const stageRef = useRef(null);

  const [popoverOpen, setPopoverOpen] = useState(false);
  const [wipePct, setWipePct] = useState(50);

  const vision = layerData?.vision;
  const frame = layerData?.frame;
  const regionKey =
    vision?.region && REGION_BOXES[vision.region] ? vision.region : "full";
  const box = REGION_BOXES[regionKey];
  const style = getAnnotationStyle(layerData);

  useEffect(() => {
    setPopoverOpen(false);
    if (reduced || compareMode) {
      if (scanRef.current) scanRef.current.style.opacity = "0";
      return undefined;
    }

    const scanEl = scanRef.current;
    const reticleEl = reticleRef.current;
    let pulseTimer = null;
    let scanAnim = null;
    let pulseAnim = null;

    if (scanEl) {
      scanEl.style.opacity = "1";
      scanEl.style.top = "0%";
      scanAnim = animate(scanEl, {
        top: ["0%", "100%"],
        opacity: [
          { to: 1, duration: 80 },
          { to: 1, duration: 460 },
          { to: 0, duration: 60 },
        ],
        duration: 600,
        ease: "linear",
      });
    }

    pulseTimer = setTimeout(() => {
      if (!reticleEl) return;
      pulseAnim = animate(reticleEl, {
        opacity: [1, 0.25, 1, 0.25, 1],
        duration: 520,
        ease: "inOutSine",
      });
    }, 600);

    return () => {
      if (pulseTimer) clearTimeout(pulseTimer);
      if (scanAnim) scanAnim.pause();
      if (pulseAnim) pulseAnim.pause();
    };
  }, [layerData.layer, reduced, compareMode]);

  const handleWipeDrag = (clientX) => {
    const el = stageRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const next = Math.min(95, Math.max(5, ((clientX - rect.left) / rect.width) * 100));
    setWipePct(next);
  };

  const calloutPositionClass =
    regionKey === "bottom_right"
      ? "bottom-full mb-2 right-0"
      : regionKey === "bottom_left"
        ? "bottom-full mb-2 left-0"
        : regionKey === "top_right"
          ? "top-full mt-2 right-0"
          : regionKey === "full"
            ? "bottom-3 left-3"
            : "top-full mt-2 left-0";

  return (
    <section
      aria-label="Inspected layer hero frame"
      className={cn(
        "relative flex h-full min-h-[480px] flex-col border bg-[var(--bg-raised)]",
        highlighted
          ? "border-[var(--accent)]"
          : "border-[var(--hairline)]"
      )}
    >
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--hairline)] px-4 py-2">
        <div className="flex items-center gap-2.5">
          <h2 className="font-structure text-[12px] font-semibold tracking-[0.04em] text-[var(--text-primary)] uppercase">
            Top-Down Frame Inspection
          </h2>
          <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[11px] text-[var(--text-primary)]">
            L{String(layerData.layer).padStart(2, "0")}
          </span>
        </div>

        <div className="font-mono-duty flex items-center gap-3 text-[11px] text-[var(--text-secondary)]">
          <span>
            Status:{" "}
            <strong className="font-medium text-[var(--text-primary)]">
              {frame?.status ?? "not_recorded"}
            </strong>
          </span>
          <span>
            Latency:{" "}
            {vision?.latency_ms !== null && vision?.latency_ms !== undefined ? (
              <AnimatedCounter
                value={vision.latency_ms}
                suffix=" ms"
                className="font-medium text-[var(--text-primary)]"
              />
            ) : (
              <NotRecorded />
            )}
          </span>
        </div>
      </header>

      <div className="relative flex min-h-[430px] flex-1 items-center justify-center bg-[var(--bg-base)] p-3">
        <div
          ref={stageRef}
          className="relative h-full w-full overflow-hidden border border-[var(--hairline)] bg-[var(--bg-base)]"
        >
          {compareMode && verifiedPair ? (
            <div
              onPointerMove={(e) => {
                if (e.buttons === 1) handleWipeDrag(e.clientX);
              }}
              className="relative h-full w-full cursor-ew-resize select-none"
            >
              <img
                src={verifiedPair.after.frame.url}
                alt={`Layer ${verifiedPair.after.layer} after fix frame`}
                className="h-full w-full object-contain"
              />
              <div
                style={{ clipPath: `inset(0 ${100 - wipePct}% 0 0)` }}
                className="pointer-events-none absolute inset-0"
              >
                <img
                  src={verifiedPair.before.frame.url}
                  alt={`Layer ${verifiedPair.before.layer} before fix frame`}
                  className="h-full w-full object-contain"
                />
              </div>

              {/* Interactive wipe handle uses amber accent strictly */}
              <div
                style={{ left: `${wipePct}%` }}
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  handleWipeDrag(e.clientX);
                }}
                onPointerMove={(e) => {
                  if (e.buttons === 1) handleWipeDrag(e.clientX);
                }}
                className="absolute top-0 bottom-0 z-20 -ml-[1px] w-[2px] cursor-ew-resize bg-[var(--accent)]"
              >
                <div className="absolute top-1/2 left-1/2 flex h-7 w-7 -translate-x-1/2 -translate-y-1/2 items-center justify-center border border-[var(--accent)] bg-[var(--bg-base)] text-[var(--accent)]">
                  <MoveHorizontal className="h-3.5 w-3.5" />
                </div>
              </div>

              <div className="font-mono-duty pointer-events-none absolute top-3 left-3 border border-[var(--verdict-worse)] bg-[var(--bg-base)] px-2 py-0.5 text-[10px] text-[var(--verdict-worse)] uppercase">
                Before · L{verifiedPair.before.layer}
              </div>
              <div className="font-mono-duty pointer-events-none absolute top-3 right-3 border border-[var(--verdict-better)] bg-[var(--bg-base)] px-2 py-0.5 text-[10px] text-[var(--verdict-better)] uppercase">
                After · L{verifiedPair.after.layer}
              </div>
            </div>
          ) : (
            <>
              {frame?.available && frame?.url ? (
                <img
                  src={frame.url}
                  alt={`Recorded rasterized top-down frame for layer ${layerData.layer}`}
                  className="h-full w-full object-contain select-none"
                />
              ) : (
                <div className="flex h-full w-full items-center justify-center">
                  <NotRecorded label="Frame not recorded" />
                </div>
              )}

              {/* 3x3 Zone Grid Hairlines */}
              <div className="pointer-events-none absolute inset-0 grid grid-cols-3 grid-rows-3">
                {Array.from({ length: 9 }).map((_, idx) => (
                  <div key={idx} className="border border-[var(--hairline)]" />
                ))}
              </div>

              {/* Single 600ms scan sweep bar in warm off-white */}
              <div
                ref={scanRef}
                aria-hidden="true"
                style={{ opacity: 0 }}
                className="pointer-events-none absolute right-0 left-0 z-10 h-[2px] bg-[var(--text-primary)]"
              />

              {/* Annotated Region + Clickable MorphingPopover */}
              {vision && (
                <div
                  ref={reticleRef}
                  style={{
                    left: box.left,
                    top: box.top,
                    width: box.width,
                    height: box.height,
                  }}
                  className="absolute z-10"
                >
                  <MorphingPopover
                    open={popoverOpen}
                    onOpenChange={setPopoverOpen}
                    triggerClassName={cn(
                      "relative block h-full w-full cursor-pointer border-2 transition-colors hover:border-[var(--accent)]",
                      style.border,
                      style.bg
                    )}
                    trigger={
                      <>
                        <span className="absolute -top-1 -left-1 h-2 w-2 border-t-2 border-l-2 border-[var(--text-primary)]" />
                        <span className="absolute -right-1 -bottom-1 h-2 w-2 border-r-2 border-b-2 border-[var(--text-primary)]" />

                        <div
                          className={cn(
                            "absolute z-10 w-80 max-w-[360px] border px-2.5 py-2",
                            style.badgeBg,
                            calloutPositionClass
                          )}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <span
                              className={cn(
                                "font-mono-duty text-[11px] font-semibold uppercase",
                                style.badgeText
                              )}
                            >
                              <TextRewind text={vision.defect_class} />
                            </span>
                            <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[10px] font-semibold tracking-[0.06em] text-[var(--text-primary)] uppercase">
                              VISION: {vision.source ? vision.source.toUpperCase() : "NOT_RECORDED"}
                              {vision.model ? ` (${vision.model})` : ""}
                            </span>
                            {(plannerSource || layerData.plan?.source || layerData.plan?.model) && (() => {
                              const effPSrc =
                                layerData.plan?.source ??
                                plannerSource ??
                                null;
                              const effPMod = layerData.plan?.model ?? plannerModel;
                              const isRemotePlanner = effPSrc === "remote";
                              return (
                                <span
                                  className={cn(
                                    "font-mono-duty border bg-[var(--bg-base)] px-1.5 py-0.5 text-[10px] font-semibold tracking-[0.05em] uppercase",
                                    isRemotePlanner
                                      ? "border-[var(--verdict-better)] text-[var(--verdict-better)]"
                                      : "border-[var(--hairline-strong)] text-[var(--text-secondary)]"
                                  )}
                                >
                                  PLANNER:{" "}
                                  {isRemotePlanner
                                    ? `REAL (${effPMod ?? "remote"})`
                                    : effPSrc
                                      ? `CANNED (${effPMod ?? effPSrc})`
                                      : "NOT_RECORDED"}
                                </span>
                              );
                            })()}
                            {softwareLoop && (
                              <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[10px] font-semibold tracking-[0.05em] text-[var(--text-primary)] uppercase">
                                SOFTWARE LOOP - NO PRINTER
                              </span>
                            )}
                            {vision.job_context === false ? (
                              <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[10px] font-semibold tracking-[0.05em] text-[var(--text-primary)] uppercase">
                                PIXELS ONLY · NO JOB CONTEXT
                              </span>
                            ) : vision.job_context === true ? (
                              <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[10px] font-semibold tracking-[0.05em] text-[var(--text-secondary)] uppercase">
                                JOB CONTEXT ATTACHED
                              </span>
                            ) : null}
                          </div>

                          <div className="font-mono-duty mt-1 flex flex-wrap items-center justify-between gap-2 text-[10px] text-[var(--text-secondary)]">
                            <span>
                              Severity:{" "}
                              <span className="text-[var(--text-primary)]">
                                {vision.severity ?? "Not recorded"}
                              </span>
                              {vision.severity && (vision.call_id || vision.called_at) && (
                                <span className="text-[var(--text-secondary)]">
                                  {" "}({vision.call_id ? `call ${vision.call_id}` : `at ${vision.called_at}`})
                                </span>
                              )}
                            </span>
                            <span>
                              Conf:{" "}
                              <span className="text-[var(--text-primary)]">
                                {vision.confidence ?? "Not recorded"}
                              </span>
                            </span>
                            <span className="text-[var(--accent)]">
                              {regionKey} · inspect
                            </span>
                          </div>
                          {layerData.guard && layerData.guard.allowed === false && (
                            <div className="font-mono-duty mt-1.5 border-t border-[var(--hairline)] pt-1 text-[10px] text-[var(--verdict-worse)]">
                              GUARD REFUSED ({layerData.guard.failed_check}) → {layerData.guard.route?.toUpperCase()}
                              {layerData.guard.roughness !== null &&
                                layerData.guard.roughness !== undefined &&
                                ` · R=${layerData.guard.roughness.toFixed(4)} gap=${((layerData.guard.dark_gap_fraction ?? 0) * 100).toFixed(1)}%`}
                            </div>
                          )}
                        </div>
                      </>
                    }
                  >
                    <div className="p-4">
                      <div className="flex items-center justify-between border-b border-[var(--hairline)] pb-2.5">
                        <div>
                          <div className="font-mono-duty text-[10px] tracking-[0.06em] text-[var(--text-secondary)] uppercase">
                            Full Vision Report · Layer {layerData.layer}
                          </div>
                          <h3 className="font-mono-duty mt-0.5 text-[14px] font-semibold text-[var(--text-primary)] uppercase">
                            {vision.defect_class ?? "Not recorded"} ({regionKey})
                          </h3>
                        </div>
                        <button
                          type="button"
                          onClick={() => setPopoverOpen(false)}
                          className="cursor-pointer border border-[var(--hairline-strong)] p-1 text-[var(--accent)] hover:border-[var(--accent)]"
                          aria-label="Close vision report"
                        >
                          <X className="h-4 w-4" />
                        </button>
                      </div>

                      <div className="font-mono-duty mt-3 grid grid-cols-2 gap-2 text-[11px]">
                        <div className="border border-[var(--hairline)] bg-[var(--bg-base)] px-2.5 py-1.5">
                          <div className="font-structure text-[var(--text-secondary)]">
                            Source / Status
                          </div>
                          <div className="mt-0.5 text-[var(--text-primary)] uppercase">
                            {vision.source ?? "Not recorded"} /{" "}
                            {vision.status ?? "Not recorded"}
                          </div>
                        </div>
                        <div className="border border-[var(--hairline)] bg-[var(--bg-base)] px-2.5 py-1.5">
                          <div className="font-structure text-[var(--text-secondary)]">
                            Model
                          </div>
                          <div className="mt-0.5 text-[var(--text-primary)]">
                            {vision.model ?? <NotRecorded />}
                          </div>
                        </div>
                        <div className="border border-[var(--hairline)] bg-[var(--bg-base)] px-2.5 py-1.5">
                          <div className="font-structure text-[var(--text-secondary)]">
                            Severity / Confidence (Single Call)
                          </div>
                          <div className="mt-0.5 text-[var(--text-primary)]">
                            {vision.severity ?? "Not recorded"} /{" "}
                            {vision.confidence ?? "Not recorded"}
                            {(vision.call_id || vision.called_at) && (
                              <span className="block text-[10px] text-[var(--text-secondary)]">
                                {vision.call_id ? `call ${vision.call_id}` : vision.called_at}
                                {vision.prompt_hash ? ` · ${vision.prompt_hash}` : ""}
                              </span>
                            )}
                          </div>
                        </div>
                        <div className="border border-[var(--hairline)] bg-[var(--bg-base)] px-2.5 py-1.5">
                          <div className="font-structure text-[var(--text-secondary)]">
                            Latency
                          </div>
                          <div className="mt-0.5 text-[var(--text-primary)]">
                            {vision.latency_ms !== null &&
                            vision.latency_ms !== undefined
                              ? `${vision.latency_ms} ms`
                              : <NotRecorded />}
                          </div>
                        </div>
                      </div>

                      <div className="mt-3 border border-[var(--hairline)] bg-[var(--bg-base)] p-3">
                        <div className="font-structure text-[11px] text-[var(--text-secondary)] uppercase">
                          Assessment Summary
                        </div>
                        <p className="font-structure mt-1 text-[13px] leading-[18px] text-[var(--text-primary)]">
                          {vision.summary ?? <NotRecorded />}
                        </p>
                      </div>

                      <div className="mt-2 border border-[var(--hairline)] bg-[var(--bg-base)] p-3">
                        <div className="font-structure text-[11px] text-[var(--text-secondary)] uppercase">
                          Rendered Prompt Sent
                        </div>
                        <pre className="font-mono-duty mt-1 max-h-28 overflow-auto whitespace-pre-wrap text-[11px] text-[var(--text-secondary)]">
                          {vision.prompt ?? "Not recorded"}
                        </pre>
                      </div>
                    </div>
                  </MorphingPopover>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </section>
  );
}

import { ChevronRight } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { AccuracyChart } from "./components/bklit/AccuracyChart";
import { GlowingSparkline } from "./components/bklit/GlowingSparkline";
import { FrameHero } from "./components/FrameHero";
import { HeroField } from "./components/HeroField";
import { SplitFlapText } from "./components/kokonutui/SplitFlapText";
import { NotRecorded } from "./components/kokonutui/surface-card";
import { TextRewind } from "./components/kokonutui/TextRewind";
import { UptimeCard } from "./components/kokonutui/UptimeCard";
import { LayerTimeline } from "./components/LayerTimeline";
import { AnimatedGroup } from "./components/motion-primitives/AnimatedGroup";
import { PrinterScene3D } from "./components/PrinterScene3D";
import { StickyControlBar } from "./components/StickyControlBar";
import { loadDashboardSnapshot } from "./data/runSource";
import { useReducedMotion } from "./hooks/useReducedMotion";
import { cn } from "./lib/utils";

export function resolveRunTransport(run, runtime, activeMode, isSynthetic = false) {
  if (run?.transport) return run.transport;
  if (runtime?.transport) return runtime.transport;
  if (isSynthetic || activeMode === "mock" || activeMode === "software_loop") {
    return "mock";
  }
  return null;
}

export function formatTransportLabel(transport) {
  if (transport === "mock") {
    return "MOCK (MockTransport) — not a printer simulator and not a source of printer measurements.";
  }
  if (transport === "http") {
    return "MOONRAKER (HttpTransport)";
  }
  if (transport === "serial") {
    return "SERIAL (SerialPrinterClient)";
  }
  if (transport) {
    return String(transport).toUpperCase();
  }
  return "Not recorded";
}

function verdictTextClass(verdict) {
  if (verdict === "better") return "text-[var(--verdict-better)]";
  if (verdict === "worse") return "text-[var(--verdict-worse)]";
  if (verdict === "inconclusive") return "text-[var(--verdict-inconclusive)]";
  return "text-[var(--text-secondary)]";
}

function plainEnglishChangeNote(activeLayer) {
  const candidate =
    activeLayer?.plan?.rationale ||
    activeLayer?.vision?.summary ||
    "No plain-English change note was recorded on this layer.";
  // Keep numbers/digits out of the human face note so font duty rosters stay pure.
  return String(candidate).replace(/\d+(?:\.\d+)?/g, "").replace(/\s{2,}/g, " ").trim();
}

function ChapterHeading({ number, title, rightMeta }) {
  return (
    <div className="mb-3 flex flex-wrap items-baseline justify-between gap-4 border-b border-[var(--hairline)] pb-2">
      <div className="flex items-baseline gap-3">
        <span className="font-mono-duty text-[11px] tracking-[0.14em] text-[var(--text-secondary)] uppercase">
          ... {number} {title}
        </span>
      </div>
      {rightMeta && (
        <span className="font-mono-duty text-[11px] text-[var(--text-secondary)]">
          {rightMeta}
        </span>
      )}
    </div>
  );
}

function ChapterField({ label, children }) {
  return (
    <div>
      <dt className="font-structure text-[11px] text-[var(--text-secondary)]">
        {label}
      </dt>
      <dd className="font-mono-duty mt-1 text-[13px] text-[var(--text-primary)]">
        {children}
      </dd>
    </div>
  );
}

export default function App() {
  const reduced = useReducedMotion();
  const [snapshot, setSnapshot] = useState(null);
  const [requestedRunId, setRequestedRunId] = useState(null);
  const [loadError, setLoadError] = useState(null);

  const [selectedLayer, setSelectedLayer] = useState(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [compareMode, setCompareMode] = useState(false);
  const [activeStepIndex, setActiveStepIndex] = useState(null);
  const [machineTick, setMachineTick] = useState(0);

  useEffect(() => {
    let active = true;
    setLoadError(null);
    loadDashboardSnapshot(requestedRunId)
      .then((next) => {
        if (!active) return;
        setSnapshot(next);
        const layers = next.run?.layers ?? [];
        if (layers.length > 0) {
          setSelectedLayer((prev) => {
            if (prev !== null && layers.some((l) => l.layer === prev)) {
              return prev;
            }
            const defectLayer = layers.find(
              (l) => l.vision?.defect_class && l.vision.defect_class !== "clean"
            );
            return (defectLayer ?? layers[layers.length - 1]).layer;
          });
        } else {
          setSelectedLayer(null);
        }
      })
      .catch((err) => {
        if (!active) return;
        setLoadError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      active = false;
    };
  }, [requestedRunId]);

  const handleSelectRun = useCallback((nextRunId) => {
    setIsPlaying(false);
    setCompareMode(false);
    setActiveStepIndex(null);
    setSelectedLayer(null);
    setRequestedRunId(nextRunId);
  }, []);

  const run = snapshot?.run ?? null;
  const layers = useMemo(() => run?.layers ?? [], [run]);
  const maxLayer = useMemo(
    () => (layers.length > 0 ? Math.max(...layers.map((l) => l.layer)) : 30),
    [layers]
  );

  // Locate verified defect -> fix frame pair only when both PNG frames exist on disk.
  const verifiedPair = useMemo(() => {
    const withVerify = layers.find(
      (l) =>
        l.verifier?.before_layer !== undefined &&
        l.verifier?.after_layer !== undefined &&
        l.verifier?.verdict === "better"
    );
    if (!withVerify) return null;
    const beforeObj = layers.find((l) => l.layer === withVerify.verifier.before_layer);
    const afterObj = layers.find((l) => l.layer === withVerify.verifier.after_layer);
    if (beforeObj?.frame?.available && afterObj?.frame?.available) {
      return { before: beforeObj, after: afterObj };
    }
    return null;
  }, [layers]);

  useEffect(() => {
    setMachineTick(0);
    if (reduced || selectedLayer === null) return undefined;
    const timer = setInterval(() => {
      setMachineTick((t) => (t + 1) % 600);
    }, 250);
    return () => clearInterval(timer);
  }, [selectedLayer, reduced]);

  useEffect(() => {
    if (!isPlaying || reduced || layers.length === 0) return undefined;
    const timer = setInterval(() => {
      setSelectedLayer((prev) => {
        const idx = layers.findIndex((entry) => entry.layer === prev);
        const nextIdx = (idx + 1) % layers.length;
        return layers[nextIdx].layer;
      });
    }, 1200);
    return () => clearInterval(timer);
  }, [isPlaying, reduced, layers]);

  useEffect(() => {
    if (!isPlaying) return undefined;
    const onPointerDown = (event) => {
      if (
        event.target instanceof Element &&
        event.target.closest("[data-play-control='true']")
      ) {
        return;
      }
      setIsPlaying(false);
    };
    const onKeyDown = () => setIsPlaying(false);
    window.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [isPlaying]);

  const handleTogglePlay = useCallback(() => {
    if (reduced) return;
    setIsPlaying((v) => !v);
  }, [reduced]);

  const handleToggleWipe = useCallback(() => {
    if (!verifiedPair) return;
    setCompareMode((v) => !v);
  }, [verifiedPair]);

  const handleNextWalkthrough = useCallback(() => {
    setActiveStepIndex((prev) => (prev === null ? 0 : (prev + 1) % 4));
  }, []);

  const activeLayer = useMemo(() => {
    if (layers.length === 0) return null;
    return layers.find((entry) => entry.layer === selectedLayer) ?? layers[0];
  }, [layers, selectedLayer]);

  const printer = activeLayer?.printer_state ?? null;
  const verifier = activeLayer?.verifier ?? null;
  const vision = activeLayer?.vision ?? null;
  const plan = activeLayer?.plan ?? null;
  const execution = activeLayer?.execution ?? null;

  const phase = machineTick * 0.25 + (activeLayer?.layer ?? 0) * 0.65;
  const hotendLive =
    printer?.hotend_temperature !== null &&
    printer?.hotend_temperature !== undefined
      ? printer.hotend_temperature + (reduced ? 0 : 0.08 * Math.sin(phase))
      : null;

  const bedLive =
    printer?.bed_temperature !== null && printer?.bed_temperature !== undefined
      ? printer.bed_temperature + (reduced ? 0 : 0.06 * Math.cos(phase * 0.8))
      : null;

  const printTimeLive =
    printer?.print_time !== null && printer?.print_time !== undefined
      ? printer.print_time + (reduced ? 0 : machineTick * 0.25)
      : null;

  const flowLivePct =
    printer?.extrude_factor !== null && printer?.extrude_factor !== undefined
      ? printer.extrude_factor * 100
      : null;
  const speedLivePct =
    printer?.speed_factor !== null && printer?.speed_factor !== undefined
      ? printer.speed_factor * 100
      : null;

  const formattedScore =
    verifier?.score !== null && verifier?.score !== undefined
      ? `${verifier.score > 0 ? "+" : ""}${verifier.score.toFixed(4)}`
      : null;

  const runsList = snapshot?.runs ?? [];
  const runtime = run?.runtime ?? snapshot?.runtime ?? null;
  const activeMode = run?.mode ?? runtime?.mode ?? null;
  const effectiveTransport = resolveRunTransport(
    run,
    runtime,
    activeMode,
    Boolean(snapshot?.isSynthetic)
  );
  const isMockTransport =
    effectiveTransport === "mock" ||
    Boolean(run?.no_printer) ||
    activeMode === "mock" ||
    activeMode === "software_loop";
  const effectiveGuardThreshold =
    run?.guard_threshold !== undefined && run?.guard_threshold !== null
      ? run.guard_threshold
      : runtime?.guard_threshold !== undefined
        ? runtime.guard_threshold
        : null;
  const effectiveGuardSource =
    activeLayer?.guard?.reason === "scripted_mock_guard"
      ? "scripted_mock_guard"
      : run?.guard_source ?? (activeMode === "mock" ? "scripted_mock_guard" : null);
  const formatGuardThreshold = (val, region) => {
    if (val === null || val === undefined) return null;
    if (typeof val === "number") return val.toFixed(6);
    if (typeof val === "object") {
      const regionVal = region && val[region] !== undefined ? val[region] : null;
      if (typeof regionVal === "number") {
        return `${regionVal.toFixed(6)} (${region})`;
      }
      return JSON.stringify(val);
    }
    return String(val);
  };
  const isRemotePlannerRun =
    run?.planner_source === "remote" ||
    plan?.source === "remote";
  const plannerStatusLabel = run
    ? isRemotePlannerRun
      ? `PLANNER: REAL MODEL (${plan?.model ?? run.planner_model ?? "remote"})`
      : run.planner_source
        ? `PLANNER: CANNED (${plan?.model ?? run.planner_model ?? run.planner_source} · NOT A REAL MODEL)`
        : runtime?.planner_url_configured
          ? `PLANNER URL CONFIGURED (${runtime.planner_model ?? "remote"}) · NO PLAN RECORDED IN RUN`
          : "PLANNER: CANNED (NO PLANNER URL CONFIGURED)"
    : runtime
      ? runtime.planner_url_configured
        ? `PLANNER: REAL MODEL (${runtime.planner_model ?? "remote"})`
        : "PLANNER: CANNED (NO PLANNER URL CONFIGURED)"
      : "PLANNER: NOT RECORDED";

  return (
    <div className="min-h-screen bg-[var(--bg-base)] text-[var(--text-primary)]">
      {/* Top Workstation Header */}
      <header className="border-b border-[var(--hairline)] bg-[var(--bg-base)]">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-4 px-4 py-3 xl:px-6">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="font-structure text-[18px] font-semibold tracking-[-0.02em] text-[var(--text-primary)]">
              GBAC Closed-Loop Workstation
            </h1>
            <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-raised)] px-2 py-0.5 text-[11px] font-semibold tracking-[0.06em] text-[var(--text-primary)] uppercase">
              {snapshot?.isSynthetic
                ? "SYNTHETIC PREVIEW · NOT RECORDED"
                : `MODE: ${activeMode ? activeMode.toUpperCase() : "NOT RECORDED"}`}
            </span>
            <span
              className={cn(
                "font-mono-duty border bg-[var(--bg-raised)] px-2 py-0.5 text-[11px] font-semibold tracking-[0.05em] uppercase",
                isRemotePlannerRun || (!run && runtime?.planner_url_configured)
                  ? "border-[var(--verdict-better)] text-[var(--verdict-better)]"
                  : "border-[var(--hairline-strong)] text-[var(--text-secondary)]"
              )}
            >
              {plannerStatusLabel}
            </span>
            {run && (
              <span className="font-mono-duty border border-[var(--hairline)] bg-[var(--bg-raised)] px-2 py-0.5 text-[10px] tracking-[0.06em] text-[var(--text-secondary)] uppercase">
                Frames: {run.frames_recorded ? "Recorded" : "Not recorded"}
                {run.run_source ? ` · Source: ${String(run.run_source).toUpperCase()}` : ""}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-4 text-[12px]">
            {runsList.length > 0 && (
              <select
                aria-label="Select recorded run"
                value={run?.run_id ?? ""}
                onChange={(e) => handleSelectRun(e.target.value)}
                className="font-mono-duty cursor-pointer border border-[var(--hairline-strong)] bg-[var(--bg-raised)] px-2.5 py-1 text-[11px] text-[var(--accent)] hover:border-[var(--accent)]"
              >
                {runsList.map((entry) => (
                  <option key={entry.run_id} value={entry.run_id}>
                    {entry.run_id} ({entry.frames_recorded ? "frames" : "no frames"})
                  </option>
                ))}
              </select>
            )}

            <span className="font-structure text-[11px] text-[var(--text-secondary)]">
              Outcome:{" "}
              <span className="font-mono-duty text-[var(--text-primary)]">
                {run?.final_outcome ?? "Not recorded"}
              </span>
            </span>
          </div>
        </div>

        {/* Demo & Safety Provenance Banner (visible in UI, backed by configs/envelope.json & backend state) */}
        <div className="border-t border-[var(--hairline)] bg-[var(--bg-raised)]">
          <div className="mx-auto flex max-w-[1440px] flex-wrap items-center gap-x-6 gap-y-1.5 px-4 py-2 text-[11px] text-[var(--text-secondary)] xl:px-6">
            <span>
              <strong className="font-mono-duty text-[var(--text-primary)] uppercase">
                Envelope:
              </strong>{" "}
              configs/envelope.json is an unapproved proposal pending the lab technician (
              {runtime?.envelope_status ??
                "PROPOSED. Not approved by the lab technician. Dry run only until it is signed off."}
              ).
            </span>
            <span>
              <strong className="font-mono-duty text-[var(--text-primary)] uppercase">
                Verifier Tolerances:
              </strong>{" "}
              Verifier tolerances are synthetic (derived from 8x raster flow sweep / scripted oracle, not camera frames).
            </span>
            <span>
              <strong className="font-mono-duty text-[var(--text-primary)] uppercase">
                Transport:
              </strong>{" "}
              {formatTransportLabel(effectiveTransport)}
            </span>
          </div>
        </div>
      </header>

      {/* Pinned Sticky Control Bar (#5) */}
      {activeLayer && (
        <StickyControlBar
          layers={layers}
          totalLayers={maxLayer}
          selectedLayer={activeLayer.layer}
          onSelectLayer={setSelectedLayer}
          isPlaying={isPlaying}
          onTogglePlay={handleTogglePlay}
          canWipe={Boolean(verifiedPair)}
          compareMode={compareMode}
          onToggleWipe={handleToggleWipe}
        />
      )}

      <main className="mx-auto max-w-[1440px] space-y-6 px-4 py-4 xl:px-6 xl:py-6">
        {loadError && (
          <div className="font-mono-duty border border-[var(--verdict-worse)] bg-[var(--verdict-worse-dim)] px-4 py-2 text-[12px] text-[var(--verdict-worse)]">
            API error: {loadError}
          </div>
        )}

        {!snapshot && !loadError ? (
          <div className="font-mono-duty py-20 text-center text-[12px] text-[var(--text-secondary)]">
            Loading run telemetry...
          </div>
        ) : !run || !activeLayer ? (
          <div className="border border-[var(--hairline)] bg-[var(--bg-raised)] p-8 text-center">
            <NotRecorded label="No recorded runs with inspected layers found" />
          </div>
        ) : (
          <>
            {/* HERO BAND with deterministic G-code toolpath HeroField behind Hero only (#6) */}
            <section
              aria-label="Co-hero frame and printer view"
              className="relative overflow-hidden border border-[var(--hairline)] bg-[var(--bg-base)] p-3 xl:p-4"
            >
              <HeroField
                frameUrl={activeLayer.frame?.url}
                frameAvailable={Boolean(activeLayer.frame?.available)}
              />

              <div className="relative z-10 space-y-3">
                <div className="grid min-h-[480px] grid-cols-12 gap-3 xl:gap-4">
                  <div className="col-span-12 h-full min-h-[480px] lg:col-span-6">
                    <FrameHero
                      layerData={activeLayer}
                      verifiedPair={verifiedPair}
                      compareMode={compareMode}
                      highlighted={activeStepIndex === 0}
                      softwareLoop={Boolean(run.software_loop)}
                      plannerSource={run.planner_source ?? null}
                      plannerModel={run.planner_model ?? null}
                    />
                  </div>

                  <div className="col-span-12 h-full min-h-[480px] lg:col-span-6">
                    <PrinterScene3D
                      layerData={activeLayer}
                      layers={layers}
                      onSelectLayer={setSelectedLayer}
                      maxLayer={maxLayer}
                      highlighted={activeStepIndex === 3}
                    />
                  </div>
                </div>

                <LayerTimeline
                  layers={layers}
                  selectedLayer={activeLayer.layer}
                  onSelectLayer={setSelectedLayer}
                />
              </div>
            </section>

            {/* Sole Shantell Sans Human-Face Element on Screen (#3) */}
            <section
              aria-label="Plain-English change note"
              className="flex flex-wrap items-center justify-between gap-4 border-y border-[var(--hairline)] bg-[var(--bg-raised)] px-5 py-3"
            >
              <p className="font-human text-[15px] leading-[22px] text-[var(--text-primary)]">
                {plainEnglishChangeNote(activeLayer)}
              </p>

              <button
                type="button"
                onClick={handleNextWalkthrough}
                className="font-structure inline-flex shrink-0 cursor-pointer items-center gap-1.5 border border-[var(--accent)] bg-[var(--bg-base)] px-3 py-1.5 text-[12px] font-medium text-[var(--accent)] hover:bg-[var(--accent-dim)]"
              >
                <span>
                  {activeStepIndex === null
                    ? "Walk Decision Loop"
                    : "Next Chapter"}
                </span>
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </section>

            {/* 4 Numbered Decision Loop Chapters Top-to-Bottom (#4) */}
            <AnimatedGroup className="space-y-4">
              {/* 01 VISION SAW */}
              <article
                key="ch-01"
                className={cn(
                  "border bg-[var(--bg-raised)] px-5 py-4 transition-colors",
                  activeStepIndex === 0
                    ? "border-[var(--accent)]"
                    : "border-[var(--hairline)]"
                )}
              >
                <ChapterHeading
                  number="01"
                  title="VISION SAW"
                  rightMeta={`L${String(activeLayer.layer).padStart(2, "0")} · ${
                    effectiveGuardSource === "scripted_mock_guard"
                      ? `guard: not applied - scripted mock guard${
                          effectiveGuardThreshold !== null
                            ? ` (config: ${formatGuardThreshold(effectiveGuardThreshold, vision?.region)})`
                            : ""
                        }`
                      : effectiveGuardThreshold !== null
                        ? `guard threshold: ${formatGuardThreshold(effectiveGuardThreshold, vision?.region)}`
                        : "guard threshold: unset"
                  }`}
                />
                <dl className="grid grid-cols-2 gap-4 md:grid-cols-6">
                  <ChapterField label="Primary class & source">
                    <span className="flex flex-wrap items-center gap-2 font-semibold">
                      <TextRewind text={vision?.defect_class ?? null} />
                      <span className="border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[12px] font-semibold text-[var(--text-primary)] uppercase">
                        VISION: {vision?.source ? vision.source.toUpperCase() : "NOT_RECORDED"}
                        {vision?.model ? ` (${vision.model})` : ""}
                      </span>
                      {(run.planner_source || plan?.source || plan?.model) && (() => {
                        const effPSrc =
                          plan?.source ??
                          run.planner_source ??
                          null;
                        const effPMod = plan?.model ?? run.planner_model;
                        const isRemote = effPSrc === "remote";
                        return (
                          <span
                            className={cn(
                              "border bg-[var(--bg-base)] px-1.5 py-0.5 text-[11px] font-semibold uppercase",
                              isRemote
                                ? "border-[var(--verdict-better)] text-[var(--verdict-better)]"
                                : "border-[var(--hairline-strong)] text-[var(--text-secondary)]"
                            )}
                          >
                            PLANNER:{" "}
                            {isRemote
                              ? `REAL (${effPMod ?? "remote"})`
                              : effPSrc
                                ? `CANNED (${effPMod ?? effPSrc})`
                                : "NOT_RECORDED"}
                          </span>
                        );
                      })()}
                      {run.software_loop && (
                        <span className="border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[11px] font-semibold text-[var(--text-primary)] uppercase">
                          SOFTWARE LOOP - NO PRINTER
                        </span>
                      )}
                      {vision?.job_context === false ? (
                        <span className="border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[11px] font-semibold text-[var(--text-primary)] uppercase">
                          PIXELS ONLY · NO JOB CONTEXT
                        </span>
                      ) : vision?.job_context === true ? (
                        <span className="border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[11px] font-semibold text-[var(--text-secondary)] uppercase">
                          JOB CONTEXT ATTACHED
                        </span>
                      ) : null}
                    </span>
                  </ChapterField>
                  <ChapterField label="Status / Model">
                    <span className="uppercase">
                      {vision?.status ?? "Not recorded"}
                    </span>{" "}
                    <span className="text-[var(--text-secondary)]">
                      ({vision?.model ?? "Not recorded"}
                      {vision?.prompt_hash ? ` · ${vision.prompt_hash}` : ""})
                    </span>
                  </ChapterField>
                  <ChapterField label="Region">
                    {vision?.region ?? <NotRecorded />}
                  </ChapterField>
                  <ChapterField label="Severity / Conf (Call)">
                    <span>
                      {vision?.severity ?? "Not recorded"} /{" "}
                      {vision?.confidence ?? "Not recorded"}
                    </span>
                    {vision?.severity && (vision?.call_id || vision?.called_at) && (
                      <span className="block text-[10px] text-[var(--text-secondary)]">
                        {vision.call_id ? `call ${vision.call_id}` : `at ${vision.called_at}`}
                      </span>
                    )}
                  </ChapterField>
                  <ChapterField label="Latency">
                    {vision?.latency_ms !== null && vision?.latency_ms !== undefined ? (
                      `${vision.latency_ms} ms`
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Frame file">
                    {activeLayer.frame?.available ? (
                      `${activeLayer.layer}.png`
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                </dl>

                {activeLayer.guard && (
                  <div className="mt-4 border-t border-[var(--hairline)] pt-3">
                    <div className="font-mono-duty mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                      <span className="tracking-[0.06em] text-[var(--text-secondary)] uppercase">
                        Pre-Execution Measurement Guard
                      </span>
                      <span
                        className={cn(
                          "font-semibold uppercase",
                          activeLayer.guard.allowed
                            ? "text-[var(--verdict-better)]"
                            : "text-[var(--verdict-worse)]"
                        )}
                      >
                        {activeLayer.guard.allowed
                          ? `ALLOWED → ${activeLayer.guard.route ?? "plan"}`
                          : `REFUSED (${activeLayer.guard.failed_check ?? "blocked"}) → ${activeLayer.guard.route ?? "escalate"}`}
                      </span>
                    </div>
                    <dl className="grid grid-cols-2 gap-4 md:grid-cols-5">
                      <ChapterField label="Vision claim vs measurement">
                        <span>
                          {activeLayer.guard.defect_class ?? "Not recorded"}
                        </span>{" "}
                        <span className="text-[var(--text-secondary)]">
                          vs{" "}
                          {activeLayer.guard.roughness !== null &&
                          activeLayer.guard.roughness !== undefined
                            ? `R=${activeLayer.guard.roughness.toFixed(6)}`
                            : "Not recorded"}
                        </span>
                      </ChapterField>
                      <ChapterField label="Threshold (config)">
                        {activeLayer.guard.reason === "scripted_mock_guard" ||
                        effectiveGuardSource === "scripted_mock_guard" ? (
                          <span className="text-[var(--text-secondary)]">
                            not applied - scripted mock guard
                            {effectiveGuardThreshold !== null
                              ? ` (configured: ${formatGuardThreshold(effectiveGuardThreshold, activeLayer.guard.region)})`
                              : ""}
                          </span>
                        ) : activeLayer.guard.threshold_used !== null &&
                          activeLayer.guard.threshold_used !== undefined ? (
                          activeLayer.guard.threshold_used.toFixed(6)
                        ) : effectiveGuardThreshold !== null ? (
                          formatGuardThreshold(
                            effectiveGuardThreshold,
                            activeLayer.guard.region
                          )
                        ) : (
                          <NotRecorded label="Unset" />
                        )}
                      </ChapterField>
                      <ChapterField label="Dark gap fraction">
                        {activeLayer.guard.dark_gap_fraction !== null &&
                        activeLayer.guard.dark_gap_fraction !== undefined ? (
                          `${(activeLayer.guard.dark_gap_fraction * 100).toFixed(2)}%`
                        ) : (
                          <NotRecorded />
                        )}
                      </ChapterField>
                      <ChapterField label="Ref delta">
                        {activeLayer.guard.delta_roughness !== null &&
                        activeLayer.guard.delta_roughness !== undefined ? (
                          `ΔR ${activeLayer.guard.delta_roughness >= 0 ? "+" : ""}${activeLayer.guard.delta_roughness.toFixed(6)}${
                            activeLayer.guard.reference_layer !== null &&
                            activeLayer.guard.reference_layer !== undefined
                              ? ` (vs L${String(activeLayer.guard.reference_layer).padStart(2, "0")})`
                              : ""
                          }`
                        ) : (
                          <NotRecorded />
                        )}
                      </ChapterField>
                      <ChapterField label="Guard reason">
                        <span className="text-[11px] text-[var(--text-secondary)]">
                          {activeLayer.guard.reason ?? <NotRecorded />}
                        </span>
                      </ChapterField>
                    </dl>
                  </div>
                )}
              </article>

              {/* 02 PLANNER PROPOSED */}
              <article
                key="ch-02"
                className={cn(
                  "border bg-[var(--bg-raised)] px-5 py-4 transition-colors",
                  activeStepIndex === 1
                    ? "border-[var(--accent)]"
                    : "border-[var(--hairline)]"
                )}
              >
                <ChapterHeading
                  number="02"
                  title="PLANNER PROPOSED"
                  rightMeta={plan?.plan_id ?? "Not recorded"}
                />
                <dl className="grid grid-cols-2 gap-4 md:grid-cols-5">
                  <ChapterField label="Decision">
                    <TextRewind text={plan?.decision ?? null} />
                  </ChapterField>
                  <ChapterField label="Proposed G-code">
                    {plan?.commands?.length ? (
                      plan.commands.join(", ")
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Fix layer">
                    {plan?.fix_layer !== null && plan?.fix_layer !== undefined ? (
                      `L${String(plan.fix_layer).padStart(2, "0")}`
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Source / Model">
                    {plan?.model ? (
                      <span>
                        <span
                          className={cn(
                            "font-semibold uppercase",
                            (plan.source ?? run.planner_source) === "remote"
                              ? "text-[var(--verdict-better)]"
                              : "text-[var(--text-secondary)]"
                          )}
                        >
                          {(plan.source ?? run.planner_source) === "remote"
                            ? `REAL (${plan.model})`
                            : `CANNED (${plan.source ?? run.planner_source ?? plan.model})`}
                        </span>{" "}
                        <span className="text-[var(--text-secondary)]">
                          ({plan.model}
                          {plan.prompt_hash ? ` · ${plan.prompt_hash}` : ""})
                        </span>
                      </span>
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Gate route">
                    {activeLayer.gate?.route ?? <NotRecorded />}
                  </ChapterField>
                </dl>
              </article>

              {/* 03 VALIDATOR DECIDED */}
              <article
                key="ch-03"
                className={cn(
                  "border bg-[var(--bg-raised)] px-5 py-4 transition-colors",
                  activeStepIndex === 2
                    ? "border-[var(--accent)]"
                    : "border-[var(--hairline)]"
                )}
              >
                <ChapterHeading
                  number="03"
                  title="VALIDATOR DECIDED"
                  rightMeta={plan?.plan_id ?? "Not recorded"}
                />
                <dl className="grid grid-cols-1 gap-4 md:grid-cols-3">
                  <ChapterField label="Allowance">
                    {plan?.allowed === true ? (
                      <span className="text-[var(--verdict-better)]">allowed</span>
                    ) : plan?.allowed === false ? (
                      <span className="text-[var(--verdict-worse)]">refused</span>
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Failed rule">
                    {plan?.failed_rule ?? <NotRecorded />}
                  </ChapterField>
                  <ChapterField label="Reason">
                    {plan?.failed_reason ?? <NotRecorded />}
                  </ChapterField>
                </dl>
              </article>

              {/* 04 COMMAND SENT */}
              <article
                key="ch-04"
                className={cn(
                  "border bg-[var(--bg-raised)] px-5 py-4 transition-colors",
                  activeStepIndex === 3
                    ? "border-[var(--accent)]"
                    : "border-[var(--hairline)]"
                )}
              >
                <ChapterHeading
                  number="04"
                  title="COMMAND SENT"
                  rightMeta={
                    execution?.withheld
                      ? "Withheld"
                      : activeLayer.command_sent?.length
                        ? "Dispatched"
                        : "Not recorded"
                  }
                />
                <dl className="grid grid-cols-1 gap-4 md:grid-cols-3">
                  <ChapterField label="Command transmitted">
                    {Array.isArray(activeLayer.command_sent) &&
                    activeLayer.command_sent.length > 0 ? (
                      activeLayer.command_sent.join(", ")
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Withheld commands">
                    {execution?.withheld_commands?.length ? (
                      execution.withheld_commands.join(", ")
                    ) : (
                      <NotRecorded />
                    )}
                  </ChapterField>
                  <ChapterField label="Captured at">
                    {activeLayer.captured_at ?? <NotRecorded />}
                  </ChapterField>
                </dl>
              </article>

              {/* Supporting Measurement Chapters (flat, sharp, warm tokens) */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
                <article
                  key="ch-05"
                  className="border border-[var(--hairline)] bg-[var(--bg-raised)] px-5 py-4"
                >
                  <ChapterHeading
                    number="05"
                    title="VERIFIER SCORE"
                    rightMeta={
                      verifier
                        ? `L${verifier.before_layer}→L${verifier.after_layer}`
                        : "Not recorded"
                    }
                  />
                  <div className="space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      {verifier?.verdict ? (
                        <span
                          className={cn(
                            "font-mono-duty text-[12px] font-semibold uppercase",
                            verdictTextClass(verifier.verdict)
                          )}
                        >
                          <TextRewind text={verifier.verdict} />
                        </span>
                      ) : (
                        <NotRecorded />
                      )}

                      <div>
                        {formattedScore !== null ? (
                          <SplitFlapText
                            text={formattedScore}
                            className="text-[14px] text-[var(--text-primary)]"
                          />
                        ) : (
                          <NotRecorded />
                        )}
                      </div>
                    </div>

                    <GlowingSparkline
                      layers={layers}
                      selectedLayer={activeLayer.layer}
                      onSelectLayer={setSelectedLayer}
                    />

                    <div className="font-mono-duty flex justify-between border-t border-[var(--hairline)] pt-2 text-[11px] text-[var(--text-secondary)]">
                      <span>
                        Tol:{" "}
                        {verifier?.tolerance_used !== null &&
                        verifier?.tolerance_used !== undefined
                          ? String(verifier.tolerance_used)
                          : "Not recorded"}
                      </span>
                      <span>Zone: {verifier?.region ?? "Not recorded"}</span>
                    </div>
                  </div>
                </article>

                <article
                  key="ch-06"
                  className="border border-[var(--hairline)] bg-[var(--bg-raised)] px-5 py-4"
                >
                  <ChapterHeading
                    number="06"
                    title="PRINTER STATE"
                    rightMeta={
                      isMockTransport
                        ? `SIMULATED · ${printer?.state ?? "Not recorded"}`
                        : printer?.state ?? "Not recorded"
                    }
                  />
                  <UptimeCard
                    layers={layers}
                    selectedLayer={activeLayer.layer}
                    printerState={printer}
                    hotendLive={hotendLive}
                    bedLive={bedLive}
                    printTimeLive={printTimeLive}
                    flowLivePct={flowLivePct}
                    speedLivePct={speedLivePct}
                    onSelectLayer={setSelectedLayer}
                    isSimulated={isMockTransport}
                  />
                </article>

                <article
                  key="ch-07"
                  className="border border-[var(--hairline)] bg-[var(--bg-raised)] px-5 py-4"
                >
                  <ChapterHeading
                    number="07"
                    title="ACCURACY MANIFEST"
                    rightMeta="Ground Truth"
                  />
                  <AccuracyChart accuracy={snapshot.accuracy} />
                </article>
              </div>
            </AnimatedGroup>
          </>
        )}
      </main>
    </div>
  );
}

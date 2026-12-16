import { AlertTriangle } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AllLayersReportPage } from "./components/AllLayersReportPage";
import { AccuracyChart } from "./components/bklit/AccuracyChart";
import { LayerDetailsPanel } from "./components/LayerDetailsPanel";
import { LogsPanel } from "./components/LogsPanel";
import { TelemetryPanel } from "./components/TelemetryPanel";
import { WorkstationHeader } from "./components/WorkstationHeader";
import { loadDashboardSnapshot } from "./data/runSource";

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

function readLocationState() {
  if (typeof window === "undefined") {
    return { isReport: false, runId: null, layer: null };
  }
  const params = new URLSearchParams(window.location.search);
  const runId = params.get("run");
  const layerRaw = params.get("layer");
  const layer =
    layerRaw !== null && layerRaw !== "" && Number.isFinite(Number(layerRaw))
      ? Number(layerRaw)
      : null;
  const isReport = window.location.pathname.startsWith("/report");
  return { isReport, runId, layer };
}

export default function App() {
  const initialLoc = useMemo(() => readLocationState(), []);
  const [isReportRoute, setIsReportRoute] = useState(initialLoc.isReport);
  const [snapshot, setSnapshot] = useState(null);
  const [requestedRunId, setRequestedRunId] = useState(initialLoc.runId);
  const [selectedLayer, setSelectedLayer] = useState(initialLoc.layer);
  const [followLatest, setFollowLatest] = useState(initialLoc.layer === null);
  const followLatestRef = useRef(initialLoc.layer === null);
  const [loadError, setLoadError] = useState(null);
  const [autoPoll] = useState(true);

  useEffect(() => {
    followLatestRef.current = followLatest;
  }, [followLatest]);

  useEffect(() => {
    const onPopState = () => {
      const next = readLocationState();
      setIsReportRoute(next.isReport);
      setRequestedRunId(next.runId);
      setSelectedLayer(next.layer);
      const shouldFollow = next.layer === null;
      setFollowLatest(shouldFollow);
      followLatestRef.current = shouldFollow;
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const applySnapshot = useCallback((next) => {
    setLoadError(null);
    setSnapshot(next);
    const nextLayers = next.run?.layers ?? [];
    if (nextLayers.length === 0) {
      setSelectedLayer(null);
      return;
    }
    const latestLayer = nextLayers[nextLayers.length - 1].layer;
    setSelectedLayer((prev) => {
      if (followLatestRef.current) {
        return latestLayer;
      }
      if (prev !== null && nextLayers.some((l) => l.layer === prev)) {
        return prev;
      }
      return latestLayer;
    });
  }, []);

  const fetchSnapshot = useCallback(
    async (runIdToLoad) => {
      try {
        const next = await loadDashboardSnapshot(runIdToLoad, { includeAccuracy: true });
        applySnapshot(next);
      } catch (err) {
        setLoadError(err instanceof Error ? err.message : String(err));
      }
    },
    [applySnapshot]
  );

  useEffect(() => {
    let active = true;
    loadDashboardSnapshot(requestedRunId, { includeAccuracy: true })
      .then((next) => {
        if (!active) return;
        applySnapshot(next);
      })
      .catch((err) => {
        if (!active) return;
        setLoadError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      active = false;
    };
  }, [requestedRunId, applySnapshot]);

  useEffect(() => {
    if (!autoPoll) return undefined;
    const timer = setInterval(() => {
      fetchSnapshot(requestedRunId);
    }, 3000);
    return () => clearInterval(timer);
  }, [autoPoll, fetchSnapshot, requestedRunId]);

  const run = snapshot?.run ?? null;
  const runtime = run?.runtime ?? snapshot?.runtime ?? null;
  const runsList = snapshot?.runs ?? [];
  const layers = useMemo(() => run?.layers ?? [], [run]);

  const activeLayer = useMemo(() => {
    if (layers.length === 0) return null;
    return (
      layers.find((entry) => entry.layer === selectedLayer) ??
      layers[layers.length - 1]
    );
  }, [layers, selectedLayer]);

  useEffect(() => {
    if (typeof window === "undefined" || !run?.run_id) return;
    const params = new URLSearchParams(window.location.search);
    params.set("run", run.run_id);
    if (
      !isReportRoute &&
      !followLatest &&
      activeLayer?.layer !== undefined &&
      activeLayer?.layer !== null
    ) {
      params.set("layer", String(activeLayer.layer));
    } else {
      params.delete("layer");
    }
    const targetPath = isReportRoute ? "/report/" : "/";
    const nextUrl = `${targetPath}?${params.toString()}`;
    if (window.location.pathname + window.location.search !== nextUrl) {
      window.history.replaceState(null, "", nextUrl);
    }
  }, [isReportRoute, followLatest, run?.run_id, activeLayer?.layer]);

  const handleSelectRun = useCallback((nextRunId) => {
    followLatestRef.current = true;
    setFollowLatest(true);
    setSelectedLayer(null);
    setRequestedRunId(nextRunId);
  }, []);

  const handleSelectLayer = useCallback(
    (nextLayer) => {
      const latestLayer =
        layers.length > 0 ? layers[layers.length - 1].layer : null;
      const atLatest = latestLayer !== null && nextLayer === latestLayer;
      followLatestRef.current = atLatest;
      setFollowLatest(atLatest);
      setSelectedLayer(nextLayer);
    },
    [layers]
  );

  const handleFollowLatest = useCallback(() => {
    followLatestRef.current = true;
    setFollowLatest(true);
    if (layers.length > 0) {
      setSelectedLayer(layers[layers.length - 1].layer);
    }
  }, [layers]);

  const reportHref = run?.run_id
    ? `/report/?run=${encodeURIComponent(run.run_id)}`
    : "/report/";

  const handleOpenReportPage = useCallback(() => {
    if (typeof window !== "undefined") {
      window.history.pushState(null, "", reportHref);
      window.scrollTo({ top: 0 });
    }
    setIsReportRoute(true);
  }, [reportHref]);

  const handleBackToWorkstation = useCallback(
    (layerOverride = null) => {
      if (layerOverride !== null) {
        const latestLayer =
          layers.length > 0 ? layers[layers.length - 1].layer : null;
        const atLatest = latestLayer !== null && layerOverride === latestLayer;
        followLatestRef.current = atLatest;
        setFollowLatest(atLatest);
        setSelectedLayer(layerOverride);
      } else {
        followLatestRef.current = true;
        setFollowLatest(true);
      }
      if (typeof window !== "undefined" && run?.run_id) {
        const params = new URLSearchParams();
        params.set("run", run.run_id);
        const targetLayer = layerOverride ?? activeLayer?.layer;
        if (targetLayer !== undefined && targetLayer !== null) {
          params.set("layer", String(targetLayer));
        }
        window.history.pushState(null, "", `/?${params.toString()}`);
        window.scrollTo({ top: 0 });
      }
      setIsReportRoute(false);
    },
    [run?.run_id, activeLayer?.layer, layers]
  );

  const activeMode = run?.mode ?? runtime?.mode ?? null;
  const effectiveTransport = resolveRunTransport(
    run,
    runtime,
    activeMode,
    Boolean(snapshot?.isSynthetic)
  );
  const safetyFlags = run?.summary?.safety_flags ?? [];
  const hasSafetyAlert =
    run?.final_outcome === "safety_flag" ||
    run?.final_outcome === "human_flagged" ||
    safetyFlags.length > 0 ||
    Boolean(activeLayer?.human_flag);

  const isHttpError =
    typeof loadError === "string" && /returned HTTP \d+/.test(loadError);

  return (
    <div className="min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      <a
        href="#main-workstation"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-md focus:bg-sky-500 focus:px-3 focus:py-1.5 focus:text-sm focus:font-semibold focus:text-slate-950"
      >
        Skip to main content
      </a>

      <WorkstationHeader
        run={run}
        runtime={runtime}
        runsList={runsList}
        activeLayer={activeLayer}
        layers={layers}
        onSelectRun={handleSelectRun}
        onSelectLayer={handleSelectLayer}
        followLatest={followLatest}
        onFollowLatest={handleFollowLatest}
        showLayerProgress={!isReportRoute}
      />

      <main
        id="main-workstation"
        className="mx-auto max-w-[1600px] space-y-4 p-4 xl:p-6"
      >
        {loadError && (
          <div
            role="status"
            aria-live="polite"
            className="flex items-center gap-2.5 rounded-lg border border-rose-500/40 bg-rose-500/12 px-4 py-2.5 text-[13px] text-rose-200"
          >
            <AlertTriangle
              aria-hidden="true"
              className="h-4 w-4 shrink-0 text-rose-400"
            />
            <span>
              {isHttpError ? (
                <>
                  GBAC API returned an error (<span translate="no">{loadError}</span>). Check{" "}
                  <code translate="no" className="font-mono-tabular">
                    runs/
                  </code>{" "}
                  audit logs or API output.
                </>
              ) : (
                <>
                  Unable to reach local GBAC API (<span translate="no">{loadError}</span>). Verify{" "}
                  <code translate="no" className="font-mono-tabular">
                    python -m gbac.api
                  </code>{" "}
                  is running on port 8765.
                </>
              )}
            </span>
          </div>
        )}

        {run?.audit_truncated && (
          <div
            role="status"
            aria-live="polite"
            className="flex items-center gap-2.5 rounded-lg border border-amber-500/40 bg-amber-500/12 px-4 py-2 text-[12.5px] text-amber-200"
          >
            <AlertTriangle
              aria-hidden="true"
              className="h-4 w-4 shrink-0 text-amber-400"
            />
            <span>
              Skipped {run.corrupt_lines} truncated/corrupt line(s) in{" "}
              <code translate="no" className="font-mono-tabular">
                audit.jsonl
              </code>{" "}
              while loading this run.
            </span>
          </div>
        )}

        {hasSafetyAlert && (
          <div
            role="status"
            aria-live="polite"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/45 bg-rose-500/15 px-4 py-2.5 text-[13px] text-rose-200"
          >
            <div className="flex items-center gap-2.5">
              <AlertTriangle
                aria-hidden="true"
                className="h-4 w-4 shrink-0 text-rose-400"
              />
              <span>
                <strong>Safety / Human Flag Active:</strong>{" "}
                {activeLayer?.human_flag?.reason ??
                  (safetyFlags.length > 0
                    ? safetyFlags.join(", ")
                    : "Print halted pending operator review.")}
              </span>
            </div>
            <span className="font-mono-tabular text-[11.5px] text-rose-300">
              Transport: {formatTransportLabel(effectiveTransport)}
            </span>
          </div>
        )}

        {!snapshot && !loadError ? (
          <div
            aria-live="polite"
            className="font-mono-tabular rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] py-24 text-center text-[13px] text-[var(--text-secondary)]"
          >
            Loading GBAC workstation telemetry…
          </div>
        ) : !run || !activeLayer ? (
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-panel)] px-6 py-20 text-center">
            <h2 className="text-[15px] font-semibold text-[var(--text-primary)]">
              {run
                ? `Run ${run.run_id} has no inspected layers yet`
                : "No recorded runs with inspected layers found"}
            </h2>
            <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
              {run ? (
                "Waiting for the first layer inspection checkpoint to be written."
              ) : (
                <>
                  Start a GBAC inspection run under{" "}
                  <code translate="no" className="font-mono-tabular">
                    runs/
                  </code>{" "}
                  to inspect layer telemetry and model verdicts.
                </>
              )}
            </p>
          </div>
        ) : isReportRoute ? (
          <AllLayersReportPage
            run={run}
            layers={layers}
            accuracy={snapshot?.accuracy ?? null}
            transport={effectiveTransport}
            onBackToWorkstation={() => handleBackToWorkstation(null)}
            onNavigateToLayer={(layerNum) => handleBackToWorkstation(layerNum)}
          />
        ) : (
          <div className="space-y-4 xl:space-y-5">
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 xl:gap-5">
              <div className="min-w-0 lg:col-span-7">
                <LayerDetailsPanel
                  run={run}
                  layers={layers}
                  activeLayer={activeLayer}
                  onSelectLayer={handleSelectLayer}
                  reportHref={reportHref}
                  onOpenReportPage={handleOpenReportPage}
                />
              </div>

              <div className="flex min-w-0 flex-col gap-4 lg:col-span-5 xl:gap-5">
                <TelemetryPanel
                  activeLayer={activeLayer}
                  transport={effectiveTransport}
                />
                <LogsPanel
                  logs={run.logs}
                  activeLayerNum={activeLayer.layer}
                  followLatest={followLatest}
                />
              </div>
            </div>

            <AccuracyChart accuracy={snapshot?.accuracy ?? null} />
          </div>
        )}
      </main>
    </div>
  );
}

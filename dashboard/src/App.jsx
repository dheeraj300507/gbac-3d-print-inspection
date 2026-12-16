import { AlertTriangle } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { AllLayersReportPage } from "./components/AllLayersReportPage";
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
  const [loadError, setLoadError] = useState(null);
  const [autoPoll] = useState(true);

  useEffect(() => {
    const onPopState = () => {
      const next = readLocationState();
      setIsReportRoute(next.isReport);
      setRequestedRunId(next.runId);
      setSelectedLayer(next.layer);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const fetchSnapshot = useCallback(async (runIdToLoad) => {
    try {
      const next = await loadDashboardSnapshot(runIdToLoad);
      setLoadError(null);
      setSnapshot(next);
      const nextLayers = next.run?.layers ?? [];
      if (nextLayers.length > 0) {
        setSelectedLayer((prev) => {
          if (prev !== null && nextLayers.some((l) => l.layer === prev)) {
            return prev;
          }
          return nextLayers[nextLayers.length - 1].layer;
        });
      } else {
        setSelectedLayer(null);
      }
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    let active = true;
    loadDashboardSnapshot(requestedRunId)
      .then((next) => {
        if (!active) return;
        setLoadError(null);
        setSnapshot(next);
        const nextLayers = next.run?.layers ?? [];
        if (nextLayers.length > 0) {
          setSelectedLayer((prev) => {
            if (prev !== null && nextLayers.some((l) => l.layer === prev)) {
              return prev;
            }
            return nextLayers[nextLayers.length - 1].layer;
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
    if (!isReportRoute && activeLayer?.layer !== undefined && activeLayer?.layer !== null) {
      params.set("layer", String(activeLayer.layer));
    } else {
      params.delete("layer");
    }
    const targetPath = isReportRoute ? "/report/" : "/";
    const nextUrl = `${targetPath}?${params.toString()}`;
    if (window.location.pathname + window.location.search !== nextUrl) {
      window.history.replaceState(null, "", nextUrl);
    }
  }, [isReportRoute, run?.run_id, activeLayer?.layer]);

  const handleSelectRun = useCallback((nextRunId) => {
    setSelectedLayer(null);
    setRequestedRunId(nextRunId);
  }, []);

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
        setSelectedLayer(layerOverride);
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
    [run?.run_id, activeLayer?.layer]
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
        onSelectLayer={setSelectedLayer}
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
              Unable to reach local GBAC API (<span translate="no">{loadError}</span>). Verify{" "}
              <code translate="no" className="font-mono-tabular">
                python -m gbac.api
              </code>{" "}
              is running on port 8765.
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
              No recorded runs with inspected layers found
            </h2>
            <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
              Start a GBAC inspection run under{" "}
              <code translate="no" className="font-mono-tabular">
                runs/
              </code>{" "}
              to inspect layer telemetry and model verdicts.
            </p>
          </div>
        ) : isReportRoute ? (
          <AllLayersReportPage
            run={run}
            layers={layers}
            onBackToWorkstation={() => handleBackToWorkstation(null)}
            onNavigateToLayer={(layerNum) => handleBackToWorkstation(layerNum)}
          />
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 xl:gap-5">
            <div className="min-w-0 lg:col-span-7">
              <LayerDetailsPanel
                run={run}
                layers={layers}
                activeLayer={activeLayer}
                onSelectLayer={setSelectedLayer}
                reportHref={reportHref}
                onOpenReportPage={handleOpenReportPage}
              />
            </div>

            <div className="flex min-w-0 flex-col gap-4 lg:col-span-5 xl:gap-5">
              <TelemetryPanel
                activeLayer={activeLayer}
                autoPoll={autoPoll}
              />
              <LogsPanel
                logs={run.logs}
                activeLayerNum={activeLayer.layer}
                autoPoll={autoPoll}
              />
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

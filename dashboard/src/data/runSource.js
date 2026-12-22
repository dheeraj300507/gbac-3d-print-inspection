/**
 * Single switchable data source module for the GBAC dashboard.
 * Flipping `USE_FAKE_DATA` switches between offline synthetic fixture data and
 * the live read-only local API (`/api/runs`, `/api/runs/{id}`, `/api/accuracy`)
 * without touching any presentation components.
 */

export const USE_FAKE_DATA = false;

function buildSyntheticFrameDataUrl({
  layer,
  flowPct,
  defectClass,
  region,
  verdict,
}) {
  const width = 960;
  const height = 720;
  const partSize = 380;
  const partX = (width - partSize) / 2;
  const partY = (height - partSize) / 2;

  const lineStroke = flowPct < 90 ? 4.5 : flowPct > 100 ? 7.2 : 6.2;
  const lineOpacity = flowPct < 90 ? 0.58 : 0.88;

  const lines = [];
  const step = 16;
  for (let offset = 18; offset < partSize - 14; offset += step) {
    const x1 = partX + 14;
    const x2 = partX + partSize - 14;
    const y = partY + offset;

    if (defectClass === "under_extrusion" && offset > 125 && offset < 255) {
      const midLeft = partX + partSize * 0.34;
      const midRight = partX + partSize * 0.66;
      lines.push(
        `<line x1="${x1}" y1="${y}" x2="${midLeft}" y2="${y}" stroke="#d4d4d8" stroke-width="${lineStroke}" stroke-opacity="${lineOpacity}" stroke-linecap="round"/>`
      );
      lines.push(
        `<line x1="${midLeft + 18}" y1="${y}" x2="${midRight - 18}" y2="${y}" stroke="#a1a1aa" stroke-width="${lineStroke * 0.55}" stroke-dasharray="10 14" stroke-opacity="0.55" stroke-linecap="round"/>`
      );
      lines.push(
        `<line x1="${midRight}" y1="${y}" x2="${x2}" y2="${y}" stroke="#d4d4d8" stroke-width="${lineStroke}" stroke-opacity="${lineOpacity}" stroke-linecap="round"/>`
      );
    } else if (verdict === "better" && offset > 125 && offset < 255) {
      lines.push(
        `<line x1="${x1}" y1="${y}" x2="${x2}" y2="${y}" stroke="#e4e4e7" stroke-width="${lineStroke + 0.5}" stroke-opacity="0.92" stroke-linecap="round"/>`
      );
    } else {
      lines.push(
        `<line x1="${x1}" y1="${y}" x2="${x2}" y2="${y}" stroke="#d4d4d8" stroke-width="${lineStroke}" stroke-opacity="${lineOpacity}" stroke-linecap="round"/>`
      );
    }
  }

  const regionMarker =
    region === "center"
      ? `<rect x="${partX + partSize / 3}" y="${partY + partSize / 3}" width="${partSize / 3}" height="${partSize / 3}" fill="none" stroke="rgba(250,250,250,0.08)" stroke-dasharray="4 4"/>`
      : "";

  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">
    <defs>
      <pattern id="bedgrid" width="40" height="40" patternUnits="userSpaceOnUse">
        <path d="M 40 0 L 0 0 0 40" fill="none" stroke="#18181b" stroke-width="1"/>
      </pattern>
    </defs>
    <rect width="${width}" height="${height}" fill="#0c0c0f"/>
    <rect x="60" y="40" width="${width - 120}" height="${height - 80}" fill="url(#bedgrid)" stroke="#27272a" stroke-width="1.5"/>
    <rect x="${partX}" y="${partY}" width="${partSize}" height="${partSize}" rx="4" fill="#141418" stroke="#e4e4e7" stroke-width="5"/>
    <rect x="${partX + 8}" y="${partY + 8}" width="${partSize - 16}" height="${partSize - 16}" rx="2" fill="none" stroke="#a1a1aa" stroke-width="3"/>
    ${lines.join("\n")}
    ${regionMarker}
    <text x="80" y="72" fill="#52525b" font-family="ui-monospace, monospace" font-size="13" letter-spacing="1.5">SYNTHETIC TOP-DOWN FRAME · LAYER ${String(layer).padStart(3, "0")} · 8X RASTER PREVIEW</text>
  </svg>`;

  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
}

const FAKE_RUN = {
  run_id: "synthetic_run_neptune4_demo",
  is_synthetic: true,
  frames_recorded: true,
  started_at: "2026-12-11T10:21:17+05:30",
  mode: "synthetic_preview",
  final_outcome: "completed",
  printer_specs: {
    name: "Elegoo Neptune 4 Class",
    bed_mm: [225, 225, 265],
    nozzle_mm: 0.4,
    layer_height_mm: 0.2,
  },
  layers: [
    {
      layer: 5,
      captured_at: "2026-12-11T10:21:17+05:30",
      frame: {
        available: true,
        synthetic: true,
        status: "synthetic",
        source: "synthetic_generator",
        url: buildSyntheticFrameDataUrl({
          layer: 5,
          flowPct: 100,
          defectClass: "clean",
          region: "full",
          verdict: null,
        }),
      },
      vision: {
        model: "synthetic-fixture",
        parse_ok: true,
        latency_ms: 412,
        defect_class: "clean",
        region: "full",
        severity: "none",
        confidence: "high",
        summary: "Top skin lines are continuous and evenly spaced across the part.",
      },
      gate: { route: "resume", reason: "clean_resume" },
      plan: null,
      command_sent: null,
      verifier: null,
      printer_state: {
        state: "printing",
        print_time: 742.4,
        hotend_temperature: 205.2,
        hotend_target: 205.0,
        bed_temperature: 60.1,
        bed_target: 60.0,
        extrude_factor: 1.0,
        speed_factor: 1.0,
        z_offset_mm: 0.0,
        position: [82.0, 92.0, 1.0],
      },
      geometry: {
        synthetic: true,
        part_size_mm: [80, 80],
        layer_height_mm: 0.2,
        toolhead_mm: [82.0, 92.0, 1.0],
        defect_region: null,
        defect_outcome: null,
      },
    },
    {
      layer: 10,
      captured_at: "2026-12-11T10:26:40+05:30",
      frame: {
        available: true,
        synthetic: true,
        status: "synthetic",
        source: "synthetic_generator",
        url: buildSyntheticFrameDataUrl({
          layer: 10,
          flowPct: 100,
          defectClass: "clean",
          region: "full",
          verdict: null,
        }),
      },
      vision: {
        model: "synthetic-fixture",
        parse_ok: true,
        latency_ms: 389,
        defect_class: "clean",
        region: "full",
        severity: "none",
        confidence: "high",
        summary: "Perimeter welds and top fill remain uniform.",
      },
      gate: { route: "resume", reason: "clean_resume" },
      plan: null,
      command_sent: null,
      verifier: null,
      printer_state: {
        state: "printing",
        print_time: 1488.2,
        hotend_temperature: 205.0,
        hotend_target: 205.0,
        bed_temperature: 60.0,
        bed_target: 60.0,
        extrude_factor: 1.0,
        speed_factor: 1.0,
        z_offset_mm: 0.0,
        position: [138.4, 108.5, 2.0],
      },
      geometry: {
        synthetic: true,
        part_size_mm: [80, 80],
        layer_height_mm: 0.2,
        toolhead_mm: [138.4, 108.5, 2.0],
        defect_region: null,
        defect_outcome: null,
      },
    },
    {
      layer: 15,
      captured_at: "2026-12-11T10:31:55+05:30",
      frame: {
        available: true,
        synthetic: true,
        status: "synthetic",
        source: "synthetic_generator",
        url: buildSyntheticFrameDataUrl({
          layer: 15,
          flowPct: 88,
          defectClass: "under_extrusion",
          region: "top_left",
          verdict: "inconclusive",
        }),
      },
      vision: {
        model: "synthetic-fixture",
        parse_ok: true,
        latency_ms: 448,
        defect_class: "under_extrusion",
        region: "top_left",
        severity: "minor",
        confidence: "medium",
        summary: "Early sparse bead trace spotted in top_left quadrant; queued for check.",
      },
      gate: { route: "plan", reason: "defect_fixable" },
      plan: {
        plan_id: "plan_0015_1",
        decision: "wait",
        commands: [],
        allowed: null,
        rationale: "Marginal signal in top_left; observe next checkpoint before acting.",
        fix_layer: 20,
      },
      command_sent: null,
      verifier: {
        before_layer: 10,
        after_layer: 15,
        verdict: "inconclusive",
        score: -0.0041,
        tolerance_used: 0.008932,
        region: "top_left",
        reason: "score -0.0041 within +/-0.008932 inconclusive band",
      },
      printer_state: {
        state: "printing",
        print_time: 2219.6,
        hotend_temperature: 204.6,
        hotend_target: 205.0,
        bed_temperature: 59.9,
        bed_target: 60.0,
        extrude_factor: 1.0,
        speed_factor: 1.0,
        z_offset_mm: null,
        position: [90.2, 134.8, 3.0],
      },
      geometry: {
        synthetic: true,
        part_size_mm: [80, 80],
        layer_height_mm: 0.2,
        toolhead_mm: [90.2, 134.8, 3.0],
        defect_region: "top_left",
        defect_outcome: "inconclusive",
      },
    },
    {
      layer: 20,
      captured_at: "2026-12-11T10:37:18+05:30",
      frame: {
        available: true,
        synthetic: true,
        status: "synthetic",
        source: "synthetic_generator",
        url: buildSyntheticFrameDataUrl({
          layer: 20,
          flowPct: 70,
          defectClass: "under_extrusion",
          region: "center",
          verdict: "worse",
        }),
      },
      vision: {
        model: "synthetic-fixture",
        parse_ok: true,
        latency_ms: 518,
        defect_class: "under_extrusion",
        region: "center",
        severity: "moderate",
        confidence: "high",
        summary: "Distinct gaps between infill beads across center zone (~30% flow deficit).",
      },
      gate: { route: "plan", reason: "defect_fixable" },
      plan: {
        plan_id: "plan_0020_1",
        decision: "plan",
        commands: ["M221 S105"],
        allowed: true,
        rationale: "Single +5% flow step to close center infill gaps within envelope.",
        fix_layer: 25,
      },
      command_sent: ["M221 S105"],
      verifier: {
        before_layer: 15,
        after_layer: 20,
        verdict: "worse",
        score: 0.0318,
        tolerance_used: 0.023405,
        region: "center",
        reason: "roughness increased (+0.0318 > +0.023405 center band)",
      },
      printer_state: {
        state: "printing",
        print_time: 2980.1,
        hotend_temperature: 204.3,
        hotend_target: 205.0,
        bed_temperature: 60.0,
        bed_target: 60.0,
        extrude_factor: 1.0,
        speed_factor: 1.0,
        z_offset_mm: 0.0,
        position: [112.5, 112.5, 4.0],
      },
      geometry: {
        synthetic: true,
        part_size_mm: [80, 80],
        layer_height_mm: 0.2,
        toolhead_mm: [112.5, 112.5, 4.0],
        defect_region: "center",
        defect_outcome: "worse",
      },
    },
    {
      layer: 25,
      captured_at: "2026-12-11T10:42:49+05:30",
      frame: {
        available: true,
        synthetic: true,
        status: "synthetic",
        source: "synthetic_generator",
        url: buildSyntheticFrameDataUrl({
          layer: 25,
          flowPct: 105,
          defectClass: "clean",
          region: "center",
          verdict: "better",
        }),
      },
      vision: {
        model: "synthetic-fixture",
        parse_ok: true,
        latency_ms: 396,
        defect_class: "clean",
        region: "center",
        severity: "none",
        confidence: "high",
        summary: "Center infill gaps closed after M221 S105 flow increase.",
      },
      gate: { route: "resume", reason: "clean_resume" },
      plan: null,
      command_sent: null,
      verifier: {
        before_layer: 20,
        after_layer: 25,
        verdict: "better",
        score: -0.0482,
        tolerance_used: 0.023405,
        region: "center",
        reason: "delta_roughness -0.0482 < -0.023405 center threshold",
      },
      printer_state: {
        state: "printing",
        print_time: 3741.8,
        hotend_temperature: 205.1,
        hotend_target: 205.0,
        bed_temperature: 60.1,
        bed_target: 60.0,
        extrude_factor: 1.05,
        speed_factor: 1.0,
        z_offset_mm: 0.0,
        position: [129.0, 96.4, 5.0],
      },
      geometry: {
        synthetic: true,
        part_size_mm: [80, 80],
        layer_height_mm: 0.2,
        toolhead_mm: [129.0, 96.4, 5.0],
        defect_region: "center",
        defect_outcome: "better",
      },
    },
    {
      layer: 30,
      captured_at: "2026-12-11T10:48:12+05:30",
      frame: {
        available: true,
        synthetic: true,
        status: "synthetic",
        source: "synthetic_generator",
        url: buildSyntheticFrameDataUrl({
          layer: 30,
          flowPct: 105,
          defectClass: "clean",
          region: "full",
          verdict: "better",
        }),
      },
      vision: {
        model: "synthetic-fixture",
        parse_ok: true,
        latency_ms: null,
        defect_class: "clean",
        region: "full",
        severity: "none",
        confidence: "high",
        summary: "Top finish uniform across all zones; print closing cleanly.",
      },
      gate: { route: "resume", reason: "clean_resume" },
      plan: null,
      command_sent: null,
      verifier: null,
      printer_state: {
        state: "printing",
        print_time: 4490.0,
        hotend_temperature: 205.0,
        hotend_target: 205.0,
        bed_temperature: 60.0,
        bed_target: 60.0,
        extrude_factor: 1.05,
        speed_factor: 1.0,
        z_offset_mm: 0.0,
        position: [144.0, 141.0, 6.0],
      },
      geometry: {
        synthetic: true,
        part_size_mm: [80, 80],
        layer_height_mm: 0.2,
        toolhead_mm: [144.0, 141.0, 6.0],
        defect_region: null,
        defect_outcome: null,
      },
    },
  ],
};

function adaptApiRun(detail) {
  const apiLayers = Array.isArray(detail?.layers) ? detail.layers : [];
  const adaptedLayers = apiLayers.map((item) => {
    const report = item.vision?.report ?? {};
    const position = Array.isArray(item.printer_state?.position)
      ? item.printer_state.position
      : null;

    return {
      layer: item.layer,
      captured_at: item.captured_at ?? null,
      frame: {
        available: Boolean(item.frame?.available),
        synthetic: false,
        status: item.frame?.status ?? "not_recorded",
        source: item.frame?.source ?? null,
        bytes: item.frame?.bytes ?? 0,
        url: item.frame?.available ? item.frame.url : null,
      },
      vision: item.vision
        ? {
            model: item.vision.model ?? null,
            parse_ok: item.vision.parse_ok ?? null,
            latency_ms: item.vision.latency_ms ?? null,
            source: item.vision.source ?? null,
            status: item.vision.status ?? null,
            prompt: item.vision.prompt ?? null,
            prompt_hash: item.vision.prompt_hash ?? null,
            job_context:
              item.vision.job_context !== undefined ? item.vision.job_context : null,
            call_id: item.vision.call_id ?? null,
            called_at: item.vision.called_at ?? null,
            error: item.vision.error ?? null,
            defect_class: item.vision.defect_class ?? null,
            region: item.vision.region ?? null,
            severity: item.vision.severity ?? null,
            confidence: item.vision.confidence ?? null,
            assessable:
              report.assessable !== undefined ? report.assessable : null,
            location: report.location ?? null,
            evidence: Array.isArray(report.evidence) ? report.evidence : [],
            hypotheses: Array.isArray(report.hypotheses)
              ? report.hypotheses
              : [],
            temporal: report.temporal ?? null,
            image_limits: Array.isArray(report.image_limits)
              ? report.image_limits
              : [],
            summary: report.summary ?? null,
          }
        : null,
      gate: item.gate ?? null,
      guard: item.guard ?? null,
      plan: item.plan ?? null,
      command_sent: item.command_sent ?? null,
      execution: item.execution ?? null,
      verifier: item.verifier
        ? {
            ...item.verifier,
            tolerance_used:
              typeof item.verifier.tolerance_used === "object" &&
              item.verifier.tolerance_used !== null
                ? item.verifier.region &&
                  item.verifier.tolerance_used[item.verifier.region] !== undefined
                  ? item.verifier.tolerance_used[item.verifier.region]
                  : null
                : item.verifier.tolerance_used ?? null,
          }
        : null,
      printer_state: item.printer_state ?? null,
      decision: item.decision ?? null,
      human_flag: item.human_flag ?? null,
      ground_truth: item.ground_truth ?? null,
      geometry: {
        synthetic: false,
        part_size_mm: null,
        toolhead_mm: position,
        defect_region: item.verifier?.region ?? item.vision?.region ?? null,
        defect_outcome: item.verifier?.verdict ?? null,
      },
    };
  });

  return {
    run_id: detail.run_id,
    is_synthetic: false,
    frames_recorded: Boolean(detail.frames_recorded),
    started_at: detail.started_at ?? null,
    mode: detail.mode ?? null,
    run_source: detail.run_source ?? null,
    transport: detail.transport ?? null,
    software_loop: Boolean(detail.software_loop),
    no_printer: Boolean(detail.no_printer),
    vision_source: detail.vision_source ?? null,
    vision_model: detail.vision_model ?? null,
    planner_source: detail.planner_source ?? null,
    planner_model: detail.planner_model ?? null,
    planner_url_configured:
      detail.planner_url_configured !== undefined
        ? detail.planner_url_configured
        : null,
    guard_threshold:
      detail.guard_threshold !== undefined ? detail.guard_threshold : null,
    guard_source: detail.guard_source ?? null,
    summary: detail.summary ?? null,
    runtime: detail.runtime ?? null,
    final_outcome: detail.final_outcome ?? null,
    corrupt_lines: detail.corrupt_lines ?? 0,
    audit_truncated: Boolean(detail.audit_truncated),
    printer_specs: {
      name: "Recorded Run",
      bed_mm: [225, 225, 265],
      nozzle_mm: null,
      layer_height_mm: null,
    },
    layers: adaptedLayers,
    logs: Array.isArray(detail.logs) ? detail.logs : [],
  };
}

export async function loadDashboardSnapshot(
  requestedRunId = null,
  { includeAccuracy = true } = {}
) {
  if (USE_FAKE_DATA) {
    return {
      isSynthetic: true,
      runtime: null,
      runs: [
        {
          run_id: FAKE_RUN.run_id,
          started_at: FAKE_RUN.started_at,
          mode: FAKE_RUN.mode,
          layer_count: FAKE_RUN.layers.length,
          frames_recorded: true,
          final_outcome: FAKE_RUN.final_outcome,
        },
      ],
      run: FAKE_RUN,
      accuracy: {
        has_ground_truth: false,
        runs_total: 1,
        runs_with_ground_truth: 0,
        classes: [],
      },
    };
  }

  const runsRes = await fetch("/api/runs");
  if (!runsRes.ok) {
    throw new Error(`/api/runs returned HTTP ${runsRes.status}`);
  }
  const runsPayload = await runsRes.json();
  const runs = Array.isArray(runsPayload.runs) ? runsPayload.runs : [];
  const runtime = runsPayload.runtime ?? null;

  let accuracy = null;
  if (includeAccuracy) {
    const accRes = await fetch("/api/accuracy");
    accuracy = accRes.ok
      ? await accRes.json()
      : { has_ground_truth: false, runs_total: runs.length, runs_with_ground_truth: 0, classes: [] };
  }

  let targetRunId = requestedRunId;
  if (!targetRunId || !runs.some((r) => r.run_id === targetRunId)) {
    const preferred = runs.find((r) => r.frames_recorded) ?? runs[0];
    targetRunId = preferred ? preferred.run_id : null;
  }

  if (!targetRunId) {
    return {
      isSynthetic: false,
      runtime,
      runs: [],
      run: null,
      accuracy,
    };
  }

  const detailRes = await fetch(`/api/runs/${encodeURIComponent(targetRunId)}`);
  if (!detailRes.ok) {
    throw new Error(`/api/runs/${targetRunId} returned HTTP ${detailRes.status}`);
  }
  const detailPayload = await detailRes.json();

  return {
    isSynthetic: false,
    runtime: detailPayload.runtime ?? runtime,
    runs,
    run: adaptApiRun(detailPayload),
    accuracy,
  };
}

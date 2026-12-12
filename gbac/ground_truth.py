"""Deterministic G-code ground-truth and canned-fixture generators.

Derives per-layer defect labels strictly from commanded extrusion flow ratios
in parsed G-code rather than hand-written fixture guesses.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from . import contracts
from .rasterizer import ExtrusionSegment, parse_gcode

UNDER_EXTRUSION_FLOW_THRESHOLD = 0.90
OVER_EXTRUSION_FLOW_THRESHOLD = 1.10


def classify_flow_ratio(flow_ratio: float) -> str:
    """Map a layer's mean commanded extrusion ratio to a VisionReport defect class."""
    if flow_ratio < UNDER_EXTRUSION_FLOW_THRESHOLD:
        return "under_extrusion"
    if flow_ratio > OVER_EXTRUSION_FLOW_THRESHOLD:
        return "over_extrusion"
    return "clean"


def _layer_metrics(segments: list[ExtrusionSegment]) -> dict[str, Any]:
    total_len = 0.0
    weighted_flow = 0.0
    weighted_width = 0.0
    for seg in segments:
        seg_len = math.hypot(seg.x1 - seg.x0, seg.y1 - seg.y0)
        if seg_len <= 0.0:
            continue
        total_len += seg_len
        weighted_flow += seg.flow_ratio * seg_len
        weighted_width += seg.width_mm * seg_len

    if total_len > 0.0:
        mean_flow = weighted_flow / total_len
        mean_width = weighted_width / total_len
    else:
        mean_flow = 1.0
        mean_width = segments[0].width_mm if segments else 0.4

    flow_ratio = round(mean_flow, 4)
    nominal_width_mm = round(mean_width, 4)
    effective_width_mm = round(mean_width * mean_flow, 4)
    defect_class = classify_flow_ratio(mean_flow)
    return {
        "defect_class": defect_class,
        "region": "full",
        "flow_ratio": flow_ratio,
        "nominal_width_mm": nominal_width_mm,
        "effective_width_mm": effective_width_mm,
        "segment_count": len(segments),
    }


def summarize_gcode_layers(gcode_path: str | Path) -> dict[int, dict[str, Any]]:
    """Parse ``gcode_path`` and compute flow/width metrics for each printed layer."""
    path = Path(gcode_path)
    with open(path, "r", encoding="utf-8", errors="ignore") as handle:
        layers, _bbox = parse_gcode(handle)
    return {
        layer: _layer_metrics(segs)
        for layer, segs in sorted(layers.items())
        if segs
    }


def _vision_report_for_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    defect_class = metrics["defect_class"]
    flow_ratio = float(metrics["flow_ratio"])
    nominal_w = float(metrics["nominal_width_mm"])
    effective_w = float(metrics["effective_width_mm"])
    seg_count = int(metrics["segment_count"])

    if defect_class == "under_extrusion":
        severity = "moderate" if flow_ratio <= 0.75 else "minor"
        report = {
            "assessable": True,
            "primary_class": "under_extrusion",
            "also_visible": [],
            "severity": severity,
            "confidence": "high",
            "region": "full",
            "location": "whole part",
            "evidence": [
                f"all {seg_count}/{seg_count} paths at {flow_ratio:.2f}x flow "
                f"({effective_w:.3f}mm effective vs {nominal_w:.3f}mm nominal)"
            ],
            "hypotheses": [
                "commanded extrusion flow dropped uniformly across the whole layer"
            ],
            "temporal": "unknown",
            "image_limits": [],
            "summary": (
                f"Whole part shows uniform under-extrusion at {flow_ratio:.0%} flow "
                f"across all {seg_count} paths."
            ),
        }
    elif defect_class == "over_extrusion":
        severity = "moderate" if flow_ratio >= 1.25 else "minor"
        report = {
            "assessable": True,
            "primary_class": "over_extrusion",
            "also_visible": [],
            "severity": severity,
            "confidence": "high",
            "region": "full",
            "location": "whole part",
            "evidence": [
                f"all {seg_count}/{seg_count} paths at {flow_ratio:.2f}x flow "
                f"({effective_w:.3f}mm effective vs {nominal_w:.3f}mm nominal)"
            ],
            "hypotheses": [
                "commanded extrusion flow exceeded nominal across the whole layer"
            ],
            "temporal": "unknown",
            "image_limits": [],
            "summary": (
                f"Whole part shows uniform over-extrusion at {flow_ratio:.0%} flow "
                f"across all {seg_count} paths."
            ),
        }
    else:
        report = {
            "assessable": True,
            "primary_class": "clean",
            "also_visible": [],
            "severity": "none",
            "confidence": "high",
            "region": "full",
            "location": "whole part",
            "evidence": [
                f"all {seg_count}/{seg_count} paths at {flow_ratio:.2f}x nominal flow "
                f"({effective_w:.3f}mm effective width)"
            ],
            "hypotheses": [],
            "temporal": "unknown",
            "image_limits": [],
            "summary": (
                f"Top surface is intact at {flow_ratio:.0%} nominal flow "
                f"across all {seg_count} paths."
            ),
        }
    contracts.validate(contracts.VISION_REPORT, report)
    return report


def build_canned_vision_from_gcode(gcode_path: str | Path) -> dict[str, Any]:
    """Build a schema-valid canned_vision fixture strictly from parsed G-code."""
    layer_summaries = summarize_gcode_layers(gcode_path)
    default_report = {
        "assessable": True,
        "primary_class": "clean",
        "also_visible": [],
        "severity": "none",
        "confidence": "high",
        "region": "full",
        "location": "whole part",
        "evidence": ["commanded extrusion flow is at nominal width across the part"],
        "hypotheses": [],
        "temporal": "unknown",
        "image_limits": [],
        "summary": "Top surface is intact at nominal extrusion flow.",
    }
    contracts.validate(contracts.VISION_REPORT, default_report)
    return {
        "default": default_report,
        "by_layer": {
            str(layer): _vision_report_for_metrics(metrics)
            for layer, metrics in layer_summaries.items()
        },
    }


def write_canned_vision_from_gcode(
    gcode_path: str | Path, output_path: str | Path
) -> dict[str, Any]:
    """Generate canned_vision data from ``gcode_path`` and write JSON to ``output_path``."""
    fixture = build_canned_vision_from_gcode(gcode_path)
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(fixture, indent=2) + "\n", encoding="utf-8")
    return fixture


def _inspected_layers_for_run(run_dir: Path) -> list[int]:
    audit_path = run_dir / "audit.jsonl"
    if not audit_path.is_file():
        raise FileNotFoundError(f"missing audit.jsonl in {run_dir}")
    layers: set[int] = set()
    with open(audit_path, "r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            rec = json.loads(text)
            if rec.get("event") in ("layer_captured", "vision_result") and rec.get("layer") is not None:
                layers.add(int(rec["layer"]))
    return sorted(layers)


def generate_ground_truth_for_run(
    run_dir: str | Path,
    gcode_path: str | Path,
    *,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compute and write ``ground_truth.json`` for every inspected layer of ``run_dir``."""
    run_path = Path(run_dir)
    inspected = _inspected_layers_for_run(run_path)
    gcode_layers = summarize_gcode_layers(gcode_path)

    layers_out: dict[str, dict[str, Any]] = {}
    for layer in inspected:
        if layer not in gcode_layers:
            raise ValueError(
                f"inspected layer {layer} not found in parsed G-code {gcode_path}"
            )
        layers_out[str(layer)] = dict(gcode_layers[layer])

    payload = {
        "schema_version": 1,
        "run_id": run_path.name,
        "gcode_source": str(gcode_path).replace("\\", "/"),
        "layers": layers_out,
    }
    dest = Path(output_path) if output_path is not None else (run_path / "ground_truth.json")
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload

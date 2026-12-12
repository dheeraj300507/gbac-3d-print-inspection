"""Synthetic frame-pair calibration report for the Phase 2 verifier comparer.

Generates synthetic FDM top-layer pairs with known ground truth (improved,
unchanged, worse) across multiple sensor noise levels, runs `compare_frames`,
and prints the score distributions and separation gaps. Does not set or write a
tolerance anywhere; choosing that number from the report belongs to the operator.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image

from .rasterizer import (
    PX_PER_MM,
    SUPERSAMPLE_FACTOR,
    parse_gcode,
    render_parsed_layer,
)
from .verifier import METRIC_NAME, compare_frames, region_slice

CLASSES = ("improved", "unchanged", "worse")
ALL_REGIONS: tuple[str, ...] = (
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
    "center",
    "full",
)
DEFAULT_NOISE_LEVELS: tuple[float, ...] = (0.01, 0.03, 0.06)


def make_synthetic_frame(
    *,
    defect_level: float,
    region: str = "center",
    noise_sigma: float = 0.02,
    height: int = 270,
    width: int = 480,
    phase: float = 0.0,
    rng: np.random.Generator | None = None,
) -> Image.Image:
    """Synthesize a top-down PLA frame with subtle infill and optional region defect.

    `defect_level` = 0.0 produces a clean surface; ~0.25 produces moderate gaps/ridges;
    ~0.50 produces severe defect texture localized to `region`.
    """
    gen = rng if rng is not None else np.random.default_rng(0)
    yy, xx = np.mgrid[0:height, 0:width]
    # Base grey PLA surface with subtle regular diagonal top-skin infill lines.
    img = np.full((height, width), 0.56, dtype=np.float64)
    infill = 0.02 * np.sin(2.0 * np.pi * (xx + yy) / 10.0)
    img += infill

    if defect_level > 0.0:
        rows, cols = region_slice(height, width, region)
        ry, rx = np.mgrid[rows.start : rows.stop, cols.start : cols.stop]
        # Multi-pixel extrusion gaps and bead ridges inside the defect zone.
        gaps = np.sin(2.0 * np.pi * (rx + phase) / 7.0)
        cross = np.cos(2.0 * np.pi * (ry + 0.5 * phase) / 11.0)
        defect_pattern = defect_level * (0.65 * gaps + 0.35 * gaps * cross)
        img[rows, cols] += defect_pattern

    if noise_sigma > 0.0:
        img += gen.normal(0.0, noise_sigma, size=(height, width))

    uint8 = np.clip(np.round(img * 255.0), 0, 255).astype(np.uint8)
    return Image.fromarray(uint8, mode="L").convert("RGB")


def make_synthetic_pair(
    truth_class: str,
    *,
    region: str = "center",
    noise_sigma: float = 0.02,
    seed: int = 0,
    height: int = 270,
    width: int = 480,
) -> tuple[Image.Image, Image.Image]:
    """Build one `(before, after)` pair for `improved`, `unchanged`, or `worse`."""
    if truth_class not in CLASSES:
        raise ValueError(f"unknown synthetic class {truth_class!r}")
    rng = np.random.default_rng(seed)
    before_defect = 0.28
    if truth_class == "improved":
        after_defect = 0.0
    elif truth_class == "unchanged":
        after_defect = 0.28
    else:  # worse
        after_defect = 0.52

    before = make_synthetic_frame(
        defect_level=before_defect,
        region=region,
        noise_sigma=noise_sigma,
        height=height,
        width=width,
        phase=float(rng.uniform(0.0, 5.0)),
        rng=rng,
    )
    after = make_synthetic_frame(
        defect_level=after_defect,
        region=region,
        noise_sigma=noise_sigma,
        height=height,
        width=width,
        phase=float(rng.uniform(0.0, 5.0)),
        rng=rng,
    )
    return before, after


@dataclass(frozen=True)
class ClassStats:
    truth_class: str
    scores: tuple[float, ...]
    minimum: float
    p10: float
    median: float
    mean: float
    p90: float
    maximum: float
    std: float


def _summarize(truth_class: str, scores: Sequence[float]) -> ClassStats:
    arr = np.asarray(scores, dtype=np.float64)
    return ClassStats(
        truth_class=truth_class,
        scores=tuple(float(x) for x in scores),
        minimum=float(np.min(arr)),
        p10=float(np.percentile(arr, 10)),
        median=float(np.median(arr)),
        mean=float(np.mean(arr)),
        p90=float(np.percentile(arr, 90)),
        maximum=float(np.max(arr)),
        std=float(np.std(arr)),
    )


def run_calibration(
    *,
    region: str = "center",
    noise_levels: Sequence[float] = DEFAULT_NOISE_LEVELS,
    samples_per_noise: int = 10,
    seed: int = 20261210,
) -> dict[str, Any]:
    """Run `compare_frames` over synthetic pairs for all three ground-truth classes."""
    by_class: dict[str, list[float]] = {name: [] for name in CLASSES}
    by_noise: dict[float, dict[str, list[float]]] = {
        float(sigma): {name: [] for name in CLASSES} for sigma in noise_levels
    }

    pair_idx = 0
    for sigma in noise_levels:
        sigma_f = float(sigma)
        for truth_class in CLASSES:
            for _ in range(samples_per_noise):
                before, after = make_synthetic_pair(
                    truth_class,
                    region=region,
                    noise_sigma=sigma_f,
                    seed=seed + pair_idx,
                )
                pair_idx += 1
                result = compare_frames(before, after, region)
                by_class[truth_class].append(result.score)
                by_noise[sigma_f][truth_class].append(result.score)

    stats = {name: _summarize(name, by_class[name]) for name in CLASSES}
    neg_gap = stats["unchanged"].minimum - stats["improved"].maximum
    pos_gap = stats["worse"].minimum - stats["unchanged"].maximum
    symmetric_floor = max(abs(stats["unchanged"].minimum), abs(stats["unchanged"].maximum))
    symmetric_ceiling = min(abs(stats["improved"].maximum), abs(stats["worse"].minimum))

    return {
        "metric": METRIC_NAME,
        "region": region,
        "noise_levels": [float(s) for s in noise_levels],
        "samples_per_noise": samples_per_noise,
        "stats": stats,
        "by_noise": by_noise,
        "gaps": {
            "improved_to_unchanged": (stats["improved"].maximum, stats["unchanged"].minimum, neg_gap),
            "unchanged_to_worse": (stats["unchanged"].maximum, stats["worse"].minimum, pos_gap),
            "symmetric_band": (symmetric_floor, symmetric_ceiling, symmetric_ceiling - symmetric_floor),
        },
    }


def format_report(report: dict[str, Any]) -> str:
    """Format the calibration report for stdout."""
    lines = [
        f"GBAC Verifier Calibration Report (metric={report['metric']}, region={report['region']})",
        f"Noise levels (sigma): {report['noise_levels']} | samples per noise per class: {report['samples_per_noise']}",
        "",
        "Overall distribution per ground-truth class:",
        "class       count      min      p10   median     mean      p90      max      std",
    ]
    for name in CLASSES:
        st: ClassStats = report["stats"][name]
        lines.append(
            f"{name:<10}  {len(st.scores):>5}  {st.minimum:>+7.4f}  {st.p10:>+7.4f}  "
            f"{st.median:>+7.4f}  {st.mean:>+7.4f}  {st.p90:>+7.4f}  {st.maximum:>+7.4f}  {st.std:>7.4f}"
        )

    lines.append("")
    lines.append("Per-noise-level [min, max]:")
    for sigma, classes in report["by_noise"].items():
        parts = []
        for name in CLASSES:
            vals = classes[name]
            parts.append(f"{name}=[{min(vals):+.4f}, {max(vals):+.4f}]")
        lines.append(f"  sigma={sigma:.3f}:  " + "  ".join(parts))

    imp_max, unc_min, neg_gap = report["gaps"]["improved_to_unchanged"]
    unc_max, wor_min, pos_gap = report["gaps"]["unchanged_to_worse"]
    sym_lo, sym_hi, sym_gap = report["gaps"]["symmetric_band"]
    lines.extend(
        [
            "",
            "Separation gaps:",
            f"  improved.max -> unchanged.min : [{imp_max:+.4f}, {unc_min:+.4f}] (gap={neg_gap:+.4f})",
            f"  unchanged.max -> worse.min    : [{unc_max:+.4f}, {wor_min:+.4f}] (gap={pos_gap:+.4f})",
            f"  symmetric |tolerance| band    : ({sym_lo:.4f}, {sym_hi:.4f}) (width={sym_gap:+.4f})",
            "Note: no tolerance is written by calibration; set VERIFY_TOLERANCE from this band.",
        ]
    )
    return "\n".join(lines)


def run_all_regions(
    *,
    regions: Sequence[str] = ALL_REGIONS,
    noise_levels: Sequence[float] = DEFAULT_NOISE_LEVELS,
    samples_per_noise: int = 10,
    seed: int = 20261210,
) -> dict[str, dict[str, Any]]:
    """Run synthetic calibration independently for every requested region."""
    return {
        region: run_calibration(
            region=region,
            noise_levels=noise_levels,
            samples_per_noise=samples_per_noise,
            seed=seed + idx * 1000,
        )
        for idx, region in enumerate(regions)
    }


def format_all_regions_report(reports: dict[str, dict[str, Any]]) -> str:
    """Format per-region calibration summaries and one separation band per region."""
    lines = [
        f"GBAC Verifier Calibration Report - All Regions (metric={METRIC_NAME})",
        "",
        "Separation bands by region:",
        "region        improved[min,max]     unchanged[min,max]    worse[min,max]        band (lo, hi)       width",
    ]
    for region, report in reports.items():
        st = report["stats"]
        sym_lo, sym_hi, sym_gap = report["gaps"]["symmetric_band"]
        lines.append(
            f"{region:<12}  [{st['improved'].minimum:+.4f}, {st['improved'].maximum:+.4f}]  "
            f"[{st['unchanged'].minimum:+.4f}, {st['unchanged'].maximum:+.4f}]  "
            f"[{st['worse'].minimum:+.4f}, {st['worse'].maximum:+.4f}]  "
            f"({sym_lo:.4f}, {sym_hi:.4f})  {sym_gap:+.4f}"
        )
    lines.append("")
    lines.append(
        "Note: no tolerance is written by calibration; set VERIFY_TOLERANCE from these bands."
    )
    return "\n".join(lines)


def flow_sweep_by_region(
    gcode_path: str | Path,
    layer: int,
    *,
    tolerance_steps: int = 3,
    min_material_fraction: float = 0.02,
) -> dict[str, Any]:
    """Run an 8x physical-parameter flow sweep per region and derive step tolerances.

    Any region with too little extruded material (< ``min_material_fraction``) or
    zero step separation gets ``None`` rather than a numeric tolerance.
    """
    if tolerance_steps < 1:
        raise ValueError("tolerance_steps must be at least 1")
    path = Path(gcode_path)
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        layers, bbox = parse_gcode(handle)
    if layer not in layers:
        raise ValueError(f"layer {layer} not found in {path}")
    segments = layers[layer]

    base_width_mm = segments[0].width_mm if segments else 0.4
    hi_px_per_mm = PX_PER_MM * SUPERSAMPLE_FACTOR
    w_100 = max(1, int(base_width_mm * 1.00 * hi_px_per_mm + 1e-4))
    w_070 = max(1, int(base_width_mm * 0.70 * hi_px_per_mm + 1e-4))

    step_frames = [
        render_parsed_layer(
            segments,
            layer,
            bbox,
            flow_override=k / (base_width_mm * hi_px_per_mm),
        )
        for k in range(w_100, max(0, w_070 - 1), -1)
    ]
    base_frame = step_frames[0]
    frame_070 = render_parsed_layer(segments, layer, bbox, flow_override=0.70)
    base_arr = np.asarray(base_frame.image)

    per_region: dict[str, dict[str, Any]] = {}
    tolerance_map: dict[str, float | None] = {}
    for region in ALL_REGIONS:
        rows, cols = region_slice(base_arr.shape[0], base_arr.shape[1], region)
        active_fraction = float(np.mean(base_arr[rows, cols] > 0))
        scores = [compare_frames(base_frame, f, region).score for f in step_frames]
        step_deltas = [scores[i + 1] - scores[i] for i in range(len(scores) - 1)]
        delta_070 = compare_frames(base_frame, frame_070, region).score
        mean_step = float(np.mean(step_deltas)) if step_deltas else 0.0

        if active_fraction < min_material_fraction or mean_step <= 0.0:
            tol: float | None = None
            status = "insufficient_material"
        else:
            tol = round(tolerance_steps * mean_step, 6)
            status = f"{tolerance_steps}_steps"

        tolerance_map[region] = tol
        per_region[region] = {
            "active_fraction": active_fraction,
            "step_size": mean_step,
            "delta_070": delta_070,
            "tolerance_steps": tolerance_steps if tol is not None else None,
            "tolerance": tol,
            "status": status,
        }

    return {
        "supersample_factor": SUPERSAMPLE_FACTOR,
        "tolerance_steps": tolerance_steps,
        "regions": per_region,
        "tolerance_map": tolerance_map,
    }


def main() -> int:
    reports = run_all_regions()
    print(format_all_regions_report(reports))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

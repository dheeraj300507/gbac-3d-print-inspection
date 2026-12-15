"""Tests for the Phase 2 frame comparer, DifferenceVerifier, and calibration."""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pytest

from gbac.calibrate import (
    ALL_REGIONS,
    flow_sweep_by_region,
    format_all_regions_report,
    format_report,
    make_synthetic_frame,
    make_synthetic_pair,
    run_all_regions,
    run_calibration,
)
from gbac.capture import CaptureBundle
from gbac.verifier import (
    METRIC_NAME,
    REGIONS,
    DifferenceVerifier,
    compare_frames,
    region_slice,
)

ROOT = Path(__file__).resolve().parents[1]

FIX = {"before_layer": 20, "fix_layer": 25}


def test_region_slice_maps_six_zones_to_3x3_grid() -> None:
    h, w = 270, 480
    assert region_slice(h, w, "full") == (slice(0, 270), slice(0, 480))
    assert region_slice(h, w, "top_left") == (slice(0, 90), slice(0, 160))
    assert region_slice(h, w, "top_right") == (slice(0, 90), slice(320, 480))
    assert region_slice(h, w, "bottom_left") == (slice(180, 270), slice(0, 160))
    assert region_slice(h, w, "bottom_right") == (slice(180, 270), slice(320, 480))
    assert region_slice(h, w, "center") == (slice(90, 180), slice(160, 320))


def test_region_slice_rejects_unknown_region() -> None:
    with pytest.raises(ValueError):
        region_slice(270, 480, "middle_edge")


def test_compare_frames_is_localized_to_the_requested_region() -> None:
    rng = np.random.default_rng(7)
    before = make_synthetic_frame(
        defect_level=0.35, region="top_left", noise_sigma=0.01, rng=rng
    )
    after = make_synthetic_frame(
        defect_level=0.0, region="top_left", noise_sigma=0.01, rng=rng
    )
    tl_score, tl_metric = compare_frames(before, after, "top_left")
    br_score, br_metric = compare_frames(before, after, "bottom_right")

    assert tl_metric == METRIC_NAME
    assert br_metric == METRIC_NAME
    assert tl_score < -0.02
    assert abs(br_score) < 0.002


def test_compare_frames_accepts_arrays_bytes_and_capture_bundles() -> None:
    before_img, after_img = make_synthetic_pair("improved", seed=12)
    score_pil, metric_pil = compare_frames(before_img, after_img, "center")

    score_arr, metric_arr = compare_frames(
        np.asarray(before_img), np.asarray(after_img), "center"
    )
    assert metric_arr == metric_pil == METRIC_NAME
    assert score_arr == pytest.approx(score_pil, abs=1e-6)

    buf_b, buf_a = io.BytesIO(), io.BytesIO()
    before_img.save(buf_b, format="PNG")
    after_img.save(buf_a, format="PNG")
    bundle_b = CaptureBundle(
        run_id="r",
        layer=20,
        captured_at="2026-12-10T00:00:00",
        mode="dryrun",
        images={},
        state={},
        capture_attempt=1,
        head_parked_ack=None,
        settle_ms=500,
        top_bytes=buf_b.getvalue(),
    )
    bundle_a = CaptureBundle(
        run_id="r",
        layer=25,
        captured_at="2026-12-10T00:00:00",
        mode="dryrun",
        images={},
        state={},
        capture_attempt=1,
        head_parked_ack=None,
        settle_ms=500,
        top_bytes=buf_a.getvalue(),
    )
    score_bundle, _ = compare_frames(bundle_b, bundle_a, "center")
    assert score_bundle == pytest.approx(score_pil, abs=1e-6)


@pytest.mark.parametrize(
    "truth_class,expected_verdict",
    [
        ("improved", "better"),
        ("unchanged", "inconclusive"),
        ("worse", "worse"),
    ],
)
@pytest.mark.parametrize("noise_sigma", [0.01, 0.03, 0.06])
def test_difference_verifier_classifies_three_synthetic_classes_with_tolerance(
    truth_class: str, expected_verdict: str, noise_sigma: float
) -> None:
    before, after = make_synthetic_pair(
        truth_class, region="center", noise_sigma=noise_sigma, seed=42
    )
    verifier = DifferenceVerifier(tolerance=0.015)
    verdict = verifier.verify(
        plan_id="plan_0020_1",
        before=before,
        after=after,
        fix=FIX,
        defect_class="under_extrusion",
        region="center",
    )
    assert verdict.verdict == expected_verdict
    assert METRIC_NAME in verdict.reason


@pytest.mark.parametrize("truth_class", ["improved", "unchanged", "worse"])
def test_difference_verifier_with_tolerance_none_returns_tolerance_unset(
    truth_class: str,
) -> None:
    before, after = make_synthetic_pair(truth_class, region="center", seed=99)
    verifier = DifferenceVerifier(tolerance=None)
    verdict = verifier.verify(
        plan_id="plan_0020_1",
        before=before,
        after=after,
        fix=FIX,
        defect_class="under_extrusion",
        region="center",
    )
    assert verdict.verdict == "inconclusive"
    assert verdict.reason == "tolerance_unset"


@pytest.mark.parametrize("region", sorted(REGIONS))
def test_all_six_regions_separate_improved_and_worse(region: str) -> None:
    verifier = DifferenceVerifier(tolerance=0.015)
    imp_b, imp_a = make_synthetic_pair("improved", region=region, seed=5)
    wor_b, wor_a = make_synthetic_pair("worse", region=region, seed=5)
    unc_b, unc_a = make_synthetic_pair("unchanged", region=region, seed=5)

    assert verifier.verify(
        plan_id="p", before=imp_b, after=imp_a, fix=FIX, defect_class="under_extrusion", region=region
    ).verdict == "better"
    assert verifier.verify(
        plan_id="p", before=wor_b, after=wor_a, fix=FIX, defect_class="under_extrusion", region=region
    ).verdict == "worse"
    assert verifier.verify(
        plan_id="p", before=unc_b, after=unc_a, fix=FIX, defect_class="under_extrusion", region=region
    ).verdict == "inconclusive"


def test_calibration_report_shows_clear_gaps_and_leaves_envelope_untouched() -> None:
    report = run_calibration()
    assert report["gaps"]["improved_to_unchanged"][2] > 0.01
    assert report["gaps"]["unchanged_to_worse"][2] > 0.01
    assert report["gaps"]["symmetric_band"][2] > 0.01

    text = format_report(report)
    assert METRIC_NAME in text
    assert "improved" in text
    assert "unchanged" in text
    assert "worse" in text
    assert "Separation gaps:" in text

    envelope_raw = json.loads(
        (ROOT / "configs" / "envelope.json").read_text(encoding="utf-8")
    )
    assert "verify_tolerance" not in envelope_raw
    assert "tolerance" not in envelope_raw


def test_compare_frames_rejects_mismatched_size() -> None:
    small = make_synthetic_frame(defect_level=0.2, height=180, width=320)
    large = make_synthetic_frame(defect_level=0.0, height=270, width=480)
    with pytest.raises(ValueError, match="size mismatch"):
        compare_frames(small, large, "center")

    arr_small = np.zeros((180, 320, 3), dtype=np.uint8)
    arr_large = np.zeros((270, 480, 3), dtype=np.uint8)
    with pytest.raises(ValueError, match="size mismatch"):
        compare_frames(arr_small, arr_large, "full")


def test_compare_frames_rejects_mismatched_mode() -> None:
    rgb = make_synthetic_frame(defect_level=0.2)
    gray = rgb.convert("L")
    rgba = rgb.convert("RGBA")
    with pytest.raises(ValueError, match="mode mismatch"):
        compare_frames(rgb, gray, "center")
    with pytest.raises(ValueError, match="mode mismatch"):
        compare_frames(rgb, rgba, "center")

    arr_rgb = np.zeros((270, 480, 3), dtype=np.uint8)
    arr_gray = np.zeros((270, 480), dtype=np.uint8)
    with pytest.raises(ValueError, match="mode mismatch"):
        compare_frames(arr_rgb, arr_gray, "center")


def test_run_all_regions_prints_one_separation_band_per_region() -> None:
    reports = run_all_regions(samples_per_noise=4)
    assert tuple(reports.keys()) == ALL_REGIONS
    text = format_all_regions_report(reports)
    for region in ALL_REGIONS:
        assert region in text
        assert reports[region]["gaps"]["symmetric_band"][2] > 0.01


def test_difference_verifier_uses_per_region_mapping_and_insufficient_material() -> None:
    tol_map = {
        "center": 0.025,
        "top_left": 0.009,
        "bottom_right": None,
    }
    verifier = DifferenceVerifier(
        tolerance=tol_map,
        comparer=lambda before, after, region: (-0.020, "delta_roughness"),
    )

    # -0.020 is within center's 0.025 tolerance -> inconclusive,
    # but exceeds top_left's 0.009 tolerance -> better.
    assert (
        verifier.verify(
            plan_id="p",
            before=object(),
            after=object(),
            fix=FIX,
            defect_class="under_extrusion",
            region="center",
        ).verdict
        == "inconclusive"
    )
    assert (
        verifier.verify(
            plan_id="p",
            before=object(),
            after=object(),
            fix=FIX,
            defect_class="under_extrusion",
            region="top_left",
        ).verdict
        == "better"
    )

    # None in mapping means too little material -> inconclusive with explicit reason.
    insufficient = verifier.verify(
        plan_id="p",
        before=object(),
        after=object(),
        fix=FIX,
        defect_class="under_extrusion",
        region="bottom_right",
    )
    assert insufficient.verdict == "inconclusive"
    assert insufficient.reason == "insufficient_material:bottom_right"

    # Missing region key -> inconclusive with explicit reason.
    missing = verifier.verify(
        plan_id="p",
        before=object(),
        after=object(),
        fix=FIX,
        defect_class="under_extrusion",
        region="top_right",
    )
    assert missing.verdict == "inconclusive"
    assert missing.reason == "tolerance_unset:top_right"


def test_difference_verifier_flags_empty_patch_as_insufficient_material() -> None:
    blank = np.zeros((270, 480), dtype=np.uint8)
    verifier = DifferenceVerifier(tolerance={"top_left": 0.01})
    verdict = verifier.verify(
        plan_id="p",
        before=blank,
        after=blank,
        fix=FIX,
        defect_class="under_extrusion",
        region="top_left",
    )
    assert verdict.verdict == "inconclusive"
    assert verdict.reason == "insufficient_material:top_left"


def test_flow_sweep_by_region_returns_none_for_empty_region(tmp_path: Path) -> None:
    # L-shaped part with solid infill in the arms, leaving bottom_right empty.
    lines = [
        "G90",
        "M83",
        ";LAYER_CHANGE",
        "SET_PRINT_STATS_INFO CURRENT_LAYER=1",
        ";WIDTH:0.45",
        ";HEIGHT:0.25",
        "G1 X0 Y0",
        "G1 X0 Y30 E1.40316",
        "G1 X30 Y30 E1.40316",
        "G1 X30 Y22 E0.37418",
        "G1 X8 Y22 E1.02898",
        "G1 X8 Y0 E1.02898",
        "G1 X0 Y0 E0.37418",
    ]
    # Vertical-arm infill (X in [0.45, 7.65], Y from 0.45 to 29.55).
    y = 0.45
    while y <= 21.6:
        lines.append(f"G1 X0.45 Y{y:.2f}")
        lines.append(f"G1 X7.65 Y{y:.2f} E0.33676")
        y += 0.45
    # Top-arm infill (X in [0.45, 29.55], Y from 22.05 to 29.55).
    while y <= 29.55:
        lines.append(f"G1 X0.45 Y{y:.2f}")
        lines.append(f"G1 X29.55 Y{y:.2f} E1.36107")
        y += 0.45

    gcode = tmp_path / "l_shape.gcode"
    gcode.write_text("\n".join(lines), encoding="utf-8")
    sweep = flow_sweep_by_region(gcode, 1, tolerance_steps=3)
    assert sweep["tolerance_map"]["bottom_right"] is None
    assert sweep["regions"]["bottom_right"]["status"] == "insufficient_material"
    assert sweep["tolerance_map"]["top_left"] is not None
    assert sweep["tolerance_map"]["top_left"] > 0


def test_difference_verifier_uses_passed_after_layer() -> None:
    arr = np.zeros((30, 30), dtype=np.uint8)
    arr[5:25, 5:25] = 200
    verifier = DifferenceVerifier(tolerance={"full": 0.01})
    verdict = verifier.verify(
        plan_id="p_after",
        before=arr,
        after=arr,
        fix={"before_layer": 15, "fix_layer": 20},
        defect_class="under_extrusion",
        region="full",
        after_layer=25,
    )
    assert verdict.before_layer == 15
    assert verdict.after_layer == 25
    assert verdict.layer == 25

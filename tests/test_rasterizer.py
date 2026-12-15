"""Unit tests for the deterministic G-code extrusion path rasterizer."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from gbac.rasterizer import (
    BBOX_MARGIN_MM,
    PX_PER_MM,
    SUPERSAMPLE_FACTOR,
    RasterFrame,
    parse_gcode,
    render_gcode_text,
    render_layer,
)
from gbac.verifier import DifferenceVerifier, region_slice

INLINE_SNIPPET = """
; Preamble prime line outside the part
G90
M83
G92 E0
G1 X5.0 Y50.0 F6000
G1 X25.0 Y50.0 E1.0
;LAYER_CHANGE
SET_PRINT_STATS_INFO CURRENT_LAYER=1
G1 X10.0 Y10.0 F12000
G1 X20.0 Y10.0 E0.5
G1 X20.0 Y20.0 E0.5
G1 X10.0 Y20.0 E0.5
G1 X10.0 Y10.0 E0.5
G1 E-0.8 F2100
G0 X10.0 Y13.0 F12000
G1 E0.8 F2100
G1 X20.0 Y13.0 E0.5
G0 X10.0 Y17.0 F12000
G1 X20.0 Y17.0 E0.5
; Travel-only move across middle should not draw
G0 X15.0 Y15.0 F12000
;LAYER_CHANGE
SET_PRINT_STATS_INFO CURRENT_LAYER=2
G1 X12.0 Y12.0 F12000
G1 X18.0 Y12.0 E0.3
G1 X18.0 Y18.0 E0.3
G1 X12.0 Y18.0 E0.3
G1 X12.0 Y12.0 E0.3
"""


def test_parse_gcode_excludes_preamble_and_travel_moves_and_tracks_job_bbox() -> None:
    layers, bbox = parse_gcode(INLINE_SNIPPET.splitlines())

    # Union across layers 1 and 2 is [10, 20] x [10, 20]; prime line at Y50 is excluded.
    assert bbox == pytest.approx(
        (
            10.0 - BBOX_MARGIN_MM,
            10.0 - BBOX_MARGIN_MM,
            20.0 + BBOX_MARGIN_MM,
            20.0 + BBOX_MARGIN_MM,
        )
    )
    assert len(layers[1]) == 6
    assert len(layers[2]) == 4
    # Travel cursor G0 X10 Y13 updated the start of the first infill line.
    assert (layers[1][4].x0, layers[1][4].y0, layers[1][4].x1, layers[1][4].y1) == (
        10.0,
        13.0,
        20.0,
        13.0,
    )


def test_parse_gcode_handles_relative_xyz_and_absolute_e() -> None:
    snippet_abs_e = """
    G90
    M82
    G92 E0
    ;LAYER_CHANGE
    G1 X0 Y0
    G91
    G1 X10 Y0 E0.4
    G1 X0 Y10 E0.8
    G1 X-10 Y0 E0.8
    """
    layers, bbox = parse_gcode(snippet_abs_e.splitlines())
    assert len(layers[1]) == 2
    assert (layers[1][0].x0, layers[1][0].y0, layers[1][0].x1, layers[1][0].y1) == (
        0.0,
        0.0,
        10.0,
        0.0,
    )
    assert (layers[1][1].x0, layers[1][1].y0, layers[1][1].x1, layers[1][1].y1) == (
        10.0,
        0.0,
        10.0,
        10.0,
    )
    assert bbox == pytest.approx((-5.0, -5.0, 15.0, 15.0))


def test_render_holds_job_bbox_and_scale_fixed_across_layers() -> None:
    f1 = render_gcode_text(INLINE_SNIPPET, 1)
    f2 = render_gcode_text(INLINE_SNIPPET, 2)

    assert isinstance(f1, RasterFrame)
    assert f1.px_per_mm == PX_PER_MM == 10.0
    assert f1.bbox == f2.bbox
    assert f1.image.size == f2.image.size
    assert f1.image.mode == "L"
    # 20 mm span * 10 px/mm = 200 px -> rounded up to multiple of 3 = 201 px
    assert f1.image.size == (201, 201)
    assert f1.image.size[0] % 3 == 0
    assert f1.image.size[1] % 3 == 0
    assert f1.image.info["px_per_mm"] == 10.0
    assert f1.image.info["bbox"] == f1.bbox

    # Every verifier region divides the raster cleanly.
    rows, cols = region_slice(f1.image.height, f1.image.width, "center")
    assert (rows.stop - rows.start, cols.stop - cols.start) == (67, 67)


def test_render_draws_commanded_paths_deterministically_and_leaves_background_zero() -> None:
    f1_a = render_gcode_text(INLINE_SNIPPET, 1)
    f1_b = render_gcode_text(INLINE_SNIPPET, 1)
    arr_a = np.asarray(f1_a.image)
    arr_b = np.asarray(f1_b.image)
    assert np.array_equal(arr_a, arr_b)

    # Margin at (5.5mm, 5.5mm) -> pixel (5, 195) must be 0 (not drawn).
    assert arr_a[195, 5] == 0
    # Center infill at Y=13mm (y_max=25mm -> py = (25 - 13)*10 = 120), X=15mm (px=100) must be drawn.
    assert arr_a[120, 100] == 255
    # Travel-only point (15mm, 15mm) -> (py=100, px=100) must remain 0.
    assert arr_a[100, 100] == 0


def test_render_layer_reads_file_and_validates_inputs(tmp_path: Path) -> None:
    gcode_file = tmp_path / "part.gcode"
    gcode_file.write_text(INLINE_SNIPPET, encoding="utf-8")

    frame = render_layer(gcode_file, 1)
    assert frame.layer == 1
    assert frame.px_per_mm == 10.0

    with pytest.raises(FileNotFoundError):
        render_layer(tmp_path / "missing.gcode", 1)
    with pytest.raises(ValueError, match="layer must be >= 1"):
        render_layer(gcode_file, 0)
    with pytest.raises(ValueError, match="not found"):
        render_layer(gcode_file, 99)


def test_verifier_with_tolerance_none_accepts_raster_frame_and_stays_unset() -> None:
    f1 = render_gcode_text(INLINE_SNIPPET, 1)
    f2 = render_gcode_text(INLINE_SNIPPET, 2)
    verdict = DifferenceVerifier(tolerance=None).verify(
        plan_id="p",
        before=f1,
        after=f2,
        fix={"before_layer": 1, "fix_layer": 2},
        defect_class="under_extrusion",
        region="center",
    )
    assert verdict.verdict == "inconclusive"
    assert verdict.reason == "tolerance_unset"


def test_supersampled_stroke_width_varies_continuously_with_flow() -> None:
    assert SUPERSAMPLE_FACTOR == 8
    # At 8x supersampling (80 px/mm), 1.00, 0.95, 0.90, and 0.70 must all stay distinct.
    f_100 = render_gcode_text(INLINE_SNIPPET, 1, flow_override=1.00)
    f_095 = render_gcode_text(INLINE_SNIPPET, 1, flow_override=0.95)
    f_090 = render_gcode_text(INLINE_SNIPPET, 1, flow_override=0.90)
    f_070 = render_gcode_text(INLINE_SNIPPET, 1, flow_override=0.70)

    sum_100 = int(np.sum(np.asarray(f_100.image, dtype=np.int64)))
    sum_095 = int(np.sum(np.asarray(f_095.image, dtype=np.int64)))
    sum_090 = int(np.sum(np.asarray(f_090.image, dtype=np.int64)))
    sum_070 = int(np.sum(np.asarray(f_070.image, dtype=np.int64)))
    assert sum_100 > sum_095 > sum_090 > sum_070
    assert f_095.px_per_mm == f_100.px_per_mm == 10.0
    assert f_095.bbox == f_100.bbox
    assert f_095.image.mode == "L"


def test_raster_frame_source_scales_de_by_extrude_factor(tmp_path: Path) -> None:
    from gbac.capture import CaptureNode, RasterFrameSource
    from gbac.mock_transport import MockTransport
    from gbac.moonraker import MoonrakerClient

    gcode_file = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "frames"
        / "00-neptune4pro-detect-under-extrude.gcode"
    )
    client = MoonrakerClient(MockTransport())
    source = RasterFrameSource(gcode_file, client=client)
    capture = CaptureNode(
        client,
        source,
        runs_dir=tmp_path / "runs",
        run_id="run_flow_scale",
        mode="mock",
    )

    png_100 = source.frame(20, 1)
    bundle_100 = capture.capture(20, 1)
    assert png_100 == bundle_100.top_bytes

    client.gcode_script("M221 S105")
    png_105 = source.frame(20, 1)
    bundle_105 = capture.capture(20, 1)
    assert png_105 == bundle_105.top_bytes
    assert png_105 != png_100

"""Tests for Phase 11 G-code-derived canned fixtures and real ground truth."""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import urllib.request
from pathlib import Path

import pytest

from gbac import contracts
from gbac.api import compute_accuracy, create_server
from gbac.audit import AuditLog
from gbac.ground_truth import (
    classify_flow_ratio,
    generate_ground_truth_for_run,
    summarize_gcode_layers,
)
from gbac.capture import RasterFrameSource
from gbac.rasterizer import parse_gcode
from gbac.vision import ScriptedVision

ROOT = Path(__file__).resolve().parents[1]
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
CANNED_VISION = ROOT / "fixtures" / "canned_vision.json"
REAL_RUN_DIR = ROOT / "runs" / "run_20261211T062604_0fc1bb"


def _populate_sample_audit(run_dir: Path, run_id: str) -> None:
    """Copy the local reference audit log if present, else synthesize one."""
    source_audit = REAL_RUN_DIR / "audit.jsonl"
    if source_audit.is_file():
        shutil.copy2(source_audit, run_dir / "audit.jsonl")
        return

    canned = json.loads(CANNED_VISION.read_text(encoding="utf-8"))
    # Mirror the reference run's inspected layers [5, 10, 15, 20]: layers 5/10 clean,
    # layer 15 missed as clean (1/2 under_extrusion recall), layer 20 detected.
    reports_by_layer = {
        5: canned["by_layer"]["5"],
        10: canned["by_layer"]["10"],
        15: canned["default"],
        20: canned["by_layer"]["20"],
    }
    audit = AuditLog(run_dir / "audit.jsonl", run_id, "mock")
    for layer, report in reports_by_layer.items():
        audit.write(
            stage="capture",
            event="layer_captured",
            layer=layer,
            payload={"run_id": run_id, "layer": layer, "mode": "mock"},
        )
        audit.write(
            stage="vision",
            event="vision_result",
            layer=layer,
            model="canned",
            payload={
                "layer": layer,
                "model": "canned",
                "source": "scripted",
                "status": "ok",
                "parse_ok": True,
                "latency_ms": 120 + layer,
                "report": report,
            },
        )


def test_canned_vision_byte_identical_frames_have_identical_labels() -> None:
    raster = RasterFrameSource(DETECT_GCODE)
    vision = ScriptedVision(CANNED_VISION)
    with open(DETECT_GCODE, "r", encoding="utf-8", errors="ignore") as handle:
        parsed_layers, _bbox = parse_gcode(handle)

    by_digest: dict[str, list[int]] = {}
    for layer in sorted(parsed_layers):
        if not parsed_layers[layer]:
            continue
        png = raster.frame(layer, attempt=1)
        digest = hashlib.sha256(png).hexdigest()
        by_digest.setdefault(digest, []).append(layer)

    repeated_groups = [layers for layers in by_digest.values() if len(layers) > 1]
    assert repeated_groups, "expected multiple layers with byte-identical raster PNGs"
    assert any(15 in grp and 20 in grp for grp in repeated_groups)

    for grp in repeated_groups:
        first_report = vision.report_for(grp[0])
        for layer in grp[1:]:
            other_report = vision.report_for(layer)
            assert other_report["primary_class"] == first_report["primary_class"]
            assert other_report["region"] == first_report["region"]
            assert other_report["severity"] == first_report["severity"]


def test_every_canned_vision_label_agrees_with_flow_ratio() -> None:
    summaries = summarize_gcode_layers(DETECT_GCODE)
    data = json.loads(CANNED_VISION.read_text(encoding="utf-8"))
    contracts.validate(contracts.VISION_REPORT, data["default"])

    for layer, metrics in summaries.items():
        key = str(layer)
        assert key in data["by_layer"], f"layer {layer} missing from canned_vision.json"
        report = data["by_layer"][key]
        contracts.validate(contracts.VISION_REPORT, report)
        expected_class = classify_flow_ratio(metrics["flow_ratio"])
        assert report["primary_class"] == expected_class
        if expected_class != "clean":
            assert report["region"] == "full"


def test_generated_ground_truth_covers_every_inspected_layer_and_matches_flow(
    tmp_path: Path,
) -> None:
    run_copy = tmp_path / "runs" / "run_sample"
    run_copy.mkdir(parents=True)
    _populate_sample_audit(run_copy, run_copy.name)

    gt_path = run_copy / "ground_truth.json"
    gt = generate_ground_truth_for_run(run_copy, DETECT_GCODE, output_path=gt_path)
    summaries = summarize_gcode_layers(DETECT_GCODE)

    assert gt_path.is_file()
    assert sorted(int(k) for k in gt["layers"]) == [5, 10, 15, 20]

    for layer_str, entry in gt["layers"].items():
        layer = int(layer_str)
        expected = summaries[layer]
        assert entry["defect_class"] == classify_flow_ratio(entry["flow_ratio"])
        assert entry["defect_class"] == expected["defect_class"]
        assert entry["nominal_width_mm"] == pytest.approx(expected["nominal_width_mm"])
        assert entry["effective_width_mm"] == pytest.approx(
            expected["nominal_width_mm"] * entry["flow_ratio"], abs=1e-3
        )
        assert entry["segment_count"] == expected["segment_count"]
        assert entry["segment_count"] == 71

    if (REAL_RUN_DIR / "ground_truth.json").is_file():
        disk_gt = json.loads((REAL_RUN_DIR / "ground_truth.json").read_text(encoding="utf-8"))
        assert disk_gt["layers"] == gt["layers"]


def test_accuracy_api_computes_real_metrics_with_ground_truth(tmp_path: Path) -> None:
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / REAL_RUN_DIR.name
    run_dir.mkdir(parents=True)
    _populate_sample_audit(run_dir, REAL_RUN_DIR.name)
    generate_ground_truth_for_run(run_dir, DETECT_GCODE)

    direct = compute_accuracy(runs_dir)
    assert direct["has_ground_truth"] is True
    assert direct["runs_with_ground_truth"] == 1
    by_class = {row["defect_class"]: row for row in direct["classes"]}
    assert by_class["clean"]["seeded_count"] == 2
    assert by_class["clean"]["detected_count"] == 2
    assert by_class["clean"]["detection_rate"] == pytest.approx(1.0)
    assert by_class["under_extrusion"]["seeded_count"] == 2
    assert by_class["under_extrusion"]["detected_count"] == 1
    assert by_class["under_extrusion"]["detection_rate"] == pytest.approx(0.5)

    server = create_server(runs_dir, port=0)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/accuracy") as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["has_ground_truth"] is True
        assert len(payload["classes"]) == 2
    finally:
        server.shutdown()
        server.server_close()


def test_measure_first_prompt_contains_no_answer_leaks() -> None:
    from gbac.vision import (
        MEASURE_FIRST_VISION_SYSTEM_PROMPT,
        render_vision_prompt,
    )

    user_text, rendered = render_vision_prompt(
        {"layer": 20},
        system_prompt=MEASURE_FIRST_VISION_SYSTEM_PROMPT,
    )
    lowered = rendered.lower()
    assert "0.70" not in lowered
    assert "70%" not in lowered
    assert "flow_ratio" not in lowered
    assert "layer 20" not in lowered
    assert "dark_gap_pct" in rendered
    assert '"job": {}' in user_text


"""Tests for Phase 14 pre-execution measurement guard."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from gbac.api import get_run_detail
from gbac.config import Job, RunConfig, from_env
from gbac.guard import MeasurementGuard
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.vision import ScriptedVision

ROOT = Path(__file__).resolve().parents[1]
CORRECT_GCODE = ROOT / "fixtures" / "frames" / "01-neptune4pro-correct-under-extrude.gcode"
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"


class _CleanThenFalsePositiveVision(ScriptedVision):
    """Simulates a clean baseline at L5 followed by a high-confidence false positive at L10+."""

    source = "remote"
    model = "simulated-fp-model"

    def __init__(self, fixture: Path, *, trigger_from_layer: int = 10) -> None:
        super().__init__(fixture)
        self.trigger_from_layer = trigger_from_layer

    def report_for(self, layer: int) -> dict:
        if layer >= self.trigger_from_layer:
            return dict(self.by_layer["20"])
        return dict(self.default)


def _software_loop_config(
    tmp_path: Path,
    gcode_path: Path,
    *,
    guard_threshold: float | dict[str, float | None] | None,
) -> RunConfig:
    return RunConfig(
        mode="software_loop",
        software_loop=True,
        job=Job.load(ROOT / "configs" / "job.example.json"),
        gcode_path=gcode_path,
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
        guard_threshold=guard_threshold,
    )


def test_guard_threshold_defaults_unset_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GUARD_THRESHOLD", raising=False)
    assert RunConfig().guard_threshold is None
    assert from_env(None).guard_threshold is None

    cfg = _software_loop_config(tmp_path, DETECT_GCODE, guard_threshold=None)
    pipe = Pipeline.build(cfg, run_id="run_guard_unset")
    pipe.vision = ScriptedVision(ROOT / "fixtures" / "canned_vision.json")
    pipe.planner = CannedPlanner(ROOT / "fixtures" / "canned_plan.json")
    assert isinstance(pipe.guard, MeasurementGuard)

    summary = pipe.run(max_layer=15)
    assert summary["commands_sent"] == 0
    assert summary["plans_proposed"] == 0
    assert summary["guard_blocks"] == 1
    assert summary["human_flags"] == 1

    guard_events = [r for r in pipe.audit.records() if r["event"] == "guard_blocked"]
    assert len(guard_events) == 1
    assert guard_events[0]["payload"]["failed_check"] == "guard_threshold_unset"
    assert guard_events[0]["payload"]["route"] == "escalate"


def test_phase14_false_positive_on_clean_frame_produces_zero_commands_and_escalates(
    tmp_path: Path,
) -> None:
    """Reproduce Phase 12B failure: vision cries under_extrusion on clean frame 8a0c0a60ca15652f."""
    cfg = _software_loop_config(tmp_path, CORRECT_GCODE, guard_threshold=0.02)
    pipe = Pipeline.build(cfg, run_id="run_guard_fp_clean")
    pipe.vision = _CleanThenFalsePositiveVision(
        ROOT / "fixtures" / "canned_vision.json", trigger_from_layer=10
    )
    pipe.planner = CannedPlanner(ROOT / "fixtures" / "canned_plan.json")

    summary = pipe.run(max_layer=15)
    frame10 = (tmp_path / "runs" / "run_guard_fp_clean" / "frames" / "10.png").read_bytes()
    assert frame10.startswith(b"\x89PNG\r\n\x1a\n")
    from gbac.capture import RasterFrameSource

    assert frame10 == RasterFrameSource(CORRECT_GCODE).frame(10, 1)

    assert summary["commands_sent"] == 0
    assert summary["plans_proposed"] == 0
    assert summary["guard_blocks"] >= 1
    assert summary["human_flags"] >= 1

    blocked = [r for r in pipe.audit.records() if r["event"] == "guard_blocked" and r["layer"] == 10]
    assert len(blocked) == 1
    payload = blocked[0]["payload"]
    assert payload["allowed"] is False
    assert payload["route"] == "escalate"
    assert payload["failed_check"] == "threshold_not_met"
    assert payload["roughness"] < 0.02
    assert payload["threshold_used"] == pytest.approx(0.02)

    detail = get_run_detail(tmp_path / "runs", "run_guard_fp_clean")
    layer10 = next(item for item in detail["layers"] if item["layer"] == 10)
    assert layer10["guard"]["event"] == "guard_blocked"
    assert layer10["guard"]["route"] == "escalate"


def test_phase14_true_positive_on_defect_frame_still_produces_command(
    tmp_path: Path,
) -> None:
    """Mirror test: same under_extrusion verdict on real defect frame 284ee420de4e0e7a dispatches M221."""
    cfg = _software_loop_config(tmp_path, DETECT_GCODE, guard_threshold=0.02)
    pipe = Pipeline.build(cfg, run_id="run_guard_tp_defect")
    pipe.vision = ScriptedVision(ROOT / "fixtures" / "canned_vision.json")
    pipe.planner = CannedPlanner(ROOT / "fixtures" / "canned_plan.json")

    summary = pipe.run(max_layer=15)
    frame15 = (tmp_path / "runs" / "run_guard_tp_defect" / "frames" / "15.png").read_bytes()
    assert frame15.startswith(b"\x89PNG\r\n\x1a\n")
    from gbac.capture import RasterFrameSource

    assert frame15 == RasterFrameSource(DETECT_GCODE).frame(15, 1)

    assert summary["guard_blocks"] == 0
    assert summary["plans_proposed"] == 1
    assert summary["commands_sent"] == 1
    assert pipe.client.transport.scripts == ["M221 S105"]

    passed = [r for r in pipe.audit.records() if r["event"] == "guard_passed" and r["layer"] == 15]
    assert len(passed) == 1
    payload = passed[0]["payload"]
    assert payload["allowed"] is True
    assert payload["route"] == "plan"
    assert payload["roughness"] > 0.02
    assert payload["dark_gap_fraction"] > 0.30
    assert payload["delta_roughness"] > 0.0
    assert payload["delta_dark_gap"] > 0.0
    assert payload["reference_layer"] == 5


def test_guard_refuses_when_direction_does_not_match_reference(tmp_path: Path) -> None:
    from gbac.capture import RasterFrameSource

    raster_detect = RasterFrameSource(DETECT_GCODE)
    defect_bytes = raster_detect.frame(20, 1)

    guard = MeasurementGuard(threshold=0.02)
    # Using the same rough frame as reference gives delta_roughness=0, delta_dark_gap=0 -> mismatch
    verdict = guard.evaluate(
        defect_bytes,
        layer=20,
        defect_class="under_extrusion",
        region="full",
        reference_frame=defect_bytes,
        reference_layer=5,
    )
    assert verdict.allowed is False
    assert verdict.route == "escalate"
    assert verdict.failed_check == "reference_direction_mismatch"
    assert verdict.delta_roughness == pytest.approx(0.0)


def test_guard_threshold_env_parsing(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text('GUARD_THRESHOLD={"center": 0.03, "full": 0.02}\n', encoding="utf-8")
    cfg = from_env(env_file)
    assert cfg.guard_threshold == {"center": 0.03, "full": 0.02}

    empty_cfg = from_env(None)
    assert empty_cfg.guard_threshold is None


def test_provisional_guard_threshold_logs_render_and_camera_labels(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GUARD_THRESHOLD", raising=False)
    cfg = from_env(ROOT / ".env.example")
    assert cfg.guard_threshold == pytest.approx(0.02)
    assert cfg.is_provisional_guard_threshold is True

    sw_cfg = _software_loop_config(tmp_path, DETECT_GCODE, guard_threshold=cfg.guard_threshold)
    with caplog.at_level("WARNING", logger="gbac.pipeline"):
        Pipeline.build(sw_cfg, run_id="run_guard_warn")
    joined = " ".join(rec.getMessage() for rec in caplog.records)
    assert "tested on renders only, not camera frames" in joined
    assert "10 px/mm" in joined
    assert "real camera" in joined

"""Regression and behavior tests for GBAC Day 3-7 safety fixes (Fixes 1-4)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from gbac.capture import FrameMissing, FrameSource
from gbac.config import ConfigError, Job, RunConfig, from_env
from gbac.envelope import Envelope
from gbac.guard import ScriptedGuard
from gbac.mock_transport import MockTransport
from gbac.moonraker import MoonrakerClient, MoonrakerError
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.print_job import PrintJob
from gbac.serial_transport import SerialPrinterClient
from gbac.stream_runner import StreamRunner
from gbac.verifier import ScriptedVerifier
from gbac.vision import ScriptedVision, VisionResult

from tests.test_print_job import MarlinStateFakeSerial
from tests.test_serial_transport import FakeMarlinSerial


def _write_layers_gcode(path: Path, num_layers: int, *, z_only: bool = False) -> list[str]:
    lines = ["G90", "M83"]
    for layer in range(1, num_layers + 1):
        if not z_only:
            lines.append(";LAYER_CHANGE")
        lines.append(f"G1 Z{0.2 * layer:.2f} F300")
        lines.append(f"G1 X{10 + layer} Y10 E0.4 F1200")
        lines.append(f"G1 X{10 + layer} Y20 E0.4 F1200")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def _serial_cfg(
    tmp_path: Path,
    frames_dir: Path,
    repo_root: Path,
    *,
    gcode_path: Path,
    mode: str = "serial",
    first_capture_layer: int = 1,
    inspect_every_layers: int = 1,
    fix_delay_layers: int = 0,
    park_x: float | None = None,
    park_y: float | None = None,
    capture_retries: int = 2,
    capture_retry_delay_s: float = 0.0,
) -> RunConfig:
    return RunConfig(
        mode=mode,
        printer="serial",
        serial_port="COM8",
        serial_baud=250000,
        first_capture_layer=first_capture_layer,
        park_x=park_x,
        park_y=park_y,
        frames_dir=frames_dir,
        gcode_path=gcode_path,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        inspect_every_layers=inspect_every_layers,
        fix_delay_layers=fix_delay_layers,
        capture_retries=capture_retries,
        capture_retry_delay_s=capture_retry_delay_s,
    )


# ---------------------------------------------------------------------------
# Fix 1: heaters off after any stop or crash
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("use_print_job", [False, True])
def test_fix1_heaters_off_on_transport_error_callback_error_and_stop(
    tmp_path: Path,
    frames_dir: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    use_print_job: bool,
) -> None:
    gcode_path = tmp_path / "heat_test.gcode"
    _write_layers_gcode(gcode_path, 5)
    runner_cls = PrintJob if use_print_job else StreamRunner

    # (a) Transport error mid-stream
    fake_err = FakeMarlinSerial()
    fake_err.hotend_target = 210.0
    fake_err.bed_target = 60.0
    fake_err.hooks["G1 X12 Y10 E0.4 F1200"] = lambda _c, _i: [
        b"Error:Thermal Runaway, system stopped!\n"
    ]
    fake_err.hooks["M104 S0"] = lambda _c, _i: (
        setattr(fake_err, "hotend_target", 0.0),
        [b"ok\n"],
    )[1]
    fake_err.hooks["M140 S0"] = lambda _c, _i: (
        setattr(fake_err, "bed_target", 0.0),
        [b"ok\n"],
    )[1]
    client_err = SerialPrinterClient("COM8", serial_port=fake_err)
    client_err.open()
    cfg = _serial_cfg(
        tmp_path, frames_dir, repo_root, gcode_path=gcode_path, inspect_every_layers=5
    )
    runner_a = runner_cls(client_err, cfg)
    with pytest.raises(MoonrakerError):
        runner_a.stream(gcode_path)
    assert fake_err.written[-3:-1] == ["M104 S0", "M140 S0"]
    assert fake_err.written[-1] == "M105"
    assert runner_a.abort_record is not None
    assert runner_a.abort_record.heaters_off is not None
    assert runner_a.abort_record.heaters_off["status"] == "sent"
    assert runner_a.abort_record.heaters_off["hotend_target"] == 0.0
    assert runner_a.abort_record.heaters_off["bed_target"] == 0.0
    assert "[safety] heaters_off" in capsys.readouterr().err

    # (b) Capture callback raising
    fake_cb = FakeMarlinSerial()
    fake_cb.hotend_target = 190.0
    fake_cb.bed_target = 60.0
    fake_cb.hooks["M104 S0"] = lambda _c, _i: (
        setattr(fake_cb, "hotend_target", 0.0),
        [b"ok\n"],
    )[1]
    fake_cb.hooks["M140 S0"] = lambda _c, _i: (
        setattr(fake_cb, "bed_target", 0.0),
        [b"ok\n"],
    )[1]
    client_cb = SerialPrinterClient("COM8", serial_port=fake_cb)
    client_cb.open()

    def boom(_layer: int) -> dict[str, Any]:
        raise RuntimeError("boom in capture callback")

    kw = {"inspect_callback": boom} if use_print_job else {"capture_callback": boom}
    runner_b = runner_cls(client_cb, cfg, **kw)
    with pytest.raises(RuntimeError, match="boom in capture callback"):
        runner_b.stream(gcode_path)
    assert fake_cb.written[-3:-1] == ["M104 S0", "M140 S0"]
    assert runner_b.abort_record is not None
    assert runner_b.abort_record.heaters_off["hotend_target"] == 0.0
    assert runner_b.abort_record.heaters_off["bed_target"] == 0.0

    # (c) Deliberate stop_streaming decision
    fake_stop = FakeMarlinSerial()
    client_stop = SerialPrinterClient("COM8", serial_port=fake_stop)
    client_stop.open()

    def stop_cb(_layer: int) -> dict[str, Any]:
        return {"stop_streaming": True}

    kw_stop = (
        {"inspect_callback": stop_cb} if use_print_job else {"capture_callback": stop_cb}
    )
    runner_c = runner_cls(client_stop, cfg, **kw_stop)
    res_stop = runner_c.stream(gcode_path)
    assert res_stop.stopped is True
    assert fake_stop.written[-3:-1] == ["M104 S0", "M140 S0"]

    # Clean run to EOF does NOT send heaters_off
    fake_ok = FakeMarlinSerial()
    client_ok = SerialPrinterClient("COM8", serial_port=fake_ok)
    client_ok.open()
    runner_ok = runner_cls(client_ok, cfg)
    res_ok = runner_ok.stream(gcode_path)
    assert res_ok.stopped is False
    assert "M104 S0" not in fake_ok.written
    assert "M140 S0" not in fake_ok.written

    # Dryrun sends nothing on abort or stop
    fake_dry = FakeMarlinSerial()
    client_dry = SerialPrinterClient("COM8", serial_port=fake_dry)
    client_dry.open()
    dry_cfg = _serial_cfg(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        mode="dryrun",
        inspect_every_layers=5,
    )
    runner_dry = runner_cls(client_dry, dry_cfg, **kw_stop)
    runner_dry.stream(gcode_path)
    assert "M104 S0" not in fake_dry.written
    assert "M140 S0" not in fake_dry.written


def test_fix1_mock_transport_updates_extruder_and_bed_targets_on_heaters_off() -> None:
    transport = MockTransport()
    client = MoonrakerClient(transport)
    assert client.state().hotend_target == 205.0
    assert client.state().bed_target == 60.0
    client.heaters_off()
    assert client.state().hotend_target == 0.0
    assert client.state().bed_target == 0.0


# ---------------------------------------------------------------------------
# Fix 2: one failed photo must not crash the run
# ---------------------------------------------------------------------------


class _FlakyFrameSource(FrameSource):
    def __init__(self, fail_layers: dict[int, int], valid_png: bytes) -> None:
        self._remaining = dict(fail_layers)
        self._png = valid_png

    def describe(self) -> str:
        return "http"

    def frame(self, layer: int, attempt: int) -> bytes:
        left = self._remaining.get(layer, 0)
        if left > 0:
            self._remaining[layer] = left - 1
            raise FrameMissing(f"snapshot returned 500 at layer {layer}")
        return self._png


def test_fix2_capture_config_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GBAC_CAPTURE_RETRIES", raising=False)
    monkeypatch.delenv("GBAC_CAPTURE_RETRY_DELAY_S", raising=False)
    cfg = from_env(env_file=None)
    assert cfg.capture_retries == 2
    assert cfg.capture_retry_delay_s == 0.5

    with pytest.raises(ConfigError, match="capture_retries"):
        RunConfig(capture_retries=-1)
    with pytest.raises(ConfigError, match="capture_retry_delay_s"):
        RunConfig(capture_retry_delay_s=-0.1)


def test_fix2_transient_500_then_200_retries_and_continues(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    from PIL import Image
    import io

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (128, 128, 128)).save(buf, format="PNG")
    valid_png = buf.getvalue()

    cfg = RunConfig(
        mode="mock",
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
        capture_retries=2,
        capture_retry_delay_s=0.0,
    )
    pipe = Pipeline.build(cfg, run_id="run_flaky_once")
    pipe.capture.frame_source = _FlakyFrameSource({5: 1}, valid_png)
    summary = pipe.run(max_layer=5)

    assert summary["layers_inspected"] == [5]
    assert summary["human_flags"] == 0
    events = [r["event"] for r in pipe.audit.records()]
    assert events.count("capture_failed") == 1
    assert events.count("layer_captured") == 1
    assert events.count("capture_abandoned") == 0


def test_fix2_persistent_500_flags_human_and_resumes_without_crashing(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    from PIL import Image
    import io

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (128, 128, 128)).save(buf, format="PNG")
    valid_png = buf.getvalue()

    class _RecordingVision:
        source = "stub"
        model = "stub-vlm"

        def __init__(self) -> None:
            self.calls: list[int] = []

        def analyse(self, bundle, job) -> VisionResult:
            self.calls.append(bundle.layer)
            return VisionResult(
                layer=bundle.layer,
                report={
                    "assessable": True,
                    "primary_class": "clean",
                    "also_visible": [],
                    "severity": "none",
                    "confidence": "high",
                    "region": "full",
                    "location": "whole part",
                    "evidence": ["ok"],
                    "hypotheses": [],
                    "temporal": "unknown",
                    "image_limits": [],
                    "summary": "clean",
                },
                parse_ok=True,
                parse_error=None,
                model=self.model,
                prompt_hash="sha256:test",
                latency_ms=1,
                images_ref=f"state.captures[{bundle.layer}]",
            )

    cfg = RunConfig(
        mode="mock",
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
        capture_retries=2,
        capture_retry_delay_s=0.0,
    )
    pipe = Pipeline.build(cfg, run_id="run_always_500")
    vision_stub = _RecordingVision()
    pipe.vision = vision_stub
    pipe.capture.frame_source = _FlakyFrameSource({5: 99}, valid_png)

    summary = pipe.run(max_layer=10)
    assert summary["layers_inspected"] == [5, 10]
    assert summary["human_flags"] == 1
    assert 5 not in vision_stub.calls
    assert 10 in vision_stub.calls

    events = pipe.audit.records()
    l5_failed = [e for e in events if e["layer"] == 5 and e["event"] == "capture_failed"]
    assert len(l5_failed) == 3
    assert [e["payload"]["attempt"] for e in l5_failed] == [1, 2, 3]
    assert any(e["layer"] == 5 and e["event"] == "capture_abandoned" for e in events)
    assert any(e["layer"] == 5 and e["event"] == "verify_skipped" for e in events)
    assert any(e["layer"] == 5 and e["event"] == "print_resumed" for e in events)
    l5_gate = next(e for e in events if e["layer"] == 5 and e["event"] == "gate_verdict")
    assert l5_gate["payload"]["reason"] == "vision_no_frame"
    assert l5_gate["payload"]["route"] == "escalate"
    assert pipe.state["captures"][5].images["top"]["status"] == "missing"
    assert pipe.state["captures"][5].top_bytes == b""


# ---------------------------------------------------------------------------
# Fix 3: capture at end of layer (boundary and EOF)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("use_print_job", [False, True])
def test_fix3_capture_occurs_after_layer_last_move_and_at_eof(
    tmp_path: Path, frames_dir: Path, repo_root: Path, use_print_job: bool
) -> None:
    gcode_path = tmp_path / "six_layers.gcode"
    lines = _write_layers_gcode(gcode_path, 6)
    # 2 preamble lines + 6 * 4 lines = 26 lines total.
    # Layer k ends at line 2 + 4 * k.
    assert len(lines) == 26

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _serial_cfg(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=1,
        inspect_every_layers=1,
    )
    runner_cls = PrintJob if use_print_job else StreamRunner

    snapshots: list[tuple[int, int, str]] = []

    def on_cap(layer: int) -> dict[str, Any]:
        # Record last movement line written before M400 of this capture
        move_lines = [w for w in fake.written if w.startswith("G1 X")]
        snapshots.append((layer, len(fake.written), move_lines[-1]))
        return {"layer": layer}

    kw = {"inspect_callback": on_cap} if use_print_job else {"capture_callback": on_cap}
    runner = runner_cls(client, cfg, **kw)
    res = runner.stream(gcode_path)

    assert [c.layer for c in res.captures] == [1, 2, 3, 4, 5, 6]
    assert [c.capture_point for c in res.captures] == [
        "boundary",
        "boundary",
        "boundary",
        "boundary",
        "boundary",
        "eof",
    ]
    assert [c.lines_sent for c in res.captures] == [6, 10, 14, 18, 22, 26]
    for layer, _, last_move in snapshots:
        assert last_move == f"G1 X{10 + layer} Y20 E0.4 F1200"


def test_fix3_max_layer_break_captures_max_layer_first(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "six_layers_max4.gcode"
    _write_layers_gcode(gcode_path, 6)

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _serial_cfg(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=1,
        inspect_every_layers=1,
    )
    job = PrintJob(client, cfg, inspect_callback=lambda l: {"layer": l})
    res = job.run(gcode_path, max_layer=4)

    assert res.layers_seen == 4
    assert [c.layer for c in res.captures] == [1, 2, 3, 4]
    assert res.captures[-1].capture_point == "boundary"
    assert "G1 Z1.00 F300" not in fake.written


def test_fix3_z_fallback_captures_end_of_each_layer_and_eof(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "z_fallback_six.gcode"
    _write_layers_gcode(gcode_path, 6, z_only=True)

    fake = MarlinStateFakeSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _serial_cfg(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=1,
        inspect_every_layers=2,
    )
    job = PrintJob(client, cfg, inspect_callback=lambda l: {"layer": l})
    res = job.run(gcode_path)

    assert [c.layer for c in res.captures] == [2, 4, 6]
    assert [c.capture_point for c in res.captures] == ["boundary", "boundary", "eof"]


# ---------------------------------------------------------------------------
# Fix 4: resume order (capture -> resume -> model) and async serial streaming
# ---------------------------------------------------------------------------


def test_fix4a_moonraker_resumes_before_vision_and_repauses_for_correction(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    from gbac.config import Job

    cfg = RunConfig(
        mode="mock",
        job=Job.load(repo_root / "configs" / "job.example.json"),
        frames_dir=frames_dir,
        gcode_path=repo_root / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode",
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    pipe = Pipeline.build(cfg, run_id="run_moonraker_order")
    pipe.run(max_layer=15)

    l15_events = [r["event"] for r in pipe.audit.records() if r["layer"] == 15]
    idx_cap = l15_events.index("layer_captured")
    idx_res1 = l15_events.index("print_resumed")
    idx_vis = l15_events.index("vision_result")
    idx_pause2 = l15_events.index("print_paused")
    idx_cmd = l15_events.index("command_sent")
    res_indices = [i for i, ev in enumerate(l15_events) if ev == "print_resumed"]

    assert idx_cap < idx_res1 < idx_vis < idx_pause2 < idx_cmd < res_indices[1]


def test_fix4b_serial_async_analysis_invariants_i_to_iv(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "eight_layers.gcode"
    _write_layers_gcode(gcode_path, 8)

    # Setup vision/plan fixtures: clean default, under_extrusion at layer 4
    vis_path = tmp_path / "vis.json"
    vis_path.write_text(
        json.dumps(
            {
                "default": {
                    "assessable": True,
                    "primary_class": "clean",
                    "also_visible": [],
                    "severity": "none",
                    "confidence": "high",
                    "region": "full",
                    "location": "whole part",
                    "evidence": ["clean"],
                    "hypotheses": [],
                    "temporal": "unknown",
                    "image_limits": [],
                    "summary": "clean",
                },
                "by_layer": {
                    "4": {
                        "assessable": True,
                        "primary_class": "under_extrusion",
                        "also_visible": [],
                        "severity": "moderate",
                        "confidence": "high",
                        "region": "center",
                        "location": "center",
                        "evidence": ["gaps"],
                        "hypotheses": ["low flow"],
                        "temporal": "new",
                        "image_limits": [],
                        "summary": "under extrusion",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "default": {
                    "decision": "wait",
                    "diagnosis": "clean",
                    "commands": [],
                    "rationale": "ok",
                    "needs_human": False,
                    "expected_effect": "none",
                },
                "by_layer": {
                    "4": {
                        "decision": "plan",
                        "diagnosis": "under extrusion",
                        "commands": ["M221 S105"],
                        "rationale": "bump flow",
                        "needs_human": False,
                        "expected_effect": "more flow",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    cfg = _serial_cfg(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=2,
        inspect_every_layers=2,
        fix_delay_layers=0,
        park_x=5.0,
        park_y=5.0,
    )
    pipe = Pipeline.build(cfg, run_id="run_serial_async_inv")
    fake = MarlinStateFakeSerial()
    pipe.client._injected_port = fake
    pipe.guard = ScriptedGuard()
    pipe.planner = CannedPlanner(plan_path)
    pipe.verifier = ScriptedVerifier("better")

    l4_entered = threading.Event()
    l4_release = threading.Event()
    base_vision = ScriptedVision(vis_path)

    class _BlockingL4Vision:
        source = "scripted"
        model = "canned"

        def analyse(self, bundle, job):
            if bundle.layer == 4:
                l4_entered.set()
                assert l4_release.wait(timeout=5.0)
            return base_vision.analyse(bundle, job)

    pipe.vision = _BlockingL4Vision()
    pipe.preflight()

    stream_holder: dict[str, Any] = {}

    def _run_bg() -> None:
        stream_holder["summary"] = pipe.run()

    bg = threading.Thread(target=_run_bg, daemon=True)
    bg.start()

    assert l4_entered.wait(timeout=5.0)
    # Wait briefly to verify lines continue writing while L4 vision is blocked -> (i)
    deadline = time.monotonic() + 3.0
    wrote_while_blocked = False
    while time.monotonic() < deadline:
        if any("G1 Z1.00 F300" in w for w in fake.written):
            wrote_while_blocked = True
            break
        time.sleep(0.01)
    assert wrote_while_blocked, "Stream did not continue while L4 vision was blocked"

    l4_release.set()
    bg.join(timeout=10.0)
    assert not bg.is_alive()

    # (ii) M221 S105 sent only after M400 (+ G4 P100), with no move line between lock M400 and M221 S105
    fix_idx = fake.written.index("M221 S105")
    prior = fake.written[:fix_idx]
    m400_idx = len(prior) - 1 - prior[::-1].index("M400")
    assert fake.written[m400_idx + 1] == "G4 P100"
    between = fake.written[m400_idx:fix_idx]
    assert not any(c.startswith(("G0 ", "G1 ")) for c in between)

    # (iii) Park-return + prime happen before next streamed line of layer 5 (G1 Z1.00)
    l5_marker_idx = fake.written.index("G1 Z1.00 F300")
    park_idx = fake.written.index("G1 X5 Y5 F3000")
    # resume() emits M109/M114/G90/M83 + return move G1 X... E... before M400 + G90/M83 restore, all < l5_marker_idx
    assert park_idx < l5_marker_idx
    post_park_before_l5 = fake.written[park_idx + 1 : l5_marker_idx]
    assert any("M400" == c for c in post_park_before_l5)
    assert "M83" in post_park_before_l5

    # (iv) stop_streaming at layer 6 stops stream, turns heaters off, and does not resume
    fake_stop = MarlinStateFakeSerial()
    fake_stop.hotend_target = 210.0
    fake_stop.bed_target = 60.0
    fake_stop.hooks["M104 S0"] = lambda _c, _i: (
        setattr(fake_stop, "hotend_target", 0.0),
        [b"ok\n"],
    )[1]
    fake_stop.hooks["M140 S0"] = lambda _c, _i: (
        setattr(fake_stop, "bed_target", 0.0),
        [b"ok\n"],
    )[1]

    pipe_stop = Pipeline.build(cfg, run_id="run_serial_stop_l6")
    pipe_stop.client._injected_port = fake_stop
    pipe_stop.vision = ScriptedVision(vis_path)
    pipe_stop.planner = CannedPlanner(plan_path)
    pipe_stop.guard = ScriptedGuard()
    pipe_stop.verifier = ScriptedVerifier("worse")  # triggers rollback + pending_rollback at layer 6
    pipe_stop.preflight()

    # Wait at L6 vision briefly if needed, ensure stop happens before EOF layer 8 completes
    summary_stop = pipe_stop.run()
    assert summary_stop["stream"]["stopped"] is True
    assert "M104 S0" in fake_stop.written
    assert "M140 S0" in fake_stop.written
    assert fake_stop.hotend_target == 0.0
    assert fake_stop.bed_target == 0.0


def test_fix4b_serial_retake_escalates_with_audit_note(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "four_layers.gcode"
    _write_layers_gcode(gcode_path, 4)

    vis_path = tmp_path / "unassessable.json"
    vis_path.write_text(
        json.dumps(
            {
                "default": {
                    "assessable": False,
                    "primary_class": "clean",
                    "also_visible": [],
                    "severity": "none",
                    "confidence": "low",
                    "region": "full",
                    "location": "whole part",
                    "evidence": ["blocked"],
                    "hypotheses": [],
                    "temporal": "unknown",
                    "image_limits": ["blur"],
                    "summary": "unassessable",
                },
                "by_layer": {},
            }
        ),
        encoding="utf-8",
    )

    cfg = _serial_cfg(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=2,
        inspect_every_layers=2,
    )
    pipe = Pipeline.build(cfg, run_id="run_serial_retake_esc")
    fake = MarlinStateFakeSerial()
    pipe.client._injected_port = fake
    pipe.vision = ScriptedVision(vis_path)
    pipe.preflight()
    summary = pipe.run()

    assert summary["human_flags"] == 2
    retake_notes = [r for r in pipe.audit.records() if r["event"] == "retake_skipped"]
    assert len(retake_notes) == 2
    assert "retake is not possible while printing" in retake_notes[0]["payload"]["note"]
    assert pipe.state["counters"]["retries"]["capture"] == 0

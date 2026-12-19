"""Tests for gbac.print_job.PrintJob, CLI serial wiring, and extrusion state restoration."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from gbac import cli
from gbac.config import ConfigError, Job, RunConfig, from_env
from gbac.guard import ScriptedGuard
from gbac.mock_transport import MockTransport
from gbac.moonraker import MoonrakerClient
from gbac.pipeline import Pipeline
from gbac.print_job import PrintJob
from gbac.serial_transport import SerialPrinterClient
from gbac.verifier import ScriptedVerifier
from gbac.vision import ScriptedVision

from tests.test_serial_transport import FakeMarlinSerial

_PARAM_RE = re.compile(r"\b([XYZE])([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)


class MarlinStateFakeSerial(FakeMarlinSerial):
    """Fake Marlin serial port that models Marlin's modal G90/G91 and M82/M83 rules.

    In Marlin firmware, G90 sets all axes (including E) to absolute mode
    unless M83 is re-sent afterward, and G91 sets all axes to relative mode.
    Tracking E deltas lets tests detect if relative extrusion was lost.
    """

    def __init__(self) -> None:
        super().__init__()
        self.relative_positioning = False
        self.relative_extrusion = False
        self.e_deltas: list[float] = []
        self.state_snapshots_on_extrude: list[tuple[bool, bool, float]] = []

    def _default_reply(self, text: str, family: str) -> list[bytes]:
        if family == "G90":
            self.relative_positioning = False
            self.relative_extrusion = False
            return [b"ok\n"]
        if family == "G91":
            self.relative_positioning = True
            self.relative_extrusion = True
            return [b"ok\n"]
        if family == "M82":
            self.relative_extrusion = False
            return [b"ok\n"]
        if family == "M83":
            self.relative_extrusion = True
            return [b"ok\n"]
        if family == "G92":
            for axis, val_str in _PARAM_RE.findall(text):
                val = float(val_str)
                axis_u = axis.upper()
                if axis_u == "E":
                    self.e = val
                elif axis_u == "X":
                    self.x = val
                elif axis_u == "Y":
                    self.y = val
                elif axis_u == "Z":
                    self.z = val
            return [b"ok\n"]
        if family in ("G0", "G1"):
            for axis, val_str in _PARAM_RE.findall(text):
                val = float(val_str)
                axis_u = axis.upper()
                if axis_u == "X":
                    self.x = (self.x + val) if self.relative_positioning else val
                elif axis_u == "Y":
                    self.y = (self.y + val) if self.relative_positioning else val
                elif axis_u == "Z":
                    self.z = (self.z + val) if self.relative_positioning else val
                elif axis_u == "E":
                    delta = val if self.relative_extrusion else (val - self.e)
                    self.e = (self.e + val) if self.relative_extrusion else val
                    self.e_deltas.append(delta)
                    self.state_snapshots_on_extrude.append(
                        (self.relative_positioning, self.relative_extrusion, self.e)
                    )
            return [b"ok\n"]
        return super()._default_reply(text, family)


def _serial_config(
    tmp_path: Path,
    frames_dir: Path,
    repo_root: Path,
    *,
    gcode_path: Path | None = None,
    first_capture_layer: int = 1,
    inspect_every_layers: int = 1,
    fix_delay_layers: int = 0,
    park_x: float | None = None,
    park_y: float | None = None,
    park_z: float | None = None,
) -> RunConfig:
    return RunConfig(
        mode="serial",
        printer="serial",
        serial_port="COM8",
        serial_baud=250000,
        first_capture_layer=first_capture_layer,
        park_x=park_x,
        park_y=park_y,
        park_z=park_z,
        frames_dir=frames_dir,
        gcode_path=gcode_path,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        inspect_every_layers=inspect_every_layers,
        fix_delay_layers=fix_delay_layers,
    )


def test_pause_and_resume_restores_relative_extrusion_after_positioning_move(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "rel_extrusion.gcode"
    gcode_path.write_text(
        "\n".join(
            [
                "G90",
                "M83",
                ";LAYER_CHANGE",
                "G1 X10 Y10 E0.5 F1200",
                "G1 X20 Y10 E0.5 F1200",
                ";LAYER_CHANGE",
                "G1 X20 Y20 E0.5 F1200",
                "G1 X10 Y20 E0.5 F1200",
                ";LAYER_CHANGE",
                "G1 X10 Y10 E0.5 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    fake = MarlinStateFakeSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _serial_config(tmp_path, frames_dir, repo_root, gcode_path=gcode_path)
    paused_states: list[bool] = []
    m400_seen_before_capture: list[bool] = []

    def inspect_cb(layer: int) -> dict[str, Any]:
        paused_states.append(client.state().is_paused)
        m400_seen_before_capture.append("M400" in fake.written)
        # Simulate a positioning move during pause that in Marlin resets M83 -> M82!
        client.gcode_script("G90\nG0 X150 Y150 F3000")
        assert fake.relative_extrusion is False
        return {"layer": layer}

    job = PrintJob(client, cfg, inspect_callback=inspect_cb)
    result = job.run(gcode_path)

    assert result.layers_seen == 3
    assert paused_states == [True, True, True]
    assert m400_seen_before_capture == [True, True, True]
    assert "M25" not in fake.written
    assert "M24" not in fake.written

    # Every extrusion move in the file must have stayed positive (+0.5 mm),
    # proving M83 was restored before resuming and the extruder gear never rocked backward.
    assert fake.e_deltas == pytest.approx([0.5, 0.5, 0.5, 0.5, 0.5])
    assert all(rel_ext is True for (_rel_pos, rel_ext, _e) in fake.state_snapshots_on_extrude)
    assert fake.relative_extrusion is True


def test_pause_and_resume_restores_absolute_extrusion_and_e_position(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "abs_extrusion.gcode"
    gcode_path.write_text(
        "\n".join(
            [
                "G90",
                "M82",
                "G92 E0",
                ";LAYER_CHANGE",
                "G1 X10 Y10 E1.2 F1200",
                ";LAYER_CHANGE",
                "G1 X20 Y10 E2.4 F1200",
                ";LAYER_CHANGE",
                "G1 X20 Y20 E3.6 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    fake = MarlinStateFakeSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _serial_config(tmp_path, frames_dir, repo_root, gcode_path=gcode_path)

    def inspect_cb(layer: int) -> dict[str, Any]:
        # Corrupt both extrusion mode (M83) and E coordinate (G92 E0) during pause.
        client.gcode_script("G91\nM83\nG92 E0")
        assert fake.relative_extrusion is True
        return {"layer": layer}

    job = PrintJob(client, cfg, inspect_callback=inspect_cb)
    result = job.run(gcode_path)

    assert result.layers_seen == 3
    assert "M25" not in fake.written
    # Each layer must extrude exactly +1.2 mm (never jump due to corrupted E or M83).
    assert fake.e_deltas == pytest.approx([1.2, 1.2, 1.2])
    assert [snap for snap in fake.state_snapshots_on_extrude] == [
        (False, False, pytest.approx(1.2)),
        (False, False, pytest.approx(2.4)),
        (False, False, pytest.approx(3.6)),
    ]


def test_pause_and_resume_restores_g91_relative_positioning(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "rel_pos.gcode"
    gcode_path.write_text(
        "\n".join(
            [
                "G91",
                "M83",
                ";LAYER_CHANGE",
                "G1 X5 Y0 E0.4 F1200",
                ";LAYER_CHANGE",
                "G1 X0 Y5 E0.4 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    fake = MarlinStateFakeSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _serial_config(tmp_path, frames_dir, repo_root, gcode_path=gcode_path)

    def inspect_cb(layer: int) -> dict[str, Any]:
        client.gcode_script("G90\nG1 X0 Y0 F3000")
        return {"layer": layer}

    job = PrintJob(client, cfg, inspect_callback=inspect_cb)
    job.run(gcode_path)

    assert all(rel_pos is True and rel_ext is True for (rel_pos, rel_ext, _) in fake.state_snapshots_on_extrude)


def test_layer_boundary_uses_layer_change_first_and_z_change_as_fallback(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    # 1. File WITH ;LAYER_CHANGE must ignore prime-line Z and Z-hops.
    with_markers = tmp_path / "with_markers.gcode"
    with_markers.write_text(
        "\n".join(
            [
                "G90",
                "M83",
                "G1 X5 Y5 Z0.25 F3000",  # prime line Z move before ;LAYER_CHANGE
                "G1 X25 Y5 E1.0 F900",
                ";LAYER_CHANGE",
                "G1 Z0.20 F300",
                "G1 X10 Y10 E0.5 F1200",
                "G1 Z0.60 F300",  # mid-layer Z-hop
                "G1 X20 Y10 F3000",
                "G1 Z0.20 F300",
                ";LAYER_CHANGE",
                "G1 Z0.40 F300",
                "G1 X20 Y20 E0.5 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    fake1 = MarlinStateFakeSerial()
    client1 = SerialPrinterClient("COM8", serial_port=fake1)
    client1.open()
    seen1: list[int] = []
    job1 = PrintJob(
        client1,
        _serial_config(tmp_path, frames_dir, repo_root, gcode_path=with_markers),
        inspect_callback=lambda layer: (seen1.append(layer), {"layer": layer})[1],
    )
    res1 = job1.run(with_markers)
    assert res1.layers_seen == 2
    assert seen1 == [1, 2]

    # 2. File WITHOUT ;LAYER_CHANGE falls back to Z changes.
    no_markers = tmp_path / "z_fallback.gcode"
    no_markers.write_text(
        "\n".join(
            [
                "G90",
                "M83",
                "G1 Z0.20 F300",
                "G1 X10 Y10 E0.5 F1200",
                "G1 Z0.40 F300",
                "G1 X20 Y10 E0.5 F1200",
                "G1 Z0.60 F300",
                "G1 X20 Y20 E0.5 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    fake2 = MarlinStateFakeSerial()
    client2 = SerialPrinterClient("COM8", serial_port=fake2)
    client2.open()
    seen2: list[int] = []
    job2 = PrintJob(
        client2,
        _serial_config(tmp_path, frames_dir, repo_root, gcode_path=no_markers),
        inspect_callback=lambda layer: (seen2.append(layer), {"layer": layer})[1],
    )
    res2 = job2.run(no_markers)
    assert res2.layers_seen == 3
    assert seen2 == [1, 2, 3]
    assert "M25" not in fake2.written


def test_serial_mode_runs_inspect_and_correct_path_and_ends_at_eof(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "inspect_correct.gcode"
    lines = ["G90", "M83", "M109 S205"]
    for layer in range(1, 7):
        lines.append(";LAYER_CHANGE")
        lines.append(f"G1 Z{0.2 * layer:.2f} F300")
        lines.append(f"G1 X{10 + layer} Y10 E0.4 F1200")
        lines.append(f"G1 X{10 + layer} Y20 E0.4 F1200")
    gcode_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cfg = _serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=1,
        inspect_every_layers=5,
        fix_delay_layers=0,
        park_x=10.0,
        park_y=10.0,
    )
    pipe = Pipeline.build(cfg, run_id="run_serial_correct")
    assert isinstance(pipe.client, SerialPrinterClient)
    assert isinstance(pipe.print_job, PrintJob)

    # Wire scripted vision + guard so layer 5 triggers a real validator->executor M221 S105 fix.
    vision_fixture = tmp_path / "serial_vision.json"
    vision_fixture.write_text(
        json.dumps(
            {
                "default": {
                    "assessable": True,
                    "primary_class": "clean",
                    "also_visible": [],
                    "severity": "none",
                    "confidence": "high",
                    "region": "full",
                    "location": "top surface",
                    "evidence": ["even lines"],
                    "hypotheses": ["nominal"],
                    "temporal": "unknown",
                    "image_limits": [],
                    "summary": "clean",
                },
                "by_layer": {
                    "5": {
                        "assessable": True,
                        "primary_class": "under_extrusion",
                        "also_visible": [],
                        "severity": "moderate",
                        "confidence": "high",
                        "region": "center",
                        "location": "center infill",
                        "evidence": ["gaps visible"],
                        "hypotheses": ["low flow"],
                        "temporal": "new",
                        "image_limits": [],
                        "summary": "under extrusion at layer 5",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    plan_fixture = tmp_path / "serial_plan.json"
    plan_fixture.write_text(
        json.dumps(
            {
                "default": {
                    "decision": "wait",
                    "diagnosis": "clean",
                    "commands": [],
                    "rationale": "clean",
                    "needs_human": False,
                    "expected_effect": "none",
                },
                "by_layer": {
                    "5": {
                        "decision": "plan",
                        "diagnosis": "under extrusion",
                        "commands": ["M221 S105"],
                        "rationale": "increase flow 5%",
                        "needs_human": False,
                        "expected_effect": "fill gaps",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    from gbac.planner import CannedPlanner

    pipe.vision = ScriptedVision(vision_fixture)
    pipe.planner = CannedPlanner(plan_fixture)
    pipe.guard = ScriptedGuard()
    pipe.verifier = ScriptedVerifier("better")

    fake = MarlinStateFakeSerial()
    pipe.client._injected_port = fake
    pipe.preflight()
    summary = pipe.run()

    # Stream reached EOF on layer 6 and ended automatically.
    assert summary["transport"] == "serial"
    assert summary["stream"]["layers_seen"] == 6
    assert summary["layers_inspected"] == [5]
    assert summary["commands_sent"] == 1
    assert "M221 S105" in fake.written
    assert "M400" in fake.written
    assert "M25" not in fake.written
    assert fake.flow_pct == 105
    # Extrusion mode (M83) remained intact on layer 6 after pause/fix/resume.
    assert fake.relative_extrusion is True
    assert all(rel_ext is True for (_pos, rel_ext, _e) in fake.state_snapshots_on_extrude)


def test_cli_serial_flags_and_pipeline_build_without_touching_mock_or_software_loop(
    tmp_path: Path, frames_dir: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gcode_path = tmp_path / "cli_serial.gcode"
    gcode_path.write_text(
        "\n".join(
            [
                "G90",
                "M83",
                ";LAYER_CHANGE",
                "G1 X10 Y10 E0.5 F1200",
                ";LAYER_CHANGE",
                "G1 X20 Y20 E0.5 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("GBAC_MODE", raising=False)
    monkeypatch.delenv("GBAC_PRINTER", raising=False)
    monkeypatch.delenv("GBAC_SERIAL_PORT", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("PLANNER_BASE_URL", raising=False)

    args = cli.build_parser().parse_args(
        [
            "--mode",
            "serial",
            "--port",
            "COM8",
            "--baud",
            "250000",
            "--print",
            str(gcode_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--frames-dir",
            str(frames_dir),
            "--envelope",
            str(repo_root / "configs" / "envelope.json"),
            "--job",
            str(repo_root / "configs" / "job.example.json"),
        ]
    )
    cfg = cli.apply_args(from_env(env_file=None), args)
    assert cfg.mode == "serial"
    assert cfg.resolved_printer == "serial"
    assert cfg.serial_port == "COM8"
    assert cfg.serial_baud == 250000
    assert cfg.gcode_path == gcode_path

    pipe = Pipeline.build(cfg, run_id="run_cli_serial")
    assert isinstance(pipe.client, SerialPrinterClient)
    assert pipe.client.port == "COM8"
    assert pipe.client.baudrate == 250000
    assert isinstance(pipe.print_job, PrintJob)

    fake = MarlinStateFakeSerial()
    pipe.client._injected_port = fake
    pipe.preflight()
    summary = pipe.run()
    assert summary["stream"]["layers_seen"] == 2
    assert summary["transport"] == "serial"

    # End-to-end cli.main() with serial.Serial monkeypatched to fake serial port.
    import sys
    import types

    fake_cli_port = MarlinStateFakeSerial()
    fake_cli_port.open()
    monkeypatch.setitem(
        sys.modules,
        "serial",
        types.SimpleNamespace(Serial=lambda **_kw: fake_cli_port),
    )
    rc = cli.main(
        [
            "--mode",
            "serial",
            "--port",
            "COM8",
            "--baud",
            "250000",
            "--print",
            str(gcode_path),
            "--runs-dir",
            str(tmp_path / "runs_cli"),
            "--frames-dir",
            str(frames_dir),
            "--envelope",
            str(repo_root / "configs" / "envelope.json"),
            "--job",
            str(repo_root / "configs" / "job.example.json"),
        ]
    )
    assert rc == 0
    assert "G1 X20 Y20 E0.5 F1200" in fake_cli_port.written

    # Leave mock and software_loop paths untouched.
    mock_pipe = Pipeline.build(
        RunConfig(
            mode="mock",
            frames_dir=frames_dir,
            runs_dir=tmp_path / "runs_mock",
            envelope_path=repo_root / "configs" / "envelope.json",
        ),
        run_id="run_mock_unchanged",
    )
    assert isinstance(mock_pipe.client, MoonrakerClient)
    assert isinstance(mock_pipe.client.transport, MockTransport)
    assert mock_pipe.print_job is None

    sw_pipe = Pipeline.build(
        RunConfig(
            mode="software_loop",
            software_loop=True,
            frames_dir=frames_dir,
            runs_dir=tmp_path / "runs_sw",
            envelope_path=repo_root / "configs" / "envelope.json",
        ),
        run_id="run_sw_unchanged",
    )
    assert isinstance(sw_pipe.client, MoonrakerClient)
    assert isinstance(sw_pipe.client.transport, MockTransport)
    assert sw_pipe.print_job is None

    with pytest.raises(ConfigError):
        cli.apply_args(
            from_env(env_file=None),
            cli.build_parser().parse_args(
                ["--print", str(gcode_path), "--gcode", str(tmp_path / "other.gcode")]
            ),
        )

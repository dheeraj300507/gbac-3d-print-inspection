"""Unit tests for host-side G-code StreamRunner using FakeMarlinSerial."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from gbac.config import RunConfig
from gbac.moonraker import MoonrakerError
from gbac.pipeline import Pipeline
from gbac.serial_transport import SerialPrinterClient
from gbac.stream_runner import StreamRunner

from tests.test_serial_transport import FakeMarlinSerial


def _make_serial_config(
    tmp_path: Path,
    frames_dir: Path,
    repo_root: Path,
    *,
    gcode_path: Path | None = None,
    first_capture_layer: int = 3,
    inspect_every_layers: int = 5,
    fix_delay_layers: int = 5,
    park_x: float | None = None,
    park_y: float | None = None,
    park_z: float | None = None,
) -> RunConfig:
    return RunConfig(
        mode="dryrun",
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
        llm_base_url="http://127.0.0.1:8000/v1",
    )


def _write_layers_gcode(
    path: Path, num_layers: int = 5, *, cura_markers: bool = False
) -> list[str]:
    lines = ["G90", "M83"]
    for layer in range(1, num_layers + 1):
        marker = f";LAYER:{layer}" if cura_markers else ";LAYER_CHANGE"
        lines.append(marker)
        lines.append(f"G1 X{10 * layer} Y{10 * layer} F3000")
        lines.append(f"G1 X{10 * layer + 5} Y{10 * layer} F3000")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


@pytest.mark.parametrize("cura_markers", [False, True])
def test_never_captures_on_layer_1_and_captures_on_layer_5(
    tmp_path: Path, frames_dir: Path, repo_root: Path, cura_markers: bool
) -> None:
    gcode_path = tmp_path / "job.gcode"
    _write_layers_gcode(gcode_path, num_layers=5, cura_markers=cura_markers)

    fake = FakeMarlinSerial()
    fake.x = 123.0
    fake.y = 45.0
    fake.z = 1.4
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    assert cfg.first_capture_layer == 3
    seen_layers: list[int] = []

    def on_capture(layer: int) -> dict[str, object]:
        seen_layers.append(layer)
        time.sleep(0.02)
        return {"frame_ok": True, "layer": layer}

    runner = StreamRunner(client, cfg, capture_callback=on_capture)
    result = runner.stream(gcode_path)

    # Layer 1 must NOT trigger capture; only layer 5 satisfies layer >= 3 and layer % 5 == 0
    assert seen_layers == [5]
    assert result.layers_seen == 5
    assert result.aborted is False
    assert [c.layer for c in result.captures] == [5]
    rec = result.captures[0]
    assert rec.lines_sent > 0
    assert rec.park_configured is False
    assert rec.park_position is None
    assert rec.settle_ms_actual >= 0
    assert rec.keepalive_fired is False
    assert rec.frame == {"frame_ok": True, "layer": 5}

    # Verify M85 S0 only sent on open(), never M25/M24, port stays open
    assert fake.written.count("M85 S0") == 1
    assert "M25" not in fake.written
    assert "M24" not in fake.written
    assert fake.closed is False


def test_park_and_settle_configured_vs_unconfigured(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "job_park.gcode"
    _write_layers_gcode(gcode_path, num_layers=5)

    # Branch 1: park coords configured
    fake_parked = FakeMarlinSerial()
    client_parked = SerialPrinterClient(
        "COM8", park_x=0.0, park_y=0.0, park_z=50.0, serial_port=fake_parked
    )
    client_parked.open()
    cfg_parked = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=5,
        park_x=0.0,
        park_y=0.0,
        park_z=50.0,
    )
    runner_parked = StreamRunner(
        client_parked, cfg_parked, capture_callback=lambda layer: {"layer": layer}
    )
    res_parked = runner_parked.stream(gcode_path)
    assert len(res_parked.captures) == 1
    assert res_parked.captures[0].park_configured is True
    assert res_parked.captures[0].park_position == (0.0, 0.0, 50.0)
    # Exact sequence: G90 -> G1 X0 Y0 Z50 F3000 -> M400 -> G4 P500 -> M114
    park_idx = fake_parked.written.index("G1 X0 Y0 Z50 F3000")
    assert fake_parked.written[park_idx - 1 : park_idx + 4] == [
        "G90",
        "G1 X0 Y0 Z50 F3000",
        "M400",
        "G4 P500",
        "M114",
    ]

    # Branch 2: park coords unset
    fake_nopark = FakeMarlinSerial()
    client_nopark = SerialPrinterClient("COM8", serial_port=fake_nopark)
    client_nopark.open()
    cfg_nopark = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=5,
    )
    runner_nopark = StreamRunner(
        client_nopark, cfg_nopark, capture_callback=lambda layer: {"layer": layer}
    )
    res_nopark = runner_nopark.stream(gcode_path)
    assert len(res_nopark.captures) == 1
    assert res_nopark.captures[0].park_configured is False
    assert res_nopark.captures[0].park_position is None
    assert not any(cmd.startswith("G1 X0 Y0 Z") for cmd in fake_nopark.written)


def test_fix_delay_suppresses_second_capture_on_layer_10(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "job10.gcode"
    _write_layers_gcode(gcode_path, num_layers=10)

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    seen_layers: list[int] = []

    def on_capture(layer: int) -> dict[str, object]:
        seen_layers.append(layer)
        return {"correction_dispatched": layer == 5}

    runner = StreamRunner(client, cfg, capture_callback=on_capture)
    result = runner.stream(gcode_path)

    assert seen_layers == [5]
    assert len(result.captures) == 1
    assert result.captures[0].layer == 5


def test_keepalive_fires_and_timeout_aborts_with_unreachable(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "job.gcode"
    _write_layers_gcode(gcode_path, num_layers=6)

    # First verify keepalive_fired=True when callback outlives keepalive_interval_s
    fake_ok = FakeMarlinSerial()
    client_ok = SerialPrinterClient(
        "COM8", keepalive_timeout_s=0.1, serial_port=fake_ok
    )
    client_ok.open()
    cfg = _make_serial_config(
        tmp_path, frames_dir, repo_root, first_capture_layer=3, inspect_every_layers=5
    )
    runner_ok = StreamRunner(
        client_ok,
        cfg,
        capture_callback=lambda layer: (time.sleep(0.08), {"layer": layer})[1],
        keepalive_interval_s=0.03,
    )
    res_ok = runner_ok.stream(gcode_path)
    assert [c.layer for c in res_ok.captures] == [5]
    assert all(cap.keepalive_fired is True for cap in res_ok.captures)

    # Now fail keepalive on M105 during the capture window on layer 5
    fake_dead = FakeMarlinSerial()
    fake_dead.hooks["M105"] = lambda _cmd, _idx: []
    client_dead = SerialPrinterClient(
        "COM8", keepalive_timeout_s=0.05, serial_port=fake_dead
    )
    client_dead.open()

    runner_dead = StreamRunner(
        client_dead,
        cfg,
        capture_callback=lambda layer: (time.sleep(0.15), {"layer": layer})[1],
        keepalive_interval_s=0.03,
    )
    with pytest.raises(MoonrakerError) as exc_info:
        runner_dead.stream(gcode_path)

    assert exc_info.value.kind == "unreachable"
    assert fake_dead.closed is False
    assert runner_dead.abort_record is not None
    assert runner_dead.abort_record.layer == 5
    assert "G1 X60 Y60 F3000" not in fake_dead.written


def test_error_line_mid_stream_aborts_with_printer_text(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "job.gcode"
    _write_layers_gcode(gcode_path, num_layers=5)

    fake = FakeMarlinSerial()
    err_text = "Error:Thermal Runaway, system stopped! Heater_ID: E0"
    fake.hooks["G1 X20 Y20 F3000"] = lambda _cmd, _idx: [
        (err_text + "\n").encode("ascii")
    ]
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _make_serial_config(
        tmp_path, frames_dir, repo_root, first_capture_layer=3, inspect_every_layers=5
    )
    runner = StreamRunner(client, cfg, capture_callback=None)

    with pytest.raises(MoonrakerError) as exc_info:
        runner.stream(gcode_path)

    assert exc_info.value.kind == "http_error"
    assert "Thermal Runaway, system stopped! Heater_ID: E0" in str(exc_info.value)
    assert fake.closed is False
    assert runner.abort_record is not None
    assert runner.abort_record.layer == 2
    assert err_text in runner.abort_record.last_reply
    assert "G1 X30 Y30 F3000" not in fake.written


def test_total_lines_sent_equals_file_line_count_when_no_capture(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "plain.gcode"
    file_lines = [
        "G90",
        "M83",
        ";LAYER_CHANGE",
        "G1 X10 Y10 F3000",
        "G1 X20 Y10 F3000",
        ";LAYER_CHANGE",
        "G1 X20 Y20 F3000",
        "G1 X10 Y20 F3000",
        "M400",
    ]
    gcode_path.write_text("\n".join(file_lines) + "\n", encoding="utf-8")

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _make_serial_config(
        tmp_path, frames_dir, repo_root, first_capture_layer=3, inspect_every_layers=5
    )
    runner = StreamRunner(client, cfg, capture_callback=None)
    result = runner.stream(gcode_path)

    assert result.lines_sent == len(file_lines)
    assert result.captures == ()
    assert result.layers_seen == 2


def test_pipeline_build_and_serial_run_wiring(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "pipe_serial.gcode"
    _write_layers_gcode(gcode_path, num_layers=5)

    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=gcode_path,
        first_capture_layer=3,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    pipe = Pipeline.build(cfg, run_id="run_serial_stream")
    assert isinstance(pipe.client, SerialPrinterClient)

    fake = FakeMarlinSerial()
    pipe.client._injected_port = fake
    pipe.preflight()
    summary = pipe.run(max_layer=5)

    assert summary["transport"] == "serial"
    assert summary["stream"]["layers_seen"] == 5
    assert [cap["layer"] for cap in summary["stream"]["captures"]] == [5]
    assert summary["layers_inspected"] == [5]


def test_both_layer_marker_styles_capture_once_per_layer(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "both_markers.gcode"
    lines = ["G90", "M83"]
    for layer in range(1, 6):
        lines.append(";LAYER_CHANGE")
        lines.append(f";LAYER:{layer - 1}")
        lines.append(f"G1 X{10 * layer} Y{10 * layer} F3000")
    gcode_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=1,
        inspect_every_layers=1,
        fix_delay_layers=0,
    )
    seen_layers: list[int] = []

    def on_capture(layer: int) -> dict[str, object]:
        seen_layers.append(layer)
        return {"layer": layer}

    runner = StreamRunner(client, cfg, capture_callback=on_capture)
    result = runner.stream(gcode_path)

    assert seen_layers == [1, 2, 3, 4, 5]
    assert result.layers_seen == 5
    assert [c.layer for c in result.captures] == [1, 2, 3, 4, 5]
    assert client.state().current_layer is None

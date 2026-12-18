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
    # Exact sequence: G90 -> M83 (restored) -> G1 X0 Y0 Z50 F3000 -> M400 -> G4 P500 -> M114
    park_idx = fake_parked.written.index("G1 X0 Y0 Z50 F3000")
    assert fake_parked.written[park_idx - 2 : park_idx + 4] == [
        "G90",
        "M83",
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

    # With strict `<` suppression, layers < 5 + fix_delay_layers are suppressed,
    # while layer == 5 + fix_delay_layers (the due fix_layer) is captured.
    cfg_due = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    seen_due: list[int] = []
    runner_due = StreamRunner(
        client,
        cfg_due,
        capture_callback=lambda layer: (seen_due.append(layer), {"correction_dispatched": layer == 5})[1],
    )
    res_due = runner_due.stream(gcode_path)
    assert seen_due == [5, 10]
    assert [c.layer for c in res_due.captures] == [5, 10]

    # When fix_delay_layers=6 (suppress until < 11), layer 10 is suppressed.
    cfg_sup = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=5,
        fix_delay_layers=6,
    )
    seen_sup: list[int] = []
    runner_sup = StreamRunner(
        client,
        cfg_sup,
        capture_callback=lambda layer: (seen_sup.append(layer), {"correction_dispatched": layer == 5})[1],
    )
    res_sup = runner_sup.stream(gcode_path)
    assert seen_sup == [5]
    assert len(res_sup.captures) == 1
    assert res_sup.captures[0].layer == 5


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


def test_klipper_fixture_streams_clean_on_fake_marlin_serial(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    fixture_gcode = (
        repo_root / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
    )
    fake = FakeMarlinSerial()
    for klipper_cmd in (
        "BED_MESH_CALIBRATE",
        "SET_PRINT_STATS_INFO",
        "SET_GCODE_OFFSET",
    ):
        fake.hooks[klipper_cmd] = lambda cmd, _idx: [
            f'echo:Unknown command: "{cmd}"\n'.encode("ascii"),
            b"ok\n",
        ]

    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        gcode_path=fixture_gcode,
        first_capture_layer=3,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    runner = StreamRunner(client, cfg, capture_callback=None)
    result = runner.stream(fixture_gcode, max_layer=3)

    assert result.aborted is False
    assert result.layers_seen >= 3
    assert "G90" in fake.written
    assert "M83" in fake.written
    assert not any(
        cmd.startswith(("BED_MESH_CALIBRATE", "SET_PRINT_STATS_INFO", "SET_GCODE_OFFSET"))
        for cmd in fake.written
    )


def test_human_decision_with_safety_flag_or_pending_rollback_stops_streaming(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "stop_on_human.gcode"
    _write_layers_gcode(gcode_path, num_layers=6)

    for extra_payload in (
        {"decision": "human", "safety_flags": ["printer_http_error_at_layer_3"]},
        {"decision": {"next": "human"}, "pending_rollback": True},
    ):
        fake = FakeMarlinSerial()
        client = SerialPrinterClient("COM8", serial_port=fake)
        client.open()
        cfg = _make_serial_config(
            tmp_path,
            frames_dir,
            repo_root,
            first_capture_layer=3,
            inspect_every_layers=3,
            fix_delay_layers=0,
        )
        seen_layers: list[int] = []

        def _make_cb(payload: dict[str, object]):
            def _cb(layer: int) -> dict[str, object]:
                seen_layers.append(layer)
                return dict(payload)

            return _cb

        runner = StreamRunner(client, cfg, capture_callback=_make_cb(extra_payload))
        result = runner.stream(gcode_path)

        assert seen_layers == [3]
        assert result.stopped is True
        assert result.layers_seen == 3
        assert "G1 X40 Y40 F3000" not in fake.written


def test_invoke_callback_does_not_reinvoke_on_callback_value_error(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "err_cb.gcode"
    _write_layers_gcode(gcode_path, num_layers=3)

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=3,
        fix_delay_layers=0,
    )
    calls: list[tuple[int, object]] = []

    def failing_cb(layer: int, pos: tuple[float, float, float]) -> dict[str, object]:
        calls.append((layer, pos))
        raise ValueError("verifier image size mismatch")

    runner = StreamRunner(client, cfg, capture_callback=failing_cb)
    with pytest.raises(ValueError, match="verifier image size mismatch"):
        runner.stream(gcode_path)

    assert len(calls) == 1


def test_stream_runner_marks_serial_state_printing_only_while_streaming(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    gcode_path = tmp_path / "stream_state.gcode"
    _write_layers_gcode(gcode_path, num_layers=3)

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    assert client.state().state == "unknown"

    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=3,
        fix_delay_layers=0,
    )
    states_during_stream: list[str] = []

    def on_capture(layer: int) -> dict[str, object]:
        states_during_stream.append(client.state().state)
        return {"layer": layer}

    runner = StreamRunner(client, cfg, capture_callback=on_capture)
    runner.stream(gcode_path)

    assert states_during_stream == ["printing"]
    assert client.state().state == "unknown"

    # Also resets back to unknown when streaming aborts with MoonrakerError.
    fake.hooks["G1 X20 Y20 F3000"] = lambda _cmd, _idx: [b"Error:Thermal Runaway\n"]
    with pytest.raises(MoonrakerError):
        runner.stream(gcode_path)
    assert client.state().state == "unknown"


def test_stream_progress_lines_and_capture_window_markers_on_stderr(
    tmp_path: Path, frames_dir: Path, repo_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gcode_path = tmp_path / "progress.gcode"
    # Build 205 lines: 2 preamble lines + 3 layers (at lines 3, 53, 153) -> 3 layer changes
    # plus 100-line milestones at lines 100 and 200 = 5 progress lines total.
    lines = ["G90", "M83"]
    lines.append(";LAYER_CHANGE")
    lines.extend(["G1 X10 Y10 F3000"] * 49)
    lines.append(";LAYER_CHANGE")
    lines.extend(["G1 X20 Y20 F3000"] * 99)
    lines.append(";LAYER_CHANGE")
    lines.extend(["G1 X30 Y30 F3000"] * 52)
    assert len(lines) == 205
    gcode_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=3,
        fix_delay_layers=0,
    )
    capsys.readouterr()

    runner = StreamRunner(client, cfg, capture_callback=lambda layer: {"layer": layer})
    result = runner.stream(gcode_path)
    assert result.lines_sent == 205

    captured = capsys.readouterr()
    assert captured.out == ""
    err_lines = captured.err.splitlines()
    progress_lines = [ln for ln in err_lines if ln.startswith("[stream] line ")]
    assert len(progress_lines) == 5
    assert progress_lines[0].startswith("[stream] line 3/205  layer 1  elapsed ")
    assert progress_lines[1].startswith("[stream] line 53/205  layer 2  elapsed ")
    assert progress_lines[2].startswith("[stream] line 100/205  layer 2  elapsed ")
    assert progress_lines[3].startswith("[stream] line 153/205  layer 3  elapsed ")
    assert progress_lines[4].startswith("[stream] line 200/205  layer 3  elapsed ")
    assert "[stream] capture at layer 3" in err_lines
    assert any(ln.startswith("[stream] capture closed at layer 3 ") for ln in err_lines)


def test_stream_abort_emits_abort_record_to_stderr_and_cli(
    tmp_path: Path,
    frames_dir: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gbac import cli

    gcode_path = tmp_path / "abort.gcode"
    _write_layers_gcode(gcode_path, num_layers=3)

    fake = FakeMarlinSerial()
    fake.hooks["G1 X20 Y20 F3000"] = lambda _cmd, _idx: [
        b"Error:Heating failed, system stopped!\n"
    ]
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    cfg = _make_serial_config(
        tmp_path,
        frames_dir,
        repo_root,
        first_capture_layer=3,
        inspect_every_layers=3,
        fix_delay_layers=0,
    )
    capsys.readouterr()

    runner = StreamRunner(client, cfg, capture_callback=None)
    with pytest.raises(MoonrakerError) as exc_info:
        runner.stream(gcode_path)

    err = capsys.readouterr().err
    assert "[stream] abort:" in err
    assert f"lines_sent={runner.abort_record.lines_sent}" in err
    assert "layer=2" in err
    assert "Heating failed, system stopped!" in err

    # Also verify CLI prints abort detail on MoonrakerError carrying StreamAbort fields.
    def _raise_abort(*_args, **_kwargs):
        raise exc_info.value

    monkeypatch.setattr(cli, "apply_args", lambda c, _a: c)
    monkeypatch.setattr(cli, "from_env", lambda: cfg)
    monkeypatch.setattr(cli.Pipeline, "build", staticmethod(_raise_abort))
    rc = cli.main(["--gcode", str(gcode_path)])
    assert rc == 1
    cli_err = capsys.readouterr().err
    assert "stopped:" in cli_err
    assert "abort detail:" in cli_err
    assert f"lines_sent={runner.abort_record.lines_sent}" in cli_err
    assert "layer=2" in cli_err
    assert "Heating failed, system stopped!" in cli_err

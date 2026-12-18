"""Unit tests for the Marlin SerialPrinterClient and PrinterClient seam."""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path
from typing import Callable

import pytest

from gbac.config import ConfigError, RunConfig, from_env
from gbac.mock_transport import MockTransport
from gbac.moonraker import HttpTransport, MoonrakerClient, MoonrakerError
from gbac.pipeline import Pipeline
from gbac.printer_client import PrinterClient
from gbac.serial_transport import SerialPrinterClient, parse_m114


class FakeMarlinSerial:
    """In-memory fake Marlin 2.0.9.7 serial port for deterministic unit tests."""

    def __init__(self) -> None:
        self.is_open = False
        self.closed = False
        self.timeout = 0.1
        self.written: list[str] = []
        self._rx: deque[bytes] = deque()

        # Simulated printer state
        self.x = 0.0
        self.y = 0.0
        self.z = 400.0
        self.e = 0.0
        self.count_a = 0
        self.count_b = 0
        self.count_z = 640000
        self.flow_pct = 100
        self.hotend_temp = 24.5
        self.hotend_target = 0.0
        self.bed_temp = 26.2
        self.bed_target = 0.0

        # Fault/behavior hooks: callable(cmd, call_index) -> list[bytes] | None
        self.hooks: dict[str, Callable[[str, int], list[bytes] | None]] = {}
        self.call_counts: dict[str, int] = {}
        self.override_flow_readback: int | None = None

    def open(self) -> None:
        self.is_open = True
        self.closed = False

    def close(self) -> None:
        self.is_open = False
        self.closed = True

    @property
    def in_waiting(self) -> int:
        return sum(len(chunk) for chunk in self._rx)

    def flush(self) -> None:
        return

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError("port is not open")
        text = data.decode("utf-8").rstrip("\r\n")
        self.written.append(text)
        family = text.split()[0].upper() if text.split() else ""
        idx = self.call_counts.get(text, 0) + 1
        self.call_counts[text] = idx

        hook = self.hooks.get(text) or self.hooks.get(family)
        if hook is not None:
            custom = hook(text, idx)
            if custom is not None:
                for line in custom:
                    self._rx.append(line)
                return len(data)

        for line in self._default_reply(text, family):
            self._rx.append(line)
        return len(data)

    def readline(self) -> bytes:
        if not self.is_open:
            raise OSError("port is not open")
        if self._rx:
            return self._rx.popleft()
        time.sleep(min(self.timeout, 0.02))
        return b""

    def _default_reply(self, text: str, family: str) -> list[bytes]:
        if text == "M85 S0" or family == "M85":
            return [b"ok\n"]
        if text == "M221":
            pct = (
                self.override_flow_readback
                if self.override_flow_readback is not None
                else self.flow_pct
            )
            return [f"echo:E0 Flow: {pct}%\n".encode("ascii"), b"ok\n"]
        if family == "M221":
            for tok in text.split()[1:]:
                if tok.upper().startswith("S"):
                    self.flow_pct = int(round(float(tok[1:])))
            return [b"ok\n"]
        if family == "M114":
            return [
                (
                    f"X:{self.x:.2f} Y:{self.y:.2f} Z:{self.z:.2f} E:{self.e:.2f} "
                    f"Count A:{self.count_a}B:{self.count_b} Z:{self.count_z}\n"
                ).encode("ascii"),
                b"ok\n",
            ]
        if family == "M105":
            return [
                (
                    f"ok T:{self.hotend_temp:.2f} /{self.hotend_target:.2f} "
                    f"B:{self.bed_temp:.2f} /{self.bed_target:.2f} @:0 B@:0\n"
                ).encode("ascii")
            ]
        if family == "M115":
            return [
                (
                    "FIRMWARE_NAME:Marlin 2.0.9.7 (Aug 25 2023 01:49:03) "
                    "PROTOCOL_VERSION:1.0 MACHINE_TYPE:3D Printer EXTRUDER_COUNT:1\n"
                ).encode("ascii"),
                b"Cap:EEPROM:0\n",
                b"Cap:EMERGENCY_PARSER:0\n",
                b"ok\n",
            ]
        if family in ("M104", "M109"):
            for tok in text.split()[1:]:
                if tok.upper().startswith("S"):
                    self.hotend_target = float(tok[1:])
            return [b"ok\n"]
        if family == "M400":
            return [b"echo:busy: processing\n", b"ok\n"]
        if family == "G4":
            return [b"ok\n"]
        if family == "G1":
            for tok in text.split()[1:]:
                upper = tok.upper()
                if upper.startswith("X"):
                    self.x = float(tok[1:])
                elif upper.startswith("Y"):
                    self.y = float(tok[1:])
                elif upper.startswith("Z"):
                    self.z = float(tok[1:])
            return [b"ok\n"]
        return [b"ok\n"]


def test_moonraker_client_satisfies_printer_client_protocol() -> None:
    client = MoonrakerClient(MockTransport())
    assert isinstance(client, PrinterClient)


def test_config_and_pipeline_build_printer_backends(
    tmp_path: Path, frames_dir: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Default behaviour: mock mode -> MockTransport; dryrun -> HttpTransport
    mock_cfg = RunConfig(
        mode="mock",
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
    )
    mock_pipe = Pipeline.build(mock_cfg, run_id="run_default_mock")
    assert isinstance(mock_pipe.client, MoonrakerClient)
    assert isinstance(mock_pipe.client.transport, MockTransport)

    sw_cfg = RunConfig(
        mode="software_loop",
        software_loop=True,
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
    )
    sw_pipe = Pipeline.build(sw_cfg, run_id="run_default_sw")
    assert isinstance(sw_pipe.client, MoonrakerClient)
    assert isinstance(sw_pipe.client.transport, MockTransport)

    live_cfg = RunConfig(
        mode="dryrun",
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        planner_model="qwen4-35b-a3b",
        llm_base_url="http://127.0.0.1:8000/v1",
    )
    live_pipe = Pipeline.build(live_cfg, run_id="run_default_live")
    assert isinstance(live_pipe.client, MoonrakerClient)
    assert isinstance(live_pipe.client.transport, HttpTransport)

    # Explicit GBAC_PRINTER=serial + GBAC_SERIAL_PORT
    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("GBAC_PRINTER", "serial")
    monkeypatch.setenv("GBAC_SERIAL_PORT", "COM8")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("JOB_FILE", str(repo_root / "configs" / "job.example.json"))
    monkeypatch.setenv("ENVELOPE_FILE", str(repo_root / "configs" / "envelope.json"))
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FRAMES_DIR", str(frames_dir))
    serial_cfg = from_env(env_file=None)
    assert serial_cfg.printer == "serial"
    assert serial_cfg.serial_port == "COM8"
    assert serial_cfg.serial_baud == 250000
    serial_pipe = Pipeline.build(serial_cfg, run_id="run_serial")
    assert isinstance(serial_pipe.client, SerialPrinterClient)
    assert isinstance(serial_pipe.client, PrinterClient)
    assert serial_pipe.client.port == "COM8"
    assert serial_pipe.client.baudrate == 250000

    with pytest.raises(ConfigError):
        RunConfig(mode="mock", printer="invalid")

    with pytest.raises(ConfigError):
        Pipeline.build(
            RunConfig(
                mode="dryrun",
                printer="serial",
                serial_port=None,
                frames_dir=frames_dir,
                runs_dir=tmp_path / "runs",
                envelope_path=repo_root / "configs" / "envelope.json",
                llm_base_url="http://127.0.0.1:8000/v1",
            ),
            run_id="run_missing_port",
        )


def test_open_sequence_and_m85_only_on_open() -> None:
    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    assert fake.written[:6] == [
        "M301 P32.37 I3.21 D81.54",
        "M85 S0",
        "M221 S100",
        "G90",
        "M221",
        "M114",
    ]

    client.gcode_script("G90\nG1 X10 Y20 F3000")
    client.state()
    client.pause()
    client.resume()
    client.park_and_settle()
    client.keepalive()
    client.close()

    assert fake.written.count("M85 S0") == 1
    assert fake.closed is True
    # close() must not send any stop/interrupt commands
    assert fake.written[-1] == "M105"


def test_open_raises_moonraker_error_on_bad_flow_readback() -> None:
    fake = FakeMarlinSerial()
    fake.override_flow_readback = 85
    client = SerialPrinterClient("COM8", serial_port=fake)
    with pytest.raises(MoonrakerError, match="M221 S100 verification failed"):
        client.open()
    assert fake.closed is True


def test_normal_stream_and_layer_marker_tracking() -> None:
    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    assert client.state().current_layer is None

    script = "\n".join(
        [
            "; prime line",
            ";LAYER_CHANGE",
            "G1 X10 Y10 F3000 ; first move",
            "M221 S105",
            ";LAYER:2",
            "G1 X20 Y20 F3000",
        ]
    )
    reply = client.gcode_script(script)
    assert reply == "ok"
    assert "G1 X10 Y10 F3000" in fake.written
    assert "M221 S105" in fake.written
    assert "G1 X20 Y20 F3000" in fake.written

    st = client.state()
    assert st.current_layer is None
    assert st.extrude_factor == pytest.approx(1.05)


def test_busy_lines_wait_until_ok() -> None:
    fake = FakeMarlinSerial()
    fake.hooks["G28"] = lambda _cmd, _idx: [
        b"echo:busy: processing\n",
        b"echo:busy: processing\n",
        b"echo:busy: processing\n",
        b"ok\n",
    ]
    client = SerialPrinterClient("COM8", line_timeout_s=0.5, serial_port=fake)
    client.open()
    assert client.gcode_script("G28") == "ok"


def test_resend_recovers_from_line_n() -> None:
    fake = FakeMarlinSerial()
    # open() uses lines 1..6 (M301, M85 S0, M221 S100, G90, M221, M114).
    # First gcode line "G1 X10 F3000" is line 7, second "G1 X20 F3000" is line 8.
    def hook(_cmd: str, idx: int) -> list[bytes] | None:
        if idx == 1:
            return [b"Resend: 7\n", b"ok\n"]
        return None

    fake.hooks["G1 X20 F3000"] = hook
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    reply = client.gcode_script("G1 X10 F3000\nG1 X20 F3000")
    assert reply == "ok"
    # Line 5 and line 6 were replayed after the Resend: 5
    assert fake.written.count("G1 X10 F3000") == 2
    assert fake.written.count("G1 X20 F3000") == 2


def test_error_line_is_fatal_and_carries_printer_text() -> None:
    fake = FakeMarlinSerial()
    fake.hooks["M104"] = lambda _cmd, _idx: [
        b"Error:Heating failed, system stopped! Heater_ID: E0\n"
    ]
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    with pytest.raises(MoonrakerError, match="Heating failed, system stopped! Heater_ID: E0"):
        client.gcode_script("M104 S200")


def test_line_timeout_raises_moonraker_error() -> None:
    fake = FakeMarlinSerial()
    fake.hooks["G1 X10 F3000"] = lambda _cmd, _idx: []
    client = SerialPrinterClient("COM8", line_timeout_s=0.08, serial_port=fake)
    client.open()
    with pytest.raises(MoonrakerError, match="serial timeout"):
        client.gcode_script("G1 X10 F3000")


def test_keepalive_success_and_timeout() -> None:
    fake = FakeMarlinSerial()
    client = SerialPrinterClient("COM8", keepalive_timeout_s=0.08, serial_port=fake)
    client.open()
    assert "T:24.50" in client.keepalive()

    fake.hooks["M105"] = lambda _cmd, _idx: []
    with pytest.raises(MoonrakerError, match="serial timeout"):
        client.keepalive()


def test_m114_parsed_by_field_name_ignoring_count_counters() -> None:
    sample = "X:155.00 Y:170.00 Z:20.00 E:50.00 Count A:12400B:13600 Z:32000\nok\n"
    assert parse_m114(sample) == (155.0, 170.0, 20.0)

    fake = FakeMarlinSerial()
    fake.x = 155.0
    fake.y = 170.0
    fake.z = 20.0
    fake.count_a = 12400
    fake.count_b = 13600
    fake.count_z = 32000
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    st = client.state()
    assert st.position == (155.0, 170.0, 20.0)


def test_state_fields_none_and_park_and_settle_order() -> None:
    fake = FakeMarlinSerial()
    fake.x = 12.5
    fake.y = 34.0
    fake.z = 1.8
    fake.hotend_temp = 200.2
    fake.hotend_target = 200.0
    fake.bed_temp = 60.1
    fake.bed_target = 60.0

    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    st = client.state()

    assert st.position == (12.5, 34.0, 1.8)
    assert st.hotend_temperature == pytest.approx(200.2)
    assert st.hotend_target == pytest.approx(200.0)
    assert st.bed_temperature == pytest.approx(60.1)
    assert st.bed_target == pytest.approx(60.0)
    assert st.extrude_factor == pytest.approx(1.0)
    assert st.is_paused is False

    # Unsupported fields on Marlin 2.0.9.7 must be explicit None
    assert st.current_layer is None
    assert st.total_layer is None
    assert st.print_time is None
    assert st.homed_axes is None
    assert st.idle_state is None
    assert st.sd_active is None
    assert st.sd_progress is None
    assert st.filament_used is None
    assert st.print_duration is None
    assert st.fan_speed is None
    assert st.z_offset_mm is None

    # Pause flag owned by adapter
    client.pause()
    assert client.state().is_paused is True
    assert client.state().state == "paused"
    client.resume()
    assert client.state().is_paused is False

    # park_and_settle order: M400 -> G4 P500 -> M114
    written_before = len(fake.written)
    pos = client.park_and_settle()
    assert pos == (12.5, 34.0, 1.8)
    assert fake.written[written_before:] == ["M400", "G4 P500", "M114"]


def test_error_kinds_and_no_bare_timeout_or_serial_exception(
    tmp_path: Path, frames_dir: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Port that fails to open -> MoonrakerError(kind="unreachable")
    def bad_factory(**_kwargs):
        raise OSError("cannot open port")

    bad_client = SerialPrinterClient("COM8", serial_factory=bad_factory)
    with pytest.raises(MoonrakerError) as open_exc:
        bad_client.open()
    assert open_exc.value.kind == "unreachable"

    # 2. Port raising bare TimeoutError on readline -> MoonrakerError(kind="unreachable")
    class TimeoutPort(FakeMarlinSerial):
        def readline(self) -> bytes:
            raise TimeoutError("serial read timed out")

    t_port = TimeoutPort()
    t_client = SerialPrinterClient("COM8", serial_port=t_port)
    with pytest.raises(MoonrakerError) as timeout_exc:
        t_client.open()
    assert timeout_exc.value.kind == "unreachable"

    # 3. Line timeout -> MoonrakerError(kind="unreachable")
    fake = FakeMarlinSerial()
    fake.hooks["G1 X10 F3000"] = lambda _cmd, _idx: []
    client = SerialPrinterClient("COM8", line_timeout_s=0.05, serial_port=fake)
    client.open()
    with pytest.raises(MoonrakerError) as line_exc:
        client.gcode_script("G1 X10 F3000")
    assert line_exc.value.kind == "unreachable"

    # 4. Keepalive with no reply -> MoonrakerError(kind="unreachable")
    fake.hooks["M105"] = lambda _cmd, _idx: []
    with pytest.raises(MoonrakerError) as ka_exc:
        client.keepalive()
    assert ka_exc.value.kind == "unreachable"

    # 5. Error: line -> MoonrakerError(kind="http_error") carrying printer text
    fake2 = FakeMarlinSerial()
    client2 = SerialPrinterClient("COM8", serial_port=fake2)
    client2.open()
    fake2.hooks["M104"] = lambda _cmd, _idx: [b"Error:MINTEMP triggered\n"]
    with pytest.raises(MoonrakerError) as err_exc:
        client2.gcode_script("M104 S200")
    assert err_exc.value.kind == "http_error"
    assert "MINTEMP triggered" in str(err_exc.value)

    # 6. State readback failure after send -> MoonrakerError(kind="readback_failed")
    fake3 = FakeMarlinSerial()
    client3 = SerialPrinterClient("COM8", serial_port=fake3)
    client3.open()
    client3.gcode_script("M221 S105")
    fake3.hooks["M114"] = lambda _cmd, _idx: [b"GARBAGE\n", b"ok\n"]
    with pytest.raises(MoonrakerError) as rb_exc:
        client3.state()
    assert rb_exc.value.kind == "readback_failed"

    # 7. Mock pipeline builds with pyserial absent (lazy import inside open())
    import sys

    monkeypatch.setitem(sys.modules, "serial", None)
    mock_cfg = RunConfig(
        mode="mock",
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
    )
    mock_pipe = Pipeline.build(mock_cfg, run_id="run_no_pyserial")
    assert isinstance(mock_pipe.client, MoonrakerClient)

    # 8. Verify config parsing of GBAC_FIRST_CAPTURE_LAYER and GBAC_PARK_X/Y/Z
    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("GBAC_PRINTER", "serial")
    monkeypatch.setenv("GBAC_SERIAL_PORT", "COM8")
    monkeypatch.setenv("GBAC_FIRST_CAPTURE_LAYER", "4")
    monkeypatch.setenv("GBAC_PARK_X", "10")
    monkeypatch.setenv("GBAC_PARK_Y", "20")
    monkeypatch.setenv("GBAC_PARK_Z", "30")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("JOB_FILE", str(repo_root / "configs" / "job.example.json"))
    monkeypatch.setenv("ENVELOPE_FILE", str(repo_root / "configs" / "envelope.json"))
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FRAMES_DIR", str(frames_dir))
    env_cfg = from_env(env_file=None)
    assert env_cfg.first_capture_layer == 4
    assert env_cfg.park_coords == (10.0, 20.0, 30.0)


def test_create_port_uses_pyserial_lazily_and_maps_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    calls: list[dict[str, object]] = []
    fake_port = FakeMarlinSerial()
    fake_port.open()

    def fake_serial_ctor(**kwargs: object) -> FakeMarlinSerial:
        calls.append(kwargs)
        return fake_port

    fake_serial_mod = types.SimpleNamespace(Serial=fake_serial_ctor)
    monkeypatch.setitem(sys.modules, "serial", fake_serial_mod)

    client = SerialPrinterClient("COM8", baudrate=250000, timeout_s=5.0, line_timeout_s=10.0)
    returned = client._create_port()
    assert returned is fake_port
    assert calls == [
        {
            "port": "COM8",
            "baudrate": 250000,
            "timeout": 0.25,
            "write_timeout": 5.0,
        }
    ]

    def failing_serial_ctor(**_kwargs: object) -> object:
        raise OSError("could not open port 'COM8': Access is denied.")

    monkeypatch.setitem(
        sys.modules, "serial", types.SimpleNamespace(Serial=failing_serial_ctor)
    )
    with pytest.raises(MoonrakerError) as exc_info:
        client._create_port()
    assert exc_info.value.kind == "unreachable"
    assert "Access is denied." in str(exc_info.value)

    monkeypatch.setitem(sys.modules, "serial", None)
    with pytest.raises(MoonrakerError) as import_exc:
        client._create_port()
    assert import_exc.value.kind == "unreachable"


def test_unknown_command_raises_http_error() -> None:
    fake = FakeMarlinSerial()
    fake.hooks["M420"] = lambda _cmd, _idx: [
        b'echo:Unknown command: "M420"\n',
        b"ok\n",
    ]
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()
    with pytest.raises(MoonrakerError) as exc_info:
        client.gcode_script("M420 V")
    assert exc_info.value.kind == "http_error"
    assert "echo:Unknown command" in str(exc_info.value)
    assert "M420" in str(exc_info.value)


def test_serial_boot_drain_config_and_pipeline_wiring(
    tmp_path: Path, frames_dir: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GBAC_SERIAL_BOOT_DRAIN_S", raising=False)
    default_cfg = from_env(None)
    assert default_cfg.serial_boot_drain_s == pytest.approx(3.0)

    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("GBAC_PRINTER", "serial")
    monkeypatch.setenv("GBAC_SERIAL_PORT", "COM8")
    monkeypatch.setenv("GBAC_SERIAL_BOOT_DRAIN_S", "0.05")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("JOB_FILE", str(repo_root / "configs" / "job.example.json"))
    monkeypatch.setenv("ENVELOPE_FILE", str(repo_root / "configs" / "envelope.json"))
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FRAMES_DIR", str(frames_dir))
    cfg = from_env(env_file=None)
    assert cfg.serial_boot_drain_s == pytest.approx(0.05)

    pipe = Pipeline.build(cfg, run_id="run_boot_drain")
    assert isinstance(pipe.client, SerialPrinterClient)
    assert pipe.client.boot_drain_s == pytest.approx(0.05)

    fake = FakeMarlinSerial()
    fake._rx.append(b"start\n")
    fake._rx.append(b"Marlin 2.0.9.7\n")
    pipe.client._injected_port = fake
    pipe.client.open()
    assert fake.in_waiting == 0
    assert fake.written[:6] == [
        "M301 P32.37 I3.21 D81.54",
        "M85 S0",
        "M221 S100",
        "G90",
        "M221",
        "M114",
    ]

    with pytest.raises(ConfigError):
        RunConfig(mode="mock", serial_boot_drain_s=-0.5)


def test_serial_state_reports_unknown_when_idle_and_paused_when_paused() -> None:
    fake = FakeMarlinSerial()
    fake.hotend_temp = 25.0
    fake.hotend_target = 0.0
    fake.bed_temp = 24.5
    fake.bed_target = 0.0
    client = SerialPrinterClient("COM8", serial_port=fake)
    client.open()

    idle_st = client.state()
    assert idle_st.state == "unknown"
    assert idle_st.is_paused is False

    client.pause()
    paused_st = client.state()
    assert paused_st.state == "paused"
    assert paused_st.is_paused is True

    client.resume()
    resumed_st = client.state()
    assert resumed_st.state == "unknown"
    assert resumed_st.is_paused is False


def test_park_and_settle_preserves_m83_and_respects_m82() -> None:
    fake = FakeMarlinSerial()
    client = SerialPrinterClient(
        "COM8", park_x=20.0, park_y=20.0, serial_port=fake
    )
    client.open()

    client.gcode_script("M83")
    start = len(fake.written)
    client.park_and_settle()
    assert fake.written[start:] == [
        "M114",
        "M105",
        "G90",
        "M83",
        "G1 X20 Y20 F3000",
        "M400",
        "G4 P500",
        "M114",
    ]

    client.gcode_script("M82")
    start = len(fake.written)
    client.park_and_settle()
    assert fake.written[start:] == [
        "M114",
        "M105",
        "G90",
        "G1 X20 Y20 F3000",
        "M400",
        "G4 P500",
        "M114",
    ]


def test_park_retract_standby_and_resume_restore_prime_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Config defaults and .env overrides for GBAC_PARK_RETRACT_MM & GBAC_PARK_STANDBY_C
    monkeypatch.delenv("GBAC_PARK_RETRACT_MM", raising=False)
    monkeypatch.delenv("GBAC_PARK_STANDBY_C", raising=False)
    default_cfg = from_env(env_file=None)
    assert default_cfg.park_retract_mm == pytest.approx(1.5)
    assert default_cfg.park_standby_c == pytest.approx(190.0)

    monkeypatch.setenv("GBAC_PARK_RETRACT_MM", "2.0")
    monkeypatch.setenv("GBAC_PARK_STANDBY_C", "185")
    custom_cfg = from_env(env_file=None)
    assert custom_cfg.park_retract_mm == pytest.approx(2.0)
    assert custom_cfg.park_standby_c == pytest.approx(185.0)

    # 2. Relative extrusion (M83): retract, standby, park -> restore M109, prime during travel back
    fake_rel = FakeMarlinSerial()
    client_rel = SerialPrinterClient("COM8", park_x=20.0, park_y=20.0, serial_port=fake_rel)
    client_rel.open()
    fake_rel.x = 165.0
    fake_rel.y = 155.0
    fake_rel.z = 0.2
    fake_rel.e = 0.0
    fake_rel.hotend_temp = 210.0
    client_rel.gcode_script("M109 S210\nM83")

    start = len(fake_rel.written)
    pos = client_rel.park_and_settle()
    assert pos == (20.0, 20.0, 0.2)
    client_rel.resume()
    seq_rel = fake_rel.written[start:]

    assert seq_rel == [
        "M114",
        "M105",
        "G1 E-1.5 F1800",
        "M104 S190",
        "G90",
        "M83",
        "G1 X20 Y20 F3000",
        "M400",
        "G4 P500",
        "M114",
        "M109 S210",
        "M114",
        "G90",
        "M83",
        "G1 X165 Y155 E1.5 F3000",
        "M400",
    ]

    # 3. Absolute extrusion (M82): retract (E - 1.5), standby, park -> restore, prime during travel back (E)
    fake_abs = FakeMarlinSerial()
    client_abs = SerialPrinterClient("COM8", park_x=20.0, park_y=20.0, serial_port=fake_abs)
    client_abs.open()
    fake_abs.x = 150.0
    fake_abs.y = 160.0
    fake_abs.z = 0.4
    fake_abs.e = 12.5
    fake_abs.hotend_temp = 210.0
    client_abs.gcode_script("M109 S210\nM82")

    start_abs = len(fake_abs.written)
    client_abs.park_and_settle()
    client_abs.resume()
    seq_abs = fake_abs.written[start_abs:]

    assert seq_abs == [
        "M114",
        "M105",
        "G1 E11 F1800",
        "M104 S190",
        "G90",
        "G1 X20 Y20 F3000",
        "M400",
        "G4 P500",
        "M114",
        "M109 S210",
        "M114",
        "G90",
        "G1 X150 Y160 E12.5 F3000",
        "M400",
    ]

    # 4. Short travel too short to absorb full 1.5mm prime -> finishes remainder along path (M83 & M82)
    fake_short_rel = FakeMarlinSerial()
    client_short_rel = SerialPrinterClient("COM8", park_x=150.0, park_y=150.0, serial_port=fake_short_rel)
    client_short_rel.open()
    fake_short_rel.x = 160.0
    fake_short_rel.y = 150.0
    fake_short_rel.z = 0.4
    fake_short_rel.hotend_temp = 210.0
    client_short_rel.gcode_script("M109 S210\nM83")

    start_sr = len(fake_short_rel.written)
    client_short_rel.park_and_settle()
    client_short_rel.resume()
    assert fake_short_rel.written[start_sr:] == [
        "M114",
        "M105",
        "G1 E-1.5 F1800",
        "M104 S190",
        "G90",
        "M83",
        "G1 X150 Y150 F3000",
        "M400",
        "G4 P500",
        "M114",
        "M109 S210",
        "M114",
        "G90",
        "M83",
        "G1 X160 Y150 E0.5 F3000",
        "G1 X170 Y150 E0.5 F1800",
        "G1 X160 Y150 E0.5 F1800",
        "M400",
    ]

    fake_short_abs = FakeMarlinSerial()
    client_short_abs = SerialPrinterClient("COM8", park_x=150.0, park_y=150.0, serial_port=fake_short_abs)
    client_short_abs.open()
    fake_short_abs.x = 160.0
    fake_short_abs.y = 150.0
    fake_short_abs.z = 0.4
    fake_short_abs.e = 12.5
    fake_short_abs.hotend_temp = 210.0
    client_short_abs.gcode_script("M109 S210\nM82")

    start_sa = len(fake_short_abs.written)
    client_short_abs.park_and_settle()
    client_short_abs.resume()
    assert fake_short_abs.written[start_sa:] == [
        "M114",
        "M105",
        "G1 E11 F1800",
        "M104 S190",
        "G90",
        "G1 X150 Y150 F3000",
        "M400",
        "G4 P500",
        "M114",
        "M109 S210",
        "M114",
        "G90",
        "G1 X160 Y150 E11.5 F3000",
        "G1 X170 Y150 E12 F1800",
        "G1 X160 Y150 E12.5 F1800",
        "M400",
    ]

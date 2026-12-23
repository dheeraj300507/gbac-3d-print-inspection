"""Marlin serial transport adapter implementing the PrinterClient protocol.

Measured against the college custom CoreXY printer (Marlin 2.0.9.7 over CH340 USB
at 250000 baud):
- No EEPROM (Cap:EEPROM:0); all session settings reset on reboot.
- No ABL (M420 and M851 are unknown commands).
- No emergency parser (Cap:EMERGENCY_PARSER:0).
- M114 runs in detail mode returning ``Count A:...B:... Z:...`` alongside X/Y/Z.
- No unsolicited bytes emitted while idle (busy: only during blocking commands).
- M221 is accepted and read back via ``M221`` (which proves acceptance, not
  physical extrusion change).
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Callable

from .moonraker import MoonrakerError, PrinterState

_M114_FIELD_RE = re.compile(r"\b([XYZE]):\s*([-+]?\d+(?:\.\d+)?)")
_M105_HOTEND_RE = re.compile(r"\bT:\s*([-+]?\d+(?:\.\d+)?)\s*/\s*([-+]?\d+(?:\.\d+)?)")
_M105_BED_RE = re.compile(r"\bB:\s*([-+]?\d+(?:\.\d+)?)\s*/\s*([-+]?\d+(?:\.\d+)?)")
_M221_FLOW_RE = re.compile(r"\bFlow:\s*([-+]?\d+(?:\.\d+)?)%", re.IGNORECASE)
_M220_SPEED_RE = re.compile(r"^M220\b.*\bS\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)
_EXTRUDE_MODE_RE = re.compile(r"^(M82|M83)\b", re.IGNORECASE)
_RESEND_RE = re.compile(r"\bResend:\s*(\d+)", re.IGNORECASE)
_RESUME_PRIME_MAX_E_PER_MM = 0.05


def _parse_m114_xyze(reply: str) -> tuple[float, float, float, float]:
    """Parse X, Y, Z, and optional E coordinates from an M114 reply by field name only.

    Marlin detail mode appends ``Count A:<steps>B:<steps> Z:<steps>`` after the
    millimeter coordinates. Everything from ``Count`` onward is ignored so the
    step-count fields (including the trailing ``Z:`` step count) never overwrite
    the axis coordinates.
    """
    for raw_line in reply.splitlines():
        line = raw_line.strip()
        if not line or line == "ok" or line.startswith("ok "):
            continue
        coord_part = re.split(r"\bCount\b", line, maxsplit=1)[0]
        fields = {
            name: float(value)
            for name, value in _M114_FIELD_RE.findall(coord_part)
        }
        if "X" in fields and "Y" in fields and "Z" in fields:
            return (fields["X"], fields["Y"], fields["Z"], fields.get("E", 0.0))
    raise MoonrakerError(f"malformed M114 reply: {reply!r}", kind="http_error")


def parse_m114(reply: str) -> tuple[float, float, float]:
    """Parse X, Y, Z coordinates from an M114 reply by field name only."""
    x, y, z, _e = _parse_m114_xyze(reply)
    return (x, y, z)


def parse_m105(reply: str) -> tuple[float, float, float, float]:
    """Parse (hotend_temp, hotend_target, bed_temp, bed_target) from an M105 reply."""
    hotend_match = _M105_HOTEND_RE.search(reply)
    if hotend_match is None:
        raise MoonrakerError(f"malformed M105 reply: {reply!r}", kind="http_error")
    hotend_temp = float(hotend_match.group(1))
    hotend_target = float(hotend_match.group(2))
    bed_match = _M105_BED_RE.search(reply)
    bed_temp = float(bed_match.group(1)) if bed_match else 0.0
    bed_target = float(bed_match.group(2)) if bed_match else 0.0
    return (hotend_temp, hotend_target, bed_temp, bed_target)


def parse_m221(reply: str) -> float:
    """Parse flow percentage from an M221 readback (e.g. ``echo:E0 Flow: 100%``)."""
    match = _M221_FLOW_RE.search(reply)
    if match is None:
        raise MoonrakerError(f"malformed M221 reply: {reply!r}", kind="http_error")
    return float(match.group(1))


def _parse_m115(reply: str) -> dict[str, Any]:
    """Parse M115 key-value metadata and Cap: flags into an info dictionary."""
    info: dict[str, Any] = {"state": "ready", "capabilities": {}}
    lines = [
        line.strip()
        for line in reply.splitlines()
        if line.strip() and line.strip() != "ok"
    ]
    if lines:
        header = lines[0]
        info["raw_header"] = header
        for key in (
            "FIRMWARE_NAME",
            "SOURCE_CODE_URL",
            "PROTOCOL_VERSION",
            "MACHINE_TYPE",
            "EXTRUDER_COUNT",
            "UUID",
        ):
            match = re.search(
                rf"\b{key}:(.*?)(?=\s+[A-Z0-9_]+:|$)",
                header,
            )
            if match:
                val = match.group(1).strip()
                info[key.lower()] = int(val) if key == "EXTRUDER_COUNT" else val
    for line in lines[1:]:
        if line.startswith("Cap:"):
            parts = line.split(":", 2)
            if len(parts) == 3:
                try:
                    info["capabilities"][parts[1]] = int(parts[2])
                except ValueError:
                    info["capabilities"][parts[1]] = parts[2]
    return info


class SerialPrinterClient:
    """Single-owner USB serial client for Marlin 2.0.9.7 printers."""

    def __init__(
        self,
        port: str,
        baudrate: int = 250000,
        *,
        timeout_s: float = 5.0,
        line_timeout_s: float = 10.0,
        keepalive_timeout_s: float = 5.0,
        max_resends: int = 3,
        boot_drain_s: float = 0.0,
        park_x: float | None = None,
        park_y: float | None = None,
        park_z: float | None = None,
        park_retract_mm: float = 1.5,
        park_standby_c: float = 190.0,
        serial_factory: Callable[..., Any] | None = None,
        serial_port: Any = None,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout_s = timeout_s
        self.line_timeout_s = line_timeout_s
        self.keepalive_timeout_s = keepalive_timeout_s
        self.max_resends = max_resends
        self.boot_drain_s = boot_drain_s
        self.park_x = park_x
        self.park_y = park_y
        self.park_z = park_z
        self.park_retract_mm = park_retract_mm
        self.park_standby_c = park_standby_c
        self._serial_factory = serial_factory
        self._injected_port = serial_port

        self._lock = threading.RLock()
        self._port: Any = None
        self._is_open = False
        self._is_paused = False
        self._is_streaming = False
        self._current_layer: int | None = None
        self._speed_factor = 1.0
        self._relative_extrusion = False
        self._park_resume_state: dict[str, Any] | None = None
        self._next_line_num = 1
        self._history: OrderedDict[int, str] = OrderedDict()
        self._cached_info: dict[str, Any] | None = None
        self._last_reply: str = ""
        self._last_m400_done_at: float | None = None
        self._has_sent_command = False

    @property
    def is_open(self) -> bool:
        return self._is_open

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_streaming(self) -> bool:
        return self._is_streaming

    def set_streaming(self, active: bool) -> None:
        with self._lock:
            self._is_streaming = bool(active)

    @property
    def current_layer(self) -> int | None:
        return self._current_layer

    @property
    def last_reply(self) -> str:
        return self._last_reply

    @property
    def last_m400_done_at(self) -> float | None:
        return self._last_m400_done_at

    @property
    def park_coords(self) -> tuple[float, float, float | None] | None:
        if self.park_x is not None and self.park_y is not None:
            return (self.park_x, self.park_y, self.park_z)
        return None

    @property
    def park_configured(self) -> bool:
        return self.park_coords is not None

    def __enter__(self) -> "SerialPrinterClient":
        self.open()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _create_port(self) -> Any:
        if self._injected_port is not None:
            port_obj = self._injected_port
            if hasattr(port_obj, "open") and not getattr(port_obj, "is_open", True):
                port_obj.open()
            return port_obj
        if self._serial_factory is not None:
            return self._serial_factory(
                port=self.port,
                baudrate=self.baudrate,
                timeout=min(0.25, self.line_timeout_s),
            )
        try:
            import serial  # type: ignore[import-not-found]
        except ImportError as exc:
            raise MoonrakerError(
                f"pyserial is required for GBAC_PRINTER=serial: {exc}",
                kind="unreachable",
            ) from exc
        try:
            return serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=min(0.25, self.line_timeout_s),
                write_timeout=self.timeout_s,
            )
        except Exception as exc:
            raise MoonrakerError(
                f"failed to open serial port {self.port!r}: {exc}",
                kind="unreachable",
            ) from exc

    def _drain_boot_banner(self) -> None:
        if self.boot_drain_s <= 0 or self._port is None:
            return
        deadline = time.monotonic() + self.boot_drain_s
        while time.monotonic() < deadline:
            waiting = getattr(self._port, "in_waiting", 0)
            if waiting:
                self._read_line(0.1)
            else:
                time.sleep(0.02)

    def open(self) -> None:
        """Open the serial port and run startup verification: M301, M85 S0, M221 S100, G90, M221, M114."""
        with self._lock:
            if self._is_open:
                return
            try:
                self._port = self._create_port()
                self._drain_boot_banner()
                self._is_open = True
                # Restore tuned hotend PID in RAM after CH340 DTR reset before any other command.
                self._send_line("M301 P32.37 I3.21 D81.54")
                # M85 S0 is sent ONLY here on session open.
                self._send_line("M85 S0")
                self._send_line("M221 S100")
                self._send_line("G90")
                self._relative_extrusion = False
                self._park_resume_state = None
                try:
                    flow_reply = self._send_line("M221")
                    flow_pct = parse_m221(flow_reply)
                except MoonrakerError as exc:
                    if exc.kind == "http_error" and "malformed M221" in str(exc):
                        raise MoonrakerError(
                            str(exc), kind="readback_failed"
                        ) from exc
                    raise
                if abs(flow_pct - 100.0) > 0.5:
                    raise MoonrakerError(
                        f"M221 S100 verification failed: read back {flow_pct:g}%",
                        kind="readback_failed",
                    )
                m114_reply = self._send_line("M114")
                parse_m114(m114_reply)
            except MoonrakerError:
                self._close_quietly()
                raise
            except Exception as exc:
                self._close_quietly()
                raise MoonrakerError(
                    f"failed to open serial port {self.port!r}: {exc}",
                    kind="unreachable",
                ) from exc

    def _close_quietly(self) -> None:
        self._is_open = False
        port_obj = self._port
        self._port = None
        if port_obj is not None:
            try:
                port_obj.close()
            except Exception:
                pass

    def close(self) -> None:
        """Close the port cleanly. Never assumes closing interrupts an active move."""
        with self._lock:
            self._close_quietly()

    def _ensure_open(self) -> None:
        if not self._is_open or self._port is None:
            self.open()

    def _record_history(self, line_num: int, command: str) -> None:
        self._history[line_num] = command
        while len(self._history) > 256:
            self._history.popitem(last=False)

    def _read_line(self, remaining_s: float) -> str | None:
        if self._port is None:
            raise MoonrakerError("serial port is closed", kind="unreachable")
        try:
            if hasattr(self._port, "timeout"):
                try:
                    self._port.timeout = max(0.01, min(0.25, remaining_s))
                except Exception:
                    pass
            raw = self._port.readline()
        except MoonrakerError:
            raise
        except Exception as exc:
            raise MoonrakerError(
                f"serial read failed on {self.port!r}: {exc}",
                kind="unreachable",
            ) from exc
        if raw is None or raw == b"" or raw == "":
            return None
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw).decode("utf-8", errors="replace")
        return str(raw)

    def _write_line(self, command: str) -> None:
        if self._port is None:
            raise MoonrakerError("serial port is closed", kind="unreachable")
        payload = f"{command}\n".encode("ascii")
        try:
            self._port.write(payload)
            if hasattr(self._port, "flush"):
                self._port.flush()
        except MoonrakerError:
            raise
        except Exception as exc:
            raise MoonrakerError(
                f"serial write failed on {self.port!r}: {exc}",
                kind="unreachable",
            ) from exc

    def _drain_trailing_ok_after_resend(self) -> None:
        if self._port is None:
            return
        if getattr(self._port, "in_waiting", 0) > 0:
            trailing = self._read_line(0.05)
            if trailing is not None and trailing.strip() not in ("", "ok"):
                # Non-ok line should not be discarded silently.
                raise MoonrakerError(
                    f"unexpected reply after Resend: {trailing.strip()!r}",
                    kind="http_error",
                )

    def _send_line(
        self,
        command: str,
        *,
        timeout_s: float | None = None,
        _line_num: int | None = None,
        _resend_depth: int = 0,
    ) -> str:
        self._ensure_open()
        eff_timeout = self.line_timeout_s if timeout_s is None else timeout_s
        if _line_num is None:
            line_num = self._next_line_num
            self._next_line_num += 1
            self._record_history(line_num, command)
        else:
            line_num = _line_num

        self._write_line(command)
        collected: list[str] = []
        deadline = time.monotonic() + eff_timeout
        hard_deadline = time.monotonic() + max(eff_timeout * 30.0, eff_timeout)

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or time.monotonic() >= hard_deadline:
                raise MoonrakerError(
                    f"serial timeout after {eff_timeout:g}s waiting for ok on {command!r}",
                    kind="unreachable",
                )
            raw_line = self._read_line(remaining)
            if raw_line is None:
                continue
            text = raw_line.strip()
            if not text:
                continue
            self._last_reply = text
            if (
                "Error:" in text
                or text.lower().startswith("error:")
                or text.lower().startswith("echo:unknown command")
            ):
                raise MoonrakerError(
                    f"printer error on {command!r}: {text}",
                    kind="http_error",
                )
            if "busy:" in text.lower():
                deadline = min(hard_deadline, time.monotonic() + eff_timeout)
                continue
            resend_match = _RESEND_RE.search(text)
            if resend_match is not None:
                target_num = int(resend_match.group(1))
                self._drain_trailing_ok_after_resend()
                if _resend_depth >= self.max_resends:
                    raise MoonrakerError(
                        f"exceeded max resends ({self.max_resends}) at line {target_num}",
                        kind="http_error",
                    )
                if target_num not in self._history:
                    raise MoonrakerError(
                        f"printer requested Resend: {target_num}, not in history",
                        kind="http_error",
                    )
                reply = ""
                for replay_num in range(target_num, line_num + 1):
                    replay_cmd = self._history[replay_num]
                    reply = self._send_line(
                        replay_cmd,
                        timeout_s=eff_timeout,
                        _line_num=replay_num,
                        _resend_depth=_resend_depth + 1,
                    )
                return reply
            if text == "ok" or text.startswith("ok "):
                if text != "ok":
                    collected.append(text)
                return "\n".join(collected) if collected else "ok"
            collected.append(text)

    # -- PrinterClient protocol ---------------------------------------------

    def state(self) -> PrinterState:
        """Query M114, M105, and M221. Fields without a Marlin source are None."""
        with self._lock:
            self._ensure_open()
            try:
                m114_reply = self._send_line("M114")
                position = parse_m114(m114_reply)
                m105_reply = self._send_line("M105")
                hotend_temp, hotend_target, bed_temp, bed_target = parse_m105(
                    m105_reply
                )
                m221_reply = self._send_line("M221")
                flow_pct = parse_m221(m221_reply)
            except MoonrakerError as exc:
                if (
                    self._has_sent_command
                    and exc.kind == "http_error"
                    and "malformed " in str(exc)
                ):
                    raise MoonrakerError(
                        f"state readback failed after send: {exc}",
                        kind="readback_failed",
                    ) from exc
                raise
            if self._is_paused:
                reported_state = "paused"
            elif self._is_streaming:
                reported_state = "printing"
            else:
                reported_state = "unknown"
            return PrinterState(
                state=reported_state,
                current_layer=self._current_layer,
                total_layer=None,
                print_duration=None,
                filament_used=None,
                is_paused=self._is_paused,
                position=position,
                print_time=None,
                homed_axes=None,
                extrude_factor=round(flow_pct / 100.0, 4),
                speed_factor=self._speed_factor,
                z_offset_mm=None,
                hotend_temperature=hotend_temp,
                hotend_target=hotend_target,
                bed_temperature=bed_temp,
                bed_target=bed_target,
                fan_speed=None,
                idle_state=None,
                idle_timeout=None,
                sd_active=None,
                sd_progress=None,
            )

    def gcode_script(self, script: str) -> str:
        """Stream G-code one line at a time without counting layers."""
        with self._lock:
            self._ensure_open()
            last_reply = "ok"
            for raw_line in script.splitlines():
                command = raw_line.split(";", 1)[0].strip()
                if not command:
                    continue
                speed_match = _M220_SPEED_RE.match(command)
                mode_match = _EXTRUDE_MODE_RE.match(command)
                last_reply = self._send_line(command)
                self._has_sent_command = True
                if speed_match is not None:
                    self._speed_factor = round(float(speed_match.group(1)) / 100.0, 4)
                if mode_match is not None:
                    self._relative_extrusion = mode_match.group(1).upper() == "M83"
            return last_reply

    def pause(self) -> str:
        with self._lock:
            self._is_paused = True
            return "ok"

    def resume(self) -> str:
        with self._lock:
            self._is_paused = False
            resume_state = self._park_resume_state
            self._park_resume_state = None
            if resume_state is None:
                return "ok"
            self._ensure_open()
            pre_x, pre_y = resume_state["xy"]
            pre_z = resume_state["z"]
            retract_mm = float(resume_state["retract_mm"])
            pre_e = float(resume_state["pre_e"])
            restore_temp = float(resume_state["hotend_target"])

            if restore_temp > 0:
                self._send_line(f"M109 S{restore_temp:g}")

            cur_x, cur_y, _cur_z, _cur_e = _parse_m114_xyze(self._send_line("M114"))
            dx = pre_x - cur_x
            dy = pre_y - cur_y
            travel_dist = math.hypot(dx, dy)

            self._send_line("G90")
            if self._relative_extrusion:
                self._send_line("M83")

            if retract_mm <= 0:
                if pre_z is not None:
                    self._send_line(f"G1 X{pre_x:g} Y{pre_y:g} Z{pre_z:g} F3000")
                else:
                    self._send_line(f"G1 X{pre_x:g} Y{pre_y:g} F3000")
                self._send_line("M400")
                return "ok"

            prime_travel = min(retract_mm, travel_dist * _RESUME_PRIME_MAX_E_PER_MM)
            remainder = max(0.0, retract_mm - prime_travel)
            cur_e = pre_e - retract_mm

            def _e_arg(delta: float) -> str:
                nonlocal cur_e
                cur_e += delta
                val = delta if self._relative_extrusion else cur_e
                return f"{round(val, 4):g}"

            cmd = (
                f"G1 X{pre_x:g} Y{pre_y:g} Z{pre_z:g}"
                if pre_z is not None
                else f"G1 X{pre_x:g} Y{pre_y:g}"
            )
            if prime_travel > 1e-6:
                cmd += f" E{_e_arg(prime_travel)}"
            cmd += " F3000"
            self._send_line(cmd)

            if remainder > 1e-6:
                ux, uy = (
                    (dx / travel_dist, dy / travel_dist)
                    if travel_dist > 1e-6
                    else (1.0, 0.0)
                )
                step = max(0.5, (remainder / _RESUME_PRIME_MAX_E_PER_MM) / 2.0)
                half1 = remainder / 2.0
                half2 = remainder - half1
                wx = round(pre_x + ux * step, 4)
                wy = round(pre_y + uy * step, 4)
                self._send_line(f"G1 X{wx:g} Y{wy:g} E{_e_arg(half1)} F1800")
                self._send_line(f"G1 X{pre_x:g} Y{pre_y:g} E{_e_arg(half2)} F1800")

            self._send_line("M400")
            return "ok"

    def cancel(self) -> str:
        with self._lock:
            self._is_paused = False
            return "ok"

    def info(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_open()
            reply = self._send_line("M115")
            parsed = _parse_m115(reply)
            self._cached_info = parsed
            return dict(parsed)

    def objects_list(self) -> dict[str, Any]:
        with self._lock:
            caps = (
                dict(self._cached_info.get("capabilities", {}))
                if self._cached_info is not None
                else {}
            )
            return {"objects": [], "backend": "serial", "capabilities": caps}

    # -- analysis window & link health --------------------------------------

    def drain(self, timeout_s: float = 0.05) -> str:
        """Read any buffered bytes after an error without closing the port."""
        with self._lock:
            if not self._is_open or self._port is None:
                return ""
            drained: list[str] = []
            deadline = time.monotonic() + max(0.0, timeout_s)
            while time.monotonic() < deadline:
                waiting = getattr(self._port, "in_waiting", 0)
                if not waiting:
                    break
                try:
                    raw = self._read_line(0.02)
                except MoonrakerError:
                    break
                if not raw:
                    break
                text = raw.strip()
                if text:
                    self._last_reply = text
                    drained.append(text)
            return "\n".join(drained)

    def park_and_settle(
        self, park_xyz: tuple[float, float, float | None] | None = None
    ) -> tuple[float, float, float]:
        """Retract/standby when hot, park (if configured), sync motion, settle 500 ms, and read M114."""
        with self._lock:
            self._ensure_open()
            coords = park_xyz if park_xyz is not None else self.park_coords
            if coords is not None:
                pre_x, pre_y, pre_z, pre_e = _parse_m114_xyze(self._send_line("M114"))
                _, pre_hotend_target, _, _ = parse_m105(self._send_line("M105"))
                if pre_hotend_target > 0:
                    if self.park_retract_mm > 0:
                        retract_cmd = (
                            f"G1 E-{self.park_retract_mm:g} F1800"
                            if self._relative_extrusion
                            else f"G1 E{pre_e - self.park_retract_mm:g} F1800"
                        )
                        self._send_line(retract_cmd)
                    if self.park_standby_c > 0 and pre_hotend_target > self.park_standby_c:
                        self._send_line(f"M104 S{self.park_standby_c:g}")
                    self._park_resume_state = {
                        "xy": (pre_x, pre_y),
                        "z": pre_z if (len(coords) >= 3 and coords[2] is not None) else None,
                        "pre_e": pre_e,
                        "retract_mm": self.park_retract_mm,
                        "hotend_target": pre_hotend_target,
                    }
                else:
                    self._park_resume_state = None
                self._send_line("G90")
                if self._relative_extrusion:
                    self._send_line("M83")
                if len(coords) >= 3 and coords[2] is not None:
                    self._send_line(
                        f"G1 X{coords[0]:g} Y{coords[1]:g} Z{coords[2]:g} F3000"
                    )
                else:
                    self._send_line(f"G1 X{coords[0]:g} Y{coords[1]:g} F3000")
            self._send_line("M400")
            self._last_m400_done_at = time.monotonic()
            self._send_line("G4 P500")
            reply = self._send_line("M114")
            return parse_m114(reply)

    def keepalive(self) -> str:
        """Send M105 and raise MoonrakerError if the printer fails to reply in time."""
        with self._lock:
            self._ensure_open()
            reply = self._send_line("M105", timeout_s=self.keepalive_timeout_s)
            parse_m105(reply)
            return reply

    def heaters_off(self, *, timeout_s: float = 2.0) -> str:
        """Turn off hotend and heated bed with a short per-line timeout."""
        with self._lock:
            self._ensure_open()
            r1 = self._send_line("M104 S0", timeout_s=timeout_s)
            r2 = self._send_line("M140 S0", timeout_s=timeout_s)
            return f"{r1}; {r2}"

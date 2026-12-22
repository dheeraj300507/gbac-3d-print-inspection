"""One-off diagnostic probe script for the college Marlin printer.

Standalone diagnostic tool (not part of gbac/).
Usage:
    python -m tools.probe_printer --port COM8 --baud 250000 --out probe.txt [--motion]
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

import serial

PORT_QUIET_LIMIT_S = 10.0
BURST_SILENCE_S = 2.0
BURST_COMPLETE_DRAIN_S = 0.5
BOOT_DRAIN_MAX_S = 2.0
BOOT_SILENCE_S = 0.5

_M114_COORD_RE = re.compile(r"\b([XYZ]):\s*([-+]?\d+(?:\.\d+)?)")
_Z_ARG_RE = re.compile(r"\bZ\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)

_FORBIDDEN_COMMANDS = frozenset({
    "M85",
    "M92",
    "M104",
    "M109",
    "M140",
    "M141",
    "M190",
    "M191",
    "M200",
    "M201",
    "M203",
    "M204",
    "M205",
    "M206",
    "M301",
    "M303",
    "M304",
    "M500",
    "M501",
    "M502",
})


class ProbeAbort(RuntimeError):
    """Raised when the printer emits Error:, goes silent >10s, or violates safety."""


@dataclass
class ProbeTimings:
    m400_ms: list[float] = field(default_factory=list)
    burst_sent: int = 0
    burst_ok_count: int = 0
    burst_last_ok_from_start_ms: float | None = None
    burst_last_ok_from_end_ms: float | None = None
    aborted_reason: str | None = None


class SessionLogger:
    """Tee printer output verbatim and session metadata to stdout and --out."""

    def __init__(self, out_file: TextIO) -> None:
        self._out = out_file

    def write_raw(self, text: str) -> None:
        """Write printer reply text verbatim without modification."""
        sys.stdout.write(text)
        sys.stdout.flush()
        self._out.write(text)
        self._out.flush()

    def write_meta(self, line: str) -> None:
        """Write a clearly marked diagnostic/sent line (ending with newline)."""
        if not line.endswith("\n"):
            line += "\n"
        sys.stdout.write(line)
        sys.stdout.flush()
        self._out.write(line)
        self._out.flush()


def _validate_command(
    cmd: str,
    *,
    in_phase2: bool,
    phase2_motion_started: bool,
    relative_mode: bool,
) -> None:
    stripped = cmd.strip()
    if not stripped:
        raise ProbeAbort("Refusing to send empty command")
    tokens = stripped.split()
    opcode = tokens[0].upper()

    if opcode in _FORBIDDEN_COMMANDS:
        raise ProbeAbort(f"Forbidden command blocked by safety rule: {cmd!r}")

    if opcode == "M221" and len(tokens) > 1:
        raise ProbeAbort(f"M221 changes are forbidden by safety rule: {cmd!r}")

    if opcode == "M851" and len(tokens) > 1:
        raise ProbeAbort(f"M851 settings write blocked by safety rule: {cmd!r}")

    if opcode == "M420" and any(t.upper().startswith("S") for t in tokens[1:]):
        raise ProbeAbort(f"M420 settings write blocked by safety rule: {cmd!r}")

    if phase2_motion_started and opcode == "G28":
        raise ProbeAbort(f"G28 after phase 2 begins is forbidden: {cmd!r}")

    if in_phase2 and opcode in {"G0", "G1", "G2", "G3"}:
        z_match = _Z_ARG_RE.search(stripped)
        if z_match is not None:
            if relative_mode:
                raise ProbeAbort(f"Relative Z move blocked in phase 2: {cmd!r}")
            z_val = float(z_match.group(1))
            if z_val < 20.0:
                raise ProbeAbort(f"Z below 20 ({z_val}) forbidden in phase 2: {cmd!r}")


class SerialLineReader:
    """Line-buffered serial reader enforcing the 10-second silence and Error: rules."""

    def __init__(self, ser: serial.Serial, logger: SessionLogger) -> None:
        self._ser = ser
        self._logger = logger
        self._buf = bytearray()

    def _pop_line(self) -> str | None:
        idx = self._buf.find(b"\n")
        if idx == -1:
            return None
        raw_line = bytes(self._buf[: idx + 1])
        del self._buf[: idx + 1]
        text = raw_line.decode("utf-8", errors="replace")
        self._logger.write_raw(text)
        if "Error:" in text:
            raise ProbeAbort(f"Printer reply contained Error: {text.strip()!r}")
        return text

    def flush_partial(self) -> None:
        if self._buf:
            text = bytes(self._buf).decode("utf-8", errors="replace")
            self._buf.clear()
            self._logger.write_raw(text)
            if not text.endswith("\n"):
                self._logger.write_raw("\n")

    def drain_boot(self) -> None:
        start = time.monotonic()
        last_rx = start
        saw_any = False
        while True:
            now = time.monotonic()
            if now - start >= BOOT_DRAIN_MAX_S:
                break
            if saw_any and (now - last_rx) >= BOOT_SILENCE_S:
                break
            if not saw_any and (now - start) >= 1.0:
                break
            waiting = self._ser.in_waiting
            chunk = self._ser.read(waiting if waiting > 0 else 1)
            if chunk:
                saw_any = True
                last_rx = time.monotonic()
                self._buf.extend(chunk)
                while self._pop_line() is not None:
                    pass
        self.flush_partial()

    def read_until_ok(self, context: str) -> list[str]:
        lines: list[str] = []
        while True:
            existing = self._pop_line()
            if existing is not None:
                lines.append(existing)
                stripped = existing.strip()
                if stripped == "ok" or stripped.startswith("ok "):
                    return lines
                continue
            break

        last_rx = time.monotonic()
        while True:
            waiting = self._ser.in_waiting
            chunk = self._ser.read(waiting if waiting > 0 else 1)
            if chunk:
                last_rx = time.monotonic()
                self._buf.extend(chunk)
                while True:
                    line = self._pop_line()
                    if line is None:
                        break
                    lines.append(line)
                    stripped = line.strip()
                    if stripped == "ok" or stripped.startswith("ok "):
                        return lines
            else:
                quiet_s = time.monotonic() - last_rx
                if quiet_s > PORT_QUIET_LIMIT_S:
                    self.flush_partial()
                    raise ProbeAbort(
                        f"Port quiet for {quiet_s:.2f}s (> {PORT_QUIET_LIMIT_S:.0f}s) "
                        f"while waiting for {context}"
                    )

    def read_burst_until_silence(
        self,
        expected_oks: int,
        t_stream_start: float,
        t_stream_end: float,
    ) -> tuple[int, float | None, float | None]:
        ok_count = 0
        last_ok_t: float | None = None
        last_rx = time.monotonic()
        saw_any_bytes = False

        while True:
            waiting = self._ser.in_waiting
            chunk = self._ser.read(waiting if waiting > 0 else 1)
            now = time.monotonic()
            if chunk:
                saw_any_bytes = True
                last_rx = now
                self._buf.extend(chunk)
                while True:
                    line = self._pop_line()
                    if line is None:
                        break
                    stripped = line.strip()
                    if stripped == "ok" or stripped.startswith("ok "):
                        ok_count += 1
                        last_ok_t = time.perf_counter()
            else:
                quiet_s = now - last_rx
                if not saw_any_bytes:
                    if quiet_s > PORT_QUIET_LIMIT_S:
                        self.flush_partial()
                        raise ProbeAbort(
                            f"Port quiet for {quiet_s:.2f}s (> {PORT_QUIET_LIMIT_S:.0f}s) "
                            "after streaming 40 burst lines"
                        )
                else:
                    silence_limit = (
                        BURST_COMPLETE_DRAIN_S
                        if ok_count >= expected_oks
                        else BURST_SILENCE_S
                    )
                    if quiet_s >= silence_limit:
                        break

        self.flush_partial()
        from_start = (
            (last_ok_t - t_stream_start) * 1000.0 if last_ok_t is not None else None
        )
        from_end = (
            (last_ok_t - t_stream_end) * 1000.0 if last_ok_t is not None else None
        )
        return ok_count, from_start, from_end


def _send_and_read(
    ser: serial.Serial,
    reader: SerialLineReader,
    logger: SessionLogger,
    cmd: str,
    *,
    in_phase2: bool = False,
    phase2_motion_started: bool = False,
    relative_mode: bool = False,
) -> list[str]:
    _validate_command(
        cmd,
        in_phase2=in_phase2,
        phase2_motion_started=phase2_motion_started,
        relative_mode=relative_mode,
    )
    logger.write_meta(f">>> {cmd}")
    ser.write(f"{cmd}\n".encode("ascii"))
    ser.flush()
    return reader.read_until_ok(context=cmd)


def _has_valid_m114(lines: list[str]) -> bool:
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped == "ok" or stripped.startswith("ok "):
            continue
        coord_part = re.split(r"\bCount\b", stripped, maxsplit=1)[0]
        coords = {k: v for k, v in _M114_COORD_RE.findall(coord_part)}
        if "X" in coords and "Y" in coords and "Z" in coords:
            return True
    return False


def run_probe(port: str, baud: int, out_path: Path, motion: bool) -> ProbeTimings:
    timings = ProbeTimings()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with out_path.open("w", encoding="utf-8", newline="") as out_f:
        logger = SessionLogger(out_f)
        logger.write_meta(f"# probe_printer start: port={port} baud={baud} motion={motion}")

        try:
            with serial.Serial(
                port=port,
                baudrate=baud,
                timeout=0.1,
                write_timeout=5.0,
            ) as ser:
                reader = SerialLineReader(ser, logger)
                logger.write_meta("# draining boot banner (if any)")
                reader.drain_boot()

                # Phase 1: no motion, always runs
                logger.write_meta("# === PHASE 1 (no motion) ===")
                phase1_cmds = (
                    "M115",
                    "M503",
                    "M119",
                    "M105",
                    "M114",
                    "M220",
                    "M221",
                    "M420 V",
                    "M851",
                )
                m114_lines: list[str] = []
                for cmd in phase1_cmds:
                    reply = _send_and_read(ser, reader, logger, cmd)
                    if cmd == "M114":
                        m114_lines = reply

                if not motion:
                    logger.write_meta("# === END (phase 2 skipped; --motion not passed) ===")
                    return timings

                # Phase 2: motion, only with --motion
                logger.write_meta("# === PHASE 2 (motion) ===")
                if not _has_valid_m114(m114_lines):
                    logger.write_meta("# M114 did not show coordinates; homing with G28 first")

                g28_lines = _send_and_read(
                    ser,
                    reader,
                    logger,
                    "G28",
                    in_phase2=True,
                    phase2_motion_started=False,
                )
                if not any(
                    l.strip() == "ok" or l.strip().startswith("ok ") for l in g28_lines
                ):
                    raise ProbeAbort("Refusing phase 2: G28 did not return ok")

                phase2_motion_started = True

                # Verify homed coordinates via M114? No extra commands needed if G28 succeeded,
                # and rule says: Send G28, then G1 Z20 F600, and wait for ok before anything else.
                _send_and_read(
                    ser,
                    reader,
                    logger,
                    "G1 Z20 F600",
                    in_phase2=True,
                    phase2_motion_started=phase2_motion_started,
                )

                # M400 timing (3 repeats)
                logger.write_meta("# --- M400 timing (3 repeats) ---")
                for idx in range(1, 4):
                    _send_and_read(
                        ser,
                        reader,
                        logger,
                        "G1 X50 Y50 F3000",
                        in_phase2=True,
                        phase2_motion_started=phase2_motion_started,
                    )
                    _validate_command(
                        "M400",
                        in_phase2=True,
                        phase2_motion_started=phase2_motion_started,
                        relative_mode=False,
                    )
                    logger.write_meta(">>> M400")
                    t0 = time.perf_counter()
                    ser.write(b"M400\n")
                    ser.flush()
                    reader.read_until_ok(context=f"M400 run {idx}")
                    t1 = time.perf_counter()
                    elapsed_ms = (t1 - t0) * 1000.0
                    timings.m400_ms.append(elapsed_ms)
                    logger.write_meta(f"# M400 run {idx}/3: {elapsed_ms:.2f} ms")

                # Buffer depth test
                logger.write_meta("# --- Buffer depth (40 lines G91 2mm square) ---")
                _send_and_read(
                    ser,
                    reader,
                    logger,
                    "G91",
                    in_phase2=True,
                    phase2_motion_started=phase2_motion_started,
                )

                square_step = (
                    "G1 X2 F3000",
                    "G1 Y2 F3000",
                    "G1 X-2 F3000",
                    "G1 Y-2 F3000",
                )
                burst_lines = [square_step[i % 4] for i in range(40)]
                for line in burst_lines:
                    _validate_command(
                        line,
                        in_phase2=True,
                        phase2_motion_started=phase2_motion_started,
                        relative_mode=True,
                    )
                timings.burst_sent = len(burst_lines)
                logger.write_meta(
                    f">>> [streaming {len(burst_lines)} lines: "
                    "10x (G1 X2 F3000, G1 Y2 F3000, G1 X-2 F3000, G1 Y-2 F3000)]"
                )
                payload = "".join(f"{line}\n" for line in burst_lines).encode("ascii")
                t_stream_start = time.perf_counter()
                ser.write(payload)
                ser.flush()
                t_stream_end = time.perf_counter()

                ok_count, from_start_ms, from_end_ms = reader.read_burst_until_silence(
                    expected_oks=len(burst_lines),
                    t_stream_start=t_stream_start,
                    t_stream_end=t_stream_end,
                )
                timings.burst_ok_count = ok_count
                timings.burst_last_ok_from_start_ms = from_start_ms
                timings.burst_last_ok_from_end_ms = from_end_ms
                logger.write_meta(
                    f"# Buffer depth result: ok_count={ok_count}/{len(burst_lines)}, "
                    f"last_ok_from_stream_start_ms={from_start_ms:.2f} "
                    f"last_ok_from_stream_end_ms={from_end_ms:.2f}"
                    if from_start_ms is not None and from_end_ms is not None
                    else f"# Buffer depth result: ok_count={ok_count}/{len(burst_lines)}, no ok received"
                )

                # Settle back to G90 and M400
                _send_and_read(
                    ser,
                    reader,
                    logger,
                    "G90",
                    in_phase2=True,
                    phase2_motion_started=phase2_motion_started,
                )
                _send_and_read(
                    ser,
                    reader,
                    logger,
                    "M400",
                    in_phase2=True,
                    phase2_motion_started=phase2_motion_started,
                )

                # Final M114
                _send_and_read(
                    ser,
                    reader,
                    logger,
                    "M114",
                    in_phase2=True,
                    phase2_motion_started=phase2_motion_started,
                )
                logger.write_meta("# === END ===")

        except ProbeAbort as exc:
            timings.aborted_reason = str(exc)
            logger.write_meta(f"# ABORTED: {exc}")
        except serial.SerialException as exc:
            timings.aborted_reason = f"Serial error: {exc}"
            logger.write_meta(f"# ABORTED: Serial error: {exc}")

    return timings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="One-off raw Marlin serial diagnostic probe."
    )
    parser.add_argument("--port", required=True, help="Serial port (e.g. COM8)")
    parser.add_argument("--baud", type=int, default=250000, help="Baud rate (default: 250000)")
    parser.add_argument("--out", required=True, help="Output file path for raw session log")
    parser.add_argument(
        "--motion",
        action="store_true",
        help="Run Phase 2 motion tests (G28, G1 Z20, M400 timing, buffer depth)",
    )
    args = parser.parse_args(argv)

    out_path = Path(args.out).resolve()
    timings = run_probe(args.port, args.baud, out_path, args.motion)
    if timings.aborted_reason is not None:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

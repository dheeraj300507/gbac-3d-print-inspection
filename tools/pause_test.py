"""Standalone 3-layer serial pause test using SerialPrinterClient."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import serial

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from gbac.moonraker import MoonrakerError
from gbac.serial_transport import SerialPrinterClient

GCODE_PATH = REPO_ROOT / "tools" / "test_3layer.gcode"
PORT = "COM8"
BAUD = 250000


class _LoggingSerialProxy:
    """Thin proxy around serial.Serial that logs every non-'ok' line received."""

    def __init__(self, inner: serial.Serial, non_ok_log: list[str]) -> None:
        self._inner = inner
        self._non_ok_log = non_ok_log

    @property
    def in_waiting(self) -> int:
        return self._inner.in_waiting

    @property
    def timeout(self) -> float | None:
        return self._inner.timeout

    @timeout.setter
    def timeout(self, value: float | None) -> None:
        self._inner.timeout = value

    def write(self, data: bytes) -> int:
        return self._inner.write(data)

    def flush(self) -> None:
        self._inner.flush()

    def close(self) -> None:
        self._inner.close()

    def readline(self) -> bytes:
        raw = self._inner.readline()
        if raw:
            text = raw.decode("utf-8", errors="replace").strip()
            if text and text != "ok":
                self._non_ok_log.append(text)
                print(f"[PRINTER] {text}", flush=True)
        return raw


def main() -> int:
    non_ok_replies: list[str] = []

    def serial_factory(*, port: str, baudrate: int, timeout: float) -> _LoggingSerialProxy:
        raw_port = serial.Serial(
            port=port,
            baudrate=baudrate,
            timeout=timeout,
            write_timeout=5.0,
        )
        return _LoggingSerialProxy(raw_port, non_ok_replies)

    client = SerialPrinterClient(
        PORT,
        BAUD,
        line_timeout_s=180.0,
        keepalive_timeout_s=5.0,
        boot_drain_s=3.0,
        serial_factory=serial_factory,
    )

    try:
        client.open()
        m301_reply = client.gcode_script("M301 P32.37 I3.21 D81.54")
        print(f"[M301] {m301_reply}", flush=True)
        lines = GCODE_PATH.read_text(encoding="utf-8").splitlines()
        layer_changes = 0

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            if line == ";LAYER_CHANGE":
                layer_changes += 1
                print(f"[HOST] layer_change={layer_changes}", flush=True)
                if layer_changes == 2:
                    client.gcode_script("M400")
                    print("PAUSED", flush=True)
                    client.keepalive()
                    time.sleep(10.0)
                    client.keepalive()
                    time.sleep(10.0)
                    client.keepalive()
                    print("RESUMING", flush=True)
                continue

            client.gcode_script(line)

        print(f"[HOST] completed {len(lines)} lines, non_ok_count={len(non_ok_replies)}", flush=True)
        return 0
    except MoonrakerError as exc:
        print(f"[ERROR] {exc} (kind={exc.kind})", file=sys.stderr, flush=True)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())

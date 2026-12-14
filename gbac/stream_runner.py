"""Host-side G-code streaming loop with capture windows for serial printers."""

from __future__ import annotations

import inspect
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import ConfigError, RunConfig
from .moonraker import MoonrakerError
from .printer_client import PrinterClient

_LAYER_CHANGE_RE = re.compile(r"^;\s*LAYER_CHANGE\b", re.IGNORECASE)
_CURA_LAYER_RE = re.compile(r"^;\s*LAYER:(\d+)\b", re.IGNORECASE)


def _is_layer_marker(line: str) -> bool:
    stripped = line.strip()
    return bool(_LAYER_CHANGE_RE.match(stripped) or _CURA_LAYER_RE.match(stripped))


def _invoke_callback(
    callback: Callable[..., Any],
    layer: int,
    park_position: tuple[float, float, float],
) -> Any:
    try:
        sig = inspect.signature(callback)
        positional = [
            p
            for p in sig.parameters.values()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        has_varargs = any(
            p.kind == inspect.Parameter.VAR_POSITIONAL
            for p in sig.parameters.values()
        )
        if has_varargs or len(positional) >= 2:
            return callback(layer, park_position)
        if len(positional) == 1:
            return callback(layer)
        return callback()
    except (TypeError, ValueError):
        return callback(layer)


@dataclass(frozen=True)
class CaptureRecord:
    layer: int
    lines_sent: int
    park_position: tuple[float, float, float] | None
    park_configured: bool
    settle_ms_actual: int
    keepalive_fired: bool
    frame: Any = None

    def to_dict(self) -> dict[str, Any]:
        frame_payload = (
            self.frame.to_dict()
            if hasattr(self.frame, "to_dict")
            else self.frame
        )
        return {
            "layer": self.layer,
            "lines_sent": self.lines_sent,
            "park_position": (
                list(self.park_position)
                if self.park_position is not None
                else None
            ),
            "park_configured": self.park_configured,
            "settle_ms_actual": self.settle_ms_actual,
            "keepalive_fired": self.keepalive_fired,
            "frame": frame_payload,
        }


@dataclass(frozen=True)
class StreamAbort:
    lines_sent: int
    layer: int
    last_reply: str
    error: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines_sent": self.lines_sent,
            "layer": self.layer,
            "last_reply": self.last_reply,
            "error": self.error,
        }


@dataclass(frozen=True)
class StreamResult:
    lines_sent: int
    layers_seen: int
    captures: tuple[CaptureRecord, ...]
    aborted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines_sent": self.lines_sent,
            "layers_seen": self.layers_seen,
            "captures": [record.to_dict() for record in self.captures],
            "aborted": self.aborted,
        }


class StreamRunner:
    """Line-by-line G-code streamer owning capture windows and keepalives."""

    def __init__(
        self,
        client: PrinterClient,
        config: RunConfig,
        *,
        capture_callback: Callable[..., Any] | None = None,
        keepalive_interval_s: float = 20.0,
    ) -> None:
        if keepalive_interval_s <= 0:
            raise ConfigError("keepalive_interval_s must be positive")
        self.client = client
        self.config = config
        self.capture_callback = capture_callback
        self.keepalive_interval_s = keepalive_interval_s
        self.captures: list[CaptureRecord] = []
        self.abort_record: StreamAbort | None = None
        self._suppress_until_layer: int | None = None

    def notify_correction_dispatched(self, layer: int) -> None:
        """Suppress captures for `config.fix_delay_layers` layers after `layer`."""
        if self.config.fix_delay_layers > 0:
            self._suppress_until_layer = layer + self.config.fix_delay_layers

    def _should_capture(self, layer: int) -> bool:
        if layer < self.config.first_capture_layer:
            return False
        if (
            self._suppress_until_layer is not None
            and layer <= self._suppress_until_layer
        ):
            return False
        return layer % self.config.inspect_every_layers == 0

    def _run_capture_window(
        self,
        layer: int,
        lines_sent: int,
        callback: Callable[..., Any],
    ) -> CaptureRecord:
        park_coords = self.config.park_coords
        if park_coords is None:
            park_coords = getattr(self.client, "park_coords", None)
        park_configured = park_coords is not None

        if hasattr(self.client, "park_and_settle"):
            if park_coords is not None:
                try:
                    raw_pos = self.client.park_and_settle(park_coords)
                except TypeError:
                    raw_pos = self.client.park_and_settle()
            else:
                raw_pos = self.client.park_and_settle()
            settled_pos = (
                float(raw_pos[0]),
                float(raw_pos[1]),
                float(raw_pos[2]),
            )
        else:
            st = self.client.state()
            settled_pos = st.position

        recorded_park_position: tuple[float, float, float] | None = (
            settled_pos if park_configured else None
        )

        m400_done_at = getattr(self.client, "last_m400_done_at", None)
        if m400_done_at is None:
            m400_done_at = time.monotonic()

        done = threading.Event()
        holder: dict[str, Any] = {"result": None, "error": None}

        def _worker() -> None:
            try:
                holder["result"] = _invoke_callback(callback, layer, settled_pos)
            except BaseException as exc:  # noqa: BLE001
                holder["error"] = exc
            finally:
                done.set()

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

        keepalive_fired = False
        while not done.wait(timeout=self.keepalive_interval_s):
            if hasattr(self.client, "keepalive"):
                self.client.keepalive()
            else:
                self.client.gcode_script("M105")
            keepalive_fired = True

        thread.join()
        if holder["error"] is not None:
            raise holder["error"]

        frame_arrived_at = time.monotonic()
        settle_ms_actual = max(
            0, int(round((frame_arrived_at - m400_done_at) * 1000.0))
        )
        frame_result = holder["result"]
        if isinstance(frame_result, Mapping):
            if frame_result.get("correction_dispatched") or (
                frame_result.get("commands_sent") or 0
            ) > 0:
                self.notify_correction_dispatched(layer)

        record = CaptureRecord(
            layer=layer,
            lines_sent=lines_sent,
            park_position=recorded_park_position,
            park_configured=park_configured,
            settle_ms_actual=settle_ms_actual,
            keepalive_fired=keepalive_fired,
            frame=frame_result,
        )
        self.captures.append(record)
        return record

    def stream(
        self,
        path: str | Path,
        *,
        capture_callback: Callable[..., Any] | None = None,
        max_layer: int | None = None,
    ) -> StreamResult:
        gcode_path = Path(path)
        if not gcode_path.is_file():
            raise ConfigError(f"G-code file not found: {gcode_path}")
        callback = (
            capture_callback
            if capture_callback is not None
            else self.capture_callback
        )

        lines_sent = 0
        current_layer = 0
        saw_gcode_in_layer = True
        self.captures = []
        self.abort_record = None
        self._suppress_until_layer = None

        try:
            with open(gcode_path, "r", encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    line = raw_line.rstrip("\r\n")
                    is_layer = _is_layer_marker(line)
                    is_new_layer = False
                    if is_layer:
                        if saw_gcode_in_layer:
                            current_layer += 1
                            saw_gcode_in_layer = False
                            is_new_layer = True
                            if max_layer is not None and current_layer > max_layer:
                                break
                    elif line.split(";", 1)[0].strip():
                        saw_gcode_in_layer = True
                    self.client.gcode_script(line)
                    lines_sent += 1
                    if (
                        is_new_layer
                        and callback is not None
                        and self._should_capture(current_layer)
                    ):
                        self._run_capture_window(current_layer, lines_sent, callback)
        except MoonrakerError as exc:
            drained = (
                self.client.drain() if hasattr(self.client, "drain") else ""
            )
            last_reply = getattr(self.client, "last_reply", "") or drained or str(exc)
            self.abort_record = StreamAbort(
                lines_sent=lines_sent,
                layer=current_layer,
                last_reply=last_reply,
                error=str(exc),
            )
            if exc.execution_result is None:
                exc.execution_result = self.abort_record.to_dict()
            raise

        return StreamResult(
            lines_sent=lines_sent,
            layers_seen=current_layer,
            captures=tuple(self.captures),
            aborted=False,
        )

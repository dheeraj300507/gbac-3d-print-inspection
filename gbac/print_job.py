"""Host-side serial print job streamer with layer-boundary pause and extrusion restore."""

from __future__ import annotations

import re
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from .config import ConfigError, RunConfig
from .moonraker import MoonrakerError
from .printer_client import PrinterClient
from .stream_runner import (
    CaptureRecord,
    StreamAbort,
    StreamResult,
    _format_elapsed,
    _invoke_callback,
    _is_klipper_only_line,
    _is_layer_marker,
    _should_stop_streaming,
)

_E_PARAM_RE = re.compile(r"\bE([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)
_Z_PARAM_RE = re.compile(r"\bZ([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)


def _strip_comment(line: str) -> str:
    return line.split(";", 1)[0].strip()


class PrintJob:
    """Streams a G-code file line-by-line, pausing host-side at layer boundaries.

    Layer boundaries come from ``;LAYER_CHANGE`` (or ``;LAYER:<n>``) comments
    when present in the file, with a Z-coordinate change on ``G0``/``G1`` as the
    fallback when no explicit layer comments exist.

    Never sends ``M25``. Sends ``M400`` before frame capture, runs the
    inspection/correction callback, and restores the exact positioning and
    extrusion state (``G90``/``G91``, ``M82``/``M83``, and ``G92 E<pos>`` in
    absolute extrusion mode) on resume before streaming resumes.
    """

    def __init__(
        self,
        client: PrinterClient,
        config: RunConfig | None = None,
        *,
        inspect_callback: Callable[..., Any] | None = None,
        keepalive_interval_s: float = 20.0,
        every_layer: bool = False,
    ) -> None:
        if keepalive_interval_s <= 0:
            raise ConfigError("keepalive_interval_s must be positive")
        self.client = client
        self.config = config
        self.inspect_callback = inspect_callback
        self.keepalive_interval_s = keepalive_interval_s
        self.every_layer = every_layer

        self.captures: list[CaptureRecord] = []
        self.abort_record: StreamAbort | None = None
        self._suppress_until_layer: int | None = None
        self._stop_requested = False

        # Modal state tracked across the streamed G-code file
        self._relative_positioning = False
        self._relative_extrusion = False
        self._current_e = 0.0
        self._current_z: float | None = None

    @property
    def first_capture_layer(self) -> int:
        if self.every_layer or self.config is None:
            return 1
        return self.config.first_capture_layer

    @property
    def inspect_every_layers(self) -> int:
        if self.every_layer or self.config is None:
            return 1
        return self.config.inspect_every_layers

    @property
    def fix_delay_layers(self) -> int:
        if self.config is None:
            return 0
        return self.config.fix_delay_layers

    def notify_correction_dispatched(self, layer: int) -> None:
        """Suppress captures for `fix_delay_layers` layers after `layer`."""
        if self.fix_delay_layers > 0:
            self._suppress_until_layer = layer + self.fix_delay_layers

    def _should_capture(self, layer: int) -> bool:
        if layer < self.first_capture_layer:
            return False
        if (
            self._suppress_until_layer is not None
            and layer < self._suppress_until_layer
        ):
            return False
        return layer % self.inspect_every_layers == 0

    def _update_modal_state(self, command: str) -> tuple[bool, float | None]:
        """Update modal positioning/extrusion/E/Z state for one stripped command.

        Returns ``(z_changed, new_z)`` for ``G0``/``G1`` moves so callers can
        detect layer changes when explicit layer comments are absent.
        """
        if not command:
            return (False, None)
        opcode = command.split()[0].upper()
        if opcode == "G90":
            self._relative_positioning = False
            return (False, None)
        if opcode == "G91":
            self._relative_positioning = True
            return (False, None)
        if opcode == "M82":
            self._relative_extrusion = False
            return (False, None)
        if opcode == "M83":
            self._relative_extrusion = True
            return (False, None)
        if opcode == "G92":
            if match := _E_PARAM_RE.search(command):
                self._current_e = float(match.group(1))
            if match := _Z_PARAM_RE.search(command):
                self._current_z = float(match.group(1))
            return (False, None)
        if opcode in ("G0", "G1"):
            if match := _E_PARAM_RE.search(command):
                e_val = float(match.group(1))
                if self._relative_extrusion:
                    self._current_e += e_val
                else:
                    self._current_e = e_val
            if match := _Z_PARAM_RE.search(command):
                z_val = float(match.group(1))
                new_z = (
                    (self._current_z or 0.0) + z_val
                    if self._relative_positioning
                    else z_val
                )
                changed = (
                    self._current_z is None
                    or abs(new_z - self._current_z) > 1e-6
                )
                self._current_z = new_z
                return (changed, new_z)
        return (False, None)

    def _restore_extrusion_state(
        self,
        *,
        relative_positioning: bool,
        relative_extrusion: bool,
        current_e: float,
    ) -> None:
        """Restore positioning and extrusion state exactly as it was before pause.

        Marlin resets relative extrusion on G90, so positioning mode (G90/G91)
        is always sent before extrusion mode (M83/M82), followed by G92 E<pos>
        when in absolute extrusion mode.
        """
        self.client.gcode_script("G91" if relative_positioning else "G90")
        self.client.gcode_script("M83" if relative_extrusion else "M82")
        if not relative_extrusion:
            self.client.gcode_script(f"G92 E{round(current_e, 5):g}")

    def _run_pause_window(
        self,
        layer: int,
        lines_sent: int,
        callback: Callable[..., Any],
    ) -> CaptureRecord:
        print(f"[stream] capture at layer {layer}", file=sys.stderr, flush=True)
        saved_rel_pos = self._relative_positioning
        saved_rel_ext = self._relative_extrusion
        saved_e = self._current_e

        if hasattr(self.client, "pause"):
            self.client.pause()

        park_coords = self.config.park_coords if self.config is not None else None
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
            self.client.gcode_script("M400")
            settled_pos = self.client.state().position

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
            if _should_stop_streaming(frame_result):
                self._stop_requested = True

        if not self._stop_requested:
            if getattr(self.client, "is_paused", False) and hasattr(
                self.client, "resume"
            ):
                self.client.resume()
            self._restore_extrusion_state(
                relative_positioning=saved_rel_pos,
                relative_extrusion=saved_rel_ext,
                current_e=saved_e,
            )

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
        print(
            f"[stream] capture closed at layer {layer} ({settle_ms_actual} ms)",
            file=sys.stderr,
            flush=True,
        )
        return record

    def run(
        self,
        path: str | Path,
        *,
        inspect_callback: Callable[..., Any] | None = None,
        max_layer: int | None = None,
    ) -> StreamResult:
        """Stream `path` line-by-line, pausing host-side at inspected layer boundaries."""
        gcode_path = Path(path)
        if not gcode_path.is_file():
            raise ConfigError(f"G-code file not found: {gcode_path}")
        callback = (
            inspect_callback
            if inspect_callback is not None
            else self.inspect_callback
        )

        total_lines = 0
        has_layer_markers = False
        with open(gcode_path, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                total_lines += 1
                if not has_layer_markers and _is_layer_marker(raw):
                    has_layer_markers = True

        started_at = time.monotonic()
        lines_sent = 0
        current_layer = 0
        saw_gcode_in_layer = True
        self.captures = []
        self.abort_record = None
        self._suppress_until_layer = None
        self._stop_requested = False
        self._relative_positioning = False
        self._relative_extrusion = False
        self._current_e = 0.0
        self._current_z = None

        is_serial = (
            self.config.resolved_printer == "serial"
            if self.config is not None
            else True
        )
        if hasattr(self.client, "set_streaming"):
            self.client.set_streaming(True)
        try:
            with open(gcode_path, "r", encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    line = raw_line.rstrip("\r\n")
                    if is_serial and _is_klipper_only_line(line):
                        continue

                    cmd = _strip_comment(line)
                    z_changed, _new_z = self._update_modal_state(cmd)

                    is_boundary = (
                        _is_layer_marker(line)
                        if has_layer_markers
                        else z_changed
                    )
                    is_new_layer = False
                    if is_boundary:
                        if not has_layer_markers or saw_gcode_in_layer:
                            current_layer += 1
                            saw_gcode_in_layer = not has_layer_markers
                            is_new_layer = True
                            if max_layer is not None and current_layer > max_layer:
                                break
                    elif cmd:
                        saw_gcode_in_layer = True

                    self.client.gcode_script(line)
                    lines_sent += 1
                    if is_new_layer or (lines_sent % 100 == 0):
                        elapsed = _format_elapsed(time.monotonic() - started_at)
                        print(
                            f"[stream] line {lines_sent}/{total_lines}  "
                            f"layer {current_layer}  elapsed {elapsed}",
                            file=sys.stderr,
                            flush=True,
                        )
                    if (
                        is_new_layer
                        and callback is not None
                        and self._should_capture(current_layer)
                    ):
                        self._run_pause_window(current_layer, lines_sent, callback)
                        if self._stop_requested:
                            break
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
            print(
                f"[stream] abort: lines_sent={self.abort_record.lines_sent} "
                f"layer={self.abort_record.layer} "
                f"last_reply={self.abort_record.last_reply!r} "
                f"error={self.abort_record.error!r}",
                file=sys.stderr,
                flush=True,
            )
            if exc.execution_result is None:
                exc.execution_result = self.abort_record.to_dict()
            raise
        finally:
            if hasattr(self.client, "set_streaming"):
                self.client.set_streaming(False)

        return StreamResult(
            lines_sent=lines_sent,
            layers_seen=current_layer,
            captures=tuple(self.captures),
            aborted=False,
            stopped=self._stop_requested,
        )

    stream = run

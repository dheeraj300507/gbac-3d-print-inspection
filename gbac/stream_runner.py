"""Host-side G-code streaming loop with capture windows for serial printers."""

from __future__ import annotations

import inspect
import re
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from .audit import AuditLog
from .config import ConfigError, RunConfig
from .envelope import FAMILY_Z_OFFSET
from .moonraker import MoonrakerError
from .printer_client import PrinterClient
from .safety import safe_heaters_off

_LAYER_CHANGE_RE = re.compile(r"^;\s*LAYER_CHANGE\b", re.IGNORECASE)
_CURA_LAYER_RE = re.compile(r"^;\s*LAYER:(\d+)\b", re.IGNORECASE)
_KLIPPER_NAMED_RE = re.compile(r"^[A-Z][A-Z0-9]*_[A-Z0-9_]+$")
_KLIPPER_ONLY_COMMANDS = frozenset(
    {
        "BED_MESH_CALIBRATE",
        "SET_PRINT_STATS_INFO",
        FAMILY_Z_OFFSET,
        "PAUSE",
        "RESUME",
        "SAVE_GCODE_STATE",
        "RESTORE_GCODE_STATE",
    }
)


def _is_klipper_only_line(line: str) -> bool:
    command = line.split(";", 1)[0].strip()
    if not command:
        return False
    opcode = command.split()[0].upper()
    return opcode in _KLIPPER_ONLY_COMMANDS or bool(_KLIPPER_NAMED_RE.match(opcode))


def _should_stop_streaming(frame_result: Mapping[str, Any]) -> bool:
    if frame_result.get("stop_streaming") or frame_result.get("stop"):
        return True
    decision_val = frame_result.get("decision")
    decision_next = (
        decision_val.get("next")
        if isinstance(decision_val, Mapping)
        else decision_val
    )
    has_safety = bool(frame_result.get("safety_flag") or frame_result.get("safety_flags"))
    has_pending_rollback = bool(frame_result.get("pending_rollback"))
    if decision_next == "human" and (has_safety or has_pending_rollback):
        return True
    inspect_val = frame_result.get("inspect")
    if isinstance(inspect_val, Mapping) and inspect_val.get("stopped_at") == "blocked":
        return True
    return False


def _is_layer_marker(line: str) -> bool:
    stripped = line.strip()
    return bool(_LAYER_CHANGE_RE.match(stripped) or _CURA_LAYER_RE.match(stripped))


def _format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def _invoke_callback(
    callback: Callable[..., Any],
    layer: int,
    park_position: tuple[float, float, float],
) -> Any:
    try:
        sig = inspect.signature(callback)
    except (TypeError, ValueError):
        return callback(layer)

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


@dataclass(frozen=True)
class CaptureRecord:
    layer: int
    lines_sent: int
    park_position: tuple[float, float, float] | None
    park_configured: bool
    settle_ms_actual: int
    keepalive_fired: bool
    frame: Any = None
    capture_point: str = "boundary"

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
            "capture_point": self.capture_point,
            "frame": frame_payload,
        }


@dataclass(frozen=True)
class StreamAbort:
    lines_sent: int
    layer: int
    last_reply: str
    error: str
    heaters_off: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines_sent": self.lines_sent,
            "layer": self.layer,
            "last_reply": self.last_reply,
            "error": self.error,
            "heaters_off": self.heaters_off,
        }


@dataclass(frozen=True)
class StreamResult:
    lines_sent: int
    layers_seen: int
    captures: tuple[CaptureRecord, ...]
    aborted: bool = False
    stopped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines_sent": self.lines_sent,
            "layers_seen": self.layers_seen,
            "captures": [record.to_dict() for record in self.captures],
            "aborted": self.aborted,
            "stopped": self.stopped,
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
        audit: AuditLog | None = None,
    ) -> None:
        if keepalive_interval_s <= 0:
            raise ConfigError("keepalive_interval_s must be positive")
        self.client = client
        self.config = config
        self.capture_callback = capture_callback
        self.keepalive_interval_s = keepalive_interval_s
        self.audit = audit
        self.captures: list[CaptureRecord] = []
        self.abort_record: StreamAbort | None = None
        self._suppress_until_layer: int | None = None
        self._stop_requested = False

    def notify_correction_dispatched(self, layer: int) -> None:
        """Suppress captures for `config.fix_delay_layers` layers after `layer`."""
        if self.config.fix_delay_layers > 0:
            self._suppress_until_layer = layer + self.config.fix_delay_layers

    def _should_capture(self, layer: int) -> bool:
        if layer < self.config.first_capture_layer:
            return False
        if (
            self._suppress_until_layer is not None
            and layer < self._suppress_until_layer
        ):
            return False
        return layer % self.config.inspect_every_layers == 0

    def _run_capture_window(
        self,
        layer: int,
        lines_sent: int,
        callback: Callable[..., Any],
        *,
        capture_point: str = "boundary",
    ) -> CaptureRecord:
        print(f"[stream] capture at layer {layer}", file=sys.stderr, flush=True)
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
            if _should_stop_streaming(frame_result):
                self._stop_requested = True

        record = CaptureRecord(
            layer=layer,
            lines_sent=lines_sent,
            park_position=recorded_park_position,
            park_configured=park_configured,
            settle_ms_actual=settle_ms_actual,
            keepalive_fired=keepalive_fired,
            frame=frame_result,
            capture_point=capture_point,
        )
        self.captures.append(record)
        print(
            f"[stream] capture closed at layer {layer} ({settle_ms_actual} ms)",
            file=sys.stderr,
            flush=True,
        )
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

        with open(gcode_path, "r", encoding="utf-8", errors="replace") as handle:
            total_lines = sum(1 for _ in handle)

        started_at = time.monotonic()
        lines_sent = 0
        current_layer = 0
        saw_gcode_in_layer = True
        self.captures = []
        self.abort_record = None
        self._suppress_until_layer = None
        self._stop_requested = False

        is_serial = self.config.resolved_printer == "serial"
        if hasattr(self.client, "set_streaming"):
            self.client.set_streaming(True)
        clean_eof = False
        broke_early = False
        caught_exc: BaseException | None = None
        try:
            with open(gcode_path, "r", encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    line = raw_line.rstrip("\r\n")
                    if is_serial and _is_klipper_only_line(line):
                        continue
                    is_layer = _is_layer_marker(line)
                    is_new_layer = False
                    if is_layer:
                        if saw_gcode_in_layer:
                            if current_layer >= 1:
                                if callback is not None and self._should_capture(
                                    current_layer
                                ):
                                    self._run_capture_window(
                                        current_layer,
                                        lines_sent,
                                        callback,
                                        capture_point="boundary",
                                    )
                                    if self._stop_requested:
                                        broke_early = True
                                        break
                                if max_layer is not None and current_layer >= max_layer:
                                    broke_early = True
                                    break
                            current_layer += 1
                            saw_gcode_in_layer = False
                            is_new_layer = True
                    elif line.split(";", 1)[0].strip():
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
                not broke_early
                and current_layer >= 1
                and not self._stop_requested
                and callback is not None
                and self._should_capture(current_layer)
            ):
                self._run_capture_window(
                    current_layer,
                    lines_sent,
                    callback,
                    capture_point="eof",
                )
            clean_eof = not self._stop_requested
        except BaseException as exc:  # noqa: BLE001
            caught_exc = exc
            if isinstance(exc, MoonrakerError):
                drained = (
                    self.client.drain() if hasattr(self.client, "drain") else ""
                )
                last_reply = (
                    getattr(self.client, "last_reply", "") or drained or str(exc)
                )
            else:
                last_reply = getattr(self.client, "last_reply", "") or ""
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
            raise
        finally:
            if hasattr(self.client, "set_streaming"):
                try:
                    self.client.set_streaming(False)
                except Exception:  # noqa: BLE001
                    pass
            if not clean_eof:
                reason = (
                    "stop_streaming"
                    if self._stop_requested
                    else (
                        f"abort:{type(caught_exc).__name__}"
                        if caught_exc is not None
                        else "abort"
                    )
                )
                heaters_res = safe_heaters_off(
                    self.client,
                    self.config.mode,
                    reason,
                    self.audit,
                    layer=current_layer,
                )
                if self.abort_record is not None:
                    self.abort_record = replace(
                        self.abort_record, heaters_off=heaters_res
                    )
                if isinstance(caught_exc, MoonrakerError):
                    if self.abort_record is not None:
                        caught_exc.execution_result = self.abort_record.to_dict()

        return StreamResult(
            lines_sent=lines_sent,
            layers_seen=current_layer,
            captures=tuple(self.captures),
            aborted=False,
            stopped=self._stop_requested,
        )

"""Moonraker client over the ten-call endpoint subset.

Thin and typed on purpose. The client does no policy: it does not decide what may
be sent, and it does not interpret a reply. The validator decides, and the state
readback is the evidence.

Every field below is from Klipper's status reference. Verify them once against
`GET /printer/objects/query` on the simulator before trusting a new one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import requests

# The state bundle. One call, all fields the pipeline reads.
STATE_OBJECTS: tuple[str, ...] = (
    "print_stats",
    "pause_resume",
    "toolhead",
    "gcode_move",
    "extruder",
    "heater_bed",
    "idle_timeout",
    "virtual_sdcard",
    "fan",
)

QUERY_PATH = "/printer/objects/query?" + "&".join(STATE_OBJECTS)


class MoonrakerError(RuntimeError):
    """Moonraker refused the call, or could not be reached."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        kind: str | None = None,
        execution_result: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.kind = kind
        self.execution_result = execution_result


class Transport(Protocol):
    """What the client needs from a transport.

    HttpTransport talks to a real Moonraker. MockTransport in
    gbac/mock_transport.py is an in-process stand-in for tests only.
    """

    def get(self, path: str) -> dict[str, Any]:
        ...

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        ...


class HttpTransport:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:7125",
        timeout_s: float = 5.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.session = session or requests.Session()

    def _unwrap(self, response: requests.Response) -> dict[str, Any]:
        if response.status_code >= 400:
            kind = "auth_error" if response.status_code in (401, 403) else "http_error"
            raise MoonrakerError(
                f"{response.request.method} {response.request.path_url} "
                f"returned {response.status_code}: {response.text[:300]}",
                status_code=response.status_code,
                kind=kind,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise MoonrakerError(
                f"non-JSON reply from {response.url}: {exc}",
                status_code=response.status_code,
                kind="http_error",
            ) from exc
        if isinstance(body, dict) and body.get("error"):
            error = body["error"]
            message = error.get("message") if isinstance(error, dict) else error
            raise MoonrakerError(
                f"{response.url}: {message}",
                status_code=response.status_code,
                kind="http_error",
            )
        return body.get("result", body) if isinstance(body, dict) else {}

    def get(self, path: str) -> dict[str, Any]:
        try:
            response = self.session.get(f"{self.base_url}{path}", timeout=self.timeout_s)
        except requests.RequestException as exc:
            raise MoonrakerError(f"GET {path} failed: {exc}", kind="unreachable") from exc
        return self._unwrap(response)

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self.session.post(
                f"{self.base_url}{path}", json=body, timeout=self.timeout_s
            )
        except requests.RequestException as exc:
            raise MoonrakerError(f"POST {path} failed: {exc}", kind="unreachable") from exc
        return self._unwrap(response)


@dataclass(frozen=True)
class PrinterState:
    """The fields the pipeline reads, in the shape the contracts name them."""

    state: str
    current_layer: int | None
    total_layer: int | None
    print_duration: float | None
    filament_used: float | None
    is_paused: bool
    position: tuple[float, float, float]
    print_time: float | None
    homed_axes: str | None
    extrude_factor: float
    speed_factor: float
    z_offset_mm: float | None
    hotend_temperature: float
    hotend_target: float
    bed_temperature: float
    bed_target: float
    fan_speed: float | None
    idle_state: str | None
    idle_timeout: float | None
    sd_active: bool | None
    sd_progress: float | None

    @classmethod
    def from_status(cls, status: dict[str, Any]) -> "PrinterState":
        print_stats = status.get("print_stats", {}) or {}
        info = print_stats.get("info", {}) or {}
        toolhead = status.get("toolhead", {}) or {}
        gcode_move = status.get("gcode_move", {}) or {}
        extruder = status.get("extruder", {}) or {}
        bed = status.get("heater_bed", {}) or {}
        idle = status.get("idle_timeout", {}) or {}
        sd = status.get("virtual_sdcard", {}) or {}
        fan = status.get("fan", {}) or {}
        position = toolhead.get("position") or [0.0, 0.0, 0.0]
        homing_origin = gcode_move.get("homing_origin") or [0.0, 0.0, 0.0]
        return cls(
            state=str(print_stats.get("state", "unknown")),
            current_layer=info.get("current_layer"),
            total_layer=info.get("total_layer"),
            print_duration=float(print_stats.get("print_duration") or 0.0),
            filament_used=float(print_stats.get("filament_used") or 0.0),
            is_paused=bool((status.get("pause_resume", {}) or {}).get("is_paused")),
            position=(float(position[0]), float(position[1]), float(position[2])),
            print_time=toolhead.get("print_time"),
            homed_axes=str(toolhead.get("homed_axes", "")),
            extrude_factor=float(gcode_move.get("extrude_factor", 1.0)),
            speed_factor=float(gcode_move.get("speed_factor", 1.0)),
            z_offset_mm=float(homing_origin[2]) if len(homing_origin) > 2 else 0.0,
            hotend_temperature=float(extruder.get("temperature") or 0.0),
            hotend_target=float(extruder.get("target") or 0.0),
            bed_temperature=float(bed.get("temperature") or 0.0),
            bed_target=float(bed.get("target") or 0.0),
            fan_speed=fan.get("speed"),
            idle_state=idle.get("state"),
            idle_timeout=idle.get("idle_timeout"),
            sd_active=bool(sd.get("is_active")),
            sd_progress=sd.get("progress"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "current_layer": self.current_layer,
            "total_layer": self.total_layer,
            "print_duration": self.print_duration,
            "is_paused": self.is_paused,
            "position": list(self.position),
            "print_time": self.print_time,
            "homed_axes": self.homed_axes,
            "extrude_factor": self.extrude_factor,
            "speed_factor": self.speed_factor,
            "z_offset_mm": self.z_offset_mm,
            "hotend_temperature": self.hotend_temperature,
            "hotend_target": self.hotend_target,
            "bed_temperature": self.bed_temperature,
            "bed_target": self.bed_target,
            "fan_speed": self.fan_speed,
            "idle_state": self.idle_state,
            "idle_timeout": self.idle_timeout,
            "sd_active": self.sd_active,
            "sd_progress": self.sd_progress,
        }

    def flow_cumulative_pct(self) -> int:
        return int(round(self.extrude_factor * 100))


class MoonrakerClient:
    """The ten calls, nothing else. The executor may use only the marked ones."""

    def __init__(self, transport: Transport) -> None:
        self.transport = transport

    # 1
    def info(self) -> dict[str, Any]:
        return self.transport.get("/printer/info")

    def assert_ready(self) -> dict[str, Any]:
        """Refuse to start unless klippy is ready. Abort on shutdown."""
        info = self.info()
        state = str(info.get("state", "unknown"))
        if state != "ready":
            raise MoonrakerError(
                f"klippy is {state!r}, not ready; refusing to start",
                kind="http_error",
            )
        return info

    # 2
    def objects_list(self) -> dict[str, Any]:
        return self.transport.get("/printer/objects/list")

    def assert_objects(self, required: tuple[str, ...] = STATE_OBJECTS) -> None:
        """Catch a printer.cfg without [pause_resume] before a print starts."""
        listed = set(self.objects_list().get("objects", []))
        missing = [name for name in required if name not in listed]
        if missing:
            raise MoonrakerError(
                f"printer objects missing: {missing}",
                kind="http_error",
            )

    # 3
    def query_status(self) -> dict[str, Any]:
        return self.transport.get(QUERY_PATH).get("status", {})

    def state(self) -> PrinterState:
        return PrinterState.from_status(self.query_status())

    # 4
    def gcode_script(self, script: str) -> str:
        result = self.transport.post("/printer/gcode/script", {"script": script})
        return str(result) if not isinstance(result, dict) else "ok"

    def heaters_off(self) -> str:
        """Turn off hotend and heated bed via a single Moonraker G-code script."""
        return self.gcode_script("M104 S0\nM140 S0")

    # 5
    def pause(self) -> str:
        return str(self.transport.post("/printer/print/pause"))

    # 6
    def resume(self) -> str:
        return str(self.transport.post("/printer/print/resume"))

    # 7
    def cancel(self) -> str:
        return str(self.transport.post("/printer/print/cancel"))

    # 8
    def emergency_stop(self) -> str:
        return str(self.transport.post("/printer/emergency_stop"))

    # 9, harness only
    def start_print(self, filename: str) -> str:
        return str(self.transport.post(f"/printer/print/start?filename={filename}"))

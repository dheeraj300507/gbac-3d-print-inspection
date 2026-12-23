"""In-process stand-in for the Moonraker transport. Tests and demos only.

THIS IS NOT A MOONRAKER MOCK, and no number may come from it.

The simulator spec is blunt about why a hand-written fake API is the wrong way to
test this project: a fake we write encodes our own beliefs about Klipper, and then
our tests agree with our beliefs. So this class answers only the calls in the
endpoint subset, keeps only the state the pipeline reads, and applies only the
four allowlisted command families. It exists so the loop can be unit tested and
demoed with no Docker.

Accuracy, timing and API behaviour are measured against the real Moonraker in the
virtual-klipper container. Never against this.

The one thing it is faithful about is the readback, because the readback is what
the design relies on: M221 S105 reads back as extrude_factor 1.05.
"""

from __future__ import annotations

import re
from typing import Any

from .moonraker import STATE_OBJECTS

_PARAM = re.compile(r"^([A-Za-z])={0,1}([-+]?[0-9]*\.?[0-9]+)$")


def _default_status() -> dict[str, Any]:
    return {
        "print_stats": {
            "state": "printing",
            "print_duration": 4218.6,
            "filament_used": 1204.5,
            "info": {"current_layer": None, "total_layer": None},
        },
        "pause_resume": {"is_paused": False},
        "toolhead": {
            "position": [112.5, 98.2, 21.6],
            "print_time": 4218.6,
            "homed_axes": "xyz",
        },
        "gcode_move": {
            "extrude_factor": 1.0,
            "speed_factor": 1.0,
            "homing_origin": [0.0, 0.0, 0.0],
            "speed": 3000.0,
            "gcode_position": [112.5, 98.2, 21.6, 0.0],
        },
        "extruder": {"temperature": 205.4, "target": 205.0},
        "heater_bed": {"temperature": 60.1, "target": 60.0},
        "idle_timeout": {"state": "Printing", "idle_timeout": 1800.0},
        "virtual_sdcard": {"is_active": True, "progress": 0.348, "file_position": 918273},
        "fan": {"speed": 1.0},
    }


class MockTransport:
    def __init__(self, status: dict[str, Any] | None = None) -> None:
        self.status = status or _default_status()
        self.calls: list[tuple[str, str, Any]] = []
        self.scripts: list[str] = []

    # -- transport protocol -------------------------------------------------

    def get(self, path: str) -> dict[str, Any]:
        self.calls.append(("GET", path, None))
        if path.startswith("/printer/info"):
            return {"state": "ready", "klippy_state": "ready"}
        if path.startswith("/printer/objects/list"):
            return {"objects": list(STATE_OBJECTS)}
        if path.startswith("/printer/objects/query"):
            wanted = self._wanted_objects(path)
            status = {name: self.status[name] for name in wanted if name in self.status}
            return {"status": status, "eventtime": 1765339204.318}
        raise AssertionError(f"MockTransport has no route for GET {path}")

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append(("POST", path, body))
        if path.startswith("/printer/gcode/script"):
            script = str((body or {}).get("script", ""))
            self.scripts.append(script)
            for line in script.splitlines():
                self._apply(line)
            return {"result": "ok"}
        if path.startswith("/printer/print/pause"):
            self.status["pause_resume"]["is_paused"] = True
            self.status["print_stats"]["state"] = "paused"
            return {"result": "ok"}
        if path.startswith("/printer/print/resume"):
            self.status["pause_resume"]["is_paused"] = False
            self.status["print_stats"]["state"] = "printing"
            return {"result": "ok"}
        if path.startswith("/printer/print/cancel"):
            self.status["print_stats"]["state"] = "cancelled"
            return {"result": "ok"}
        if path.startswith("/printer/emergency_stop"):
            self.status["print_stats"]["state"] = "error"
            return {"result": "ok"}
        if path.startswith("/printer/print/start"):
            self.status["print_stats"]["state"] = "printing"
            return {"result": "ok"}
        raise AssertionError(f"MockTransport has no route for POST {path}")

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _wanted_objects(path: str) -> list[str]:
        query = path.split("?", 1)[1] if "?" in path else ""
        return [part.split("[", 1)[0] for part in query.split("&") if part]

    def _apply(self, line: str) -> None:
        """Apply the four allowlisted families plus M140 for heater shutdown."""
        tokens = line.split()
        if not tokens:
            return
        family = tokens[0].upper()
        params: dict[str, float] = {}
        for token in tokens[1:]:
            match = _PARAM.match(token)
            if match:
                params[match.group(1).upper()] = float(match.group(2))
        gcode_move = self.status["gcode_move"]
        if family == "M221" and "S" in params:
            gcode_move["extrude_factor"] = round(params["S"] / 100.0, 4)
        elif family == "M220" and "S" in params:
            gcode_move["speed_factor"] = round(params["S"] / 100.0, 4)
        elif family == "M104" and "S" in params:
            self.status["extruder"]["target"] = params["S"]
        elif family == "M140" and "S" in params:
            self.status["heater_bed"]["target"] = params["S"]
        elif family == "SET_GCODE_OFFSET":
            if "Z" in params:
                gcode_move["homing_origin"][2] = params["Z"]
            elif "Z_ADJUST" in params:
                gcode_move["homing_origin"][2] = round(
                    gcode_move["homing_origin"][2] + params["Z_ADJUST"], 4
                )

    def scripts_sent(self) -> list[str]:
        return list(self.scripts)

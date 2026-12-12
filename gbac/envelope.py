"""The safety envelope, loaded from configs/envelope.json.

The envelope is data, not code. No module may hardcode a limit: every number the
validator uses comes from here, so signing off a new envelope is a one-file change
with an audit trail in git.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FAMILY_FLOW = "M221"
FAMILY_SPEED = "M220"
FAMILY_HOTEND = "M104"
FAMILY_Z_OFFSET = "SET_GCODE_OFFSET"


@dataclass(frozen=True)
class Envelope:
    version: str
    allowlist: frozenset[str]
    flow_min: int
    flow_max: int
    speed_min: int
    speed_max: int
    hotend_max_delta_c: float
    hotend_max_abs_c: float
    z_per_step_mm: float
    z_total_mm: float
    max_commands_per_cycle: int
    max_replans: int
    fixable_classes: frozenset[str]
    mechanical_classes: frozenset[str]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Envelope":
        flow = raw["flow"]
        speed = raw["speed"]
        hotend = raw["hotend"]
        z_offset = raw["z_offset"]
        return cls(
            version=str(raw["version"]),
            allowlist=frozenset(str(item).upper() for item in raw["allowlist"]),
            flow_min=int(flow["min"]),
            flow_max=int(flow["max"]),
            speed_min=int(speed["min"]),
            speed_max=int(speed["max"]),
            hotend_max_delta_c=float(hotend["max_delta_c"]),
            hotend_max_abs_c=float(hotend["max_abs_c"]),
            z_per_step_mm=float(z_offset["per_step_mm"]),
            z_total_mm=float(z_offset["total_mm"]),
            max_commands_per_cycle=int(raw["max_commands_per_cycle"]),
            max_replans=int(raw.get("max_replans", 1)),
            fixable_classes=frozenset(raw["fixable_classes"]),
            mechanical_classes=frozenset(raw.get("mechanical_classes", ())),
        )

    @classmethod
    def load(cls, path: str | Path) -> "Envelope":
        with open(path, "r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def allowed_actions(
        self, hotend_target_c: float | None = None
    ) -> list[dict[str, Any]]:
        """The action menu handed to the planner, generated from the envelope.

        Bounds come from the envelope, so the menu cannot offer a step the
        validator will refuse for being out of range.
        """
        if hotend_target_c is None:
            hotend_min = self.hotend_max_abs_c - self.hotend_max_delta_c
            hotend_max = self.hotend_max_abs_c
        else:
            hotend_min = min(
                hotend_target_c - self.hotend_max_delta_c,
                self.hotend_max_abs_c,
            )
            hotend_max = min(
                hotend_target_c + self.hotend_max_delta_c,
                self.hotend_max_abs_c,
            )
        return [
            {
                "id": "flow",
                "command_template": f"{FAMILY_FLOW} S{{n}}",
                "bounds": {"min": self.flow_min, "max": self.flow_max},
                "unit": "percent",
                "cumulative": True,
                "precondition": "absolute flow percentage from print start",
            },
            {
                "id": "speed",
                "command_template": f"{FAMILY_SPEED} S{{n}}",
                "bounds": {"min": self.speed_min, "max": self.speed_max},
                "unit": "percent",
                "cumulative": True,
                "precondition": "absolute speed percentage from print start",
            },
            {
                "id": "hotend",
                "command_template": f"{FAMILY_HOTEND} S{{n}}",
                "bounds": {
                    "min": hotend_min,
                    "max": hotend_max,
                },
                "unit": "degC",
                "cumulative": False,
                "precondition": (
                    f"within {self.hotend_max_delta_c:g} C of the job target "
                    f"and never above {self.hotend_max_abs_c:g} C"
                ),
            },
            {
                "id": "z_offset",
                "command_template": f"{FAMILY_Z_OFFSET} Z_ADJUST={{n}}",
                "bounds": {"min": -self.z_per_step_mm, "max": self.z_per_step_mm},
                "unit": "mm",
                "cumulative": True,
                "precondition": (
                    f"at most {self.z_per_step_mm:g} mm per step and "
                    f"{self.z_total_mm:g} mm in total"
                ),
            },
        ]

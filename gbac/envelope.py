"""The safety envelope, loaded from configs/envelope.json.

The envelope is data, not code. No module may hardcode a limit: every number the
validator uses comes from here, so signing off a new envelope is a one-file change
with an audit trail in git.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

FAMILY_FLOW = "M221"
FAMILY_SPEED = "M220"
FAMILY_HOTEND = "M104"
FAMILY_Z_OFFSET = "SET_GCODE_OFFSET"
FAMILY_MARLIN_Z_OFFSET = "M206"
Z_OFFSET_FAMILIES = frozenset({FAMILY_Z_OFFSET, FAMILY_MARLIN_Z_OFFSET})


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
    backend: str = "moonraker"
    allowlists_by_backend: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Envelope":
        flow = raw["flow"]
        speed = raw["speed"]
        hotend = raw["hotend"]
        z_offset = raw["z_offset"]
        default_allowlist = frozenset(str(item).upper() for item in raw["allowlist"])
        raw_backends = raw.get("allowlists_by_backend")
        if isinstance(raw_backends, Mapping):
            by_backend: dict[str, frozenset[str]] = {
                str(k).lower(): frozenset(str(item).upper() for item in v)
                for k, v in raw_backends.items()
            }
        else:
            serial_allowlist = (
                (default_allowlist - {FAMILY_Z_OFFSET}) | {FAMILY_MARLIN_Z_OFFSET}
                if FAMILY_Z_OFFSET in default_allowlist
                else default_allowlist
            )
            by_backend = {
                "moonraker": default_allowlist,
                "mock": default_allowlist,
                "serial": serial_allowlist,
            }
        return cls(
            version=str(raw["version"]),
            allowlist=default_allowlist,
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
            backend="moonraker",
            allowlists_by_backend=by_backend,
        )

    def for_backend(self, backend: str) -> "Envelope":
        """Return an Envelope scoped to `backend` (`moonraker`, `mock`, or `serial`)."""
        key = str(backend).strip().lower()
        target_allowlist = self.allowlists_by_backend.get(key, self.allowlist)
        return replace(self, allowlist=target_allowlist, backend=key)

    @classmethod
    def load(cls, path: str | Path, *, backend: str | None = None) -> "Envelope":
        with open(path, "r", encoding="utf-8") as handle:
            env = cls.from_dict(json.load(handle))
        return env.for_backend(backend) if backend is not None else env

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
        actions: list[dict[str, Any]] = []
        if FAMILY_FLOW in self.allowlist:
            actions.append(
                {
                    "id": "flow",
                    "command_template": f"{FAMILY_FLOW} S{{n}}",
                    "bounds": {"min": self.flow_min, "max": self.flow_max},
                    "unit": "percent",
                    "cumulative": True,
                    "precondition": "absolute flow percentage from print start",
                }
            )
        if FAMILY_SPEED in self.allowlist:
            actions.append(
                {
                    "id": "speed",
                    "command_template": f"{FAMILY_SPEED} S{{n}}",
                    "bounds": {"min": self.speed_min, "max": self.speed_max},
                    "unit": "percent",
                    "cumulative": True,
                    "precondition": "absolute speed percentage from print start",
                }
            )
        if FAMILY_HOTEND in self.allowlist:
            actions.append(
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
                }
            )
        if FAMILY_Z_OFFSET in self.allowlist:
            actions.append(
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
                }
            )
        elif FAMILY_MARLIN_Z_OFFSET in self.allowlist:
            actions.append(
                {
                    "id": "z_offset",
                    "command_template": f"{FAMILY_MARLIN_Z_OFFSET} Z{{n}}",
                    "bounds": {"min": -self.z_per_step_mm, "max": self.z_per_step_mm},
                    "unit": "mm",
                    "cumulative": True,
                    "precondition": (
                        f"absolute home offset in mm, at most {self.z_per_step_mm:g} mm per step "
                        f"and {self.z_total_mm:g} mm in total"
                    ),
                }
            )
        return actions

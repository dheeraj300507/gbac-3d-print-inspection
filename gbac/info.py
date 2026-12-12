"""Node 4, the info agent. Read-only: it assembles the planner's context.

It has no write tools and no prompt. Everything it returns is either read from
Moonraker now, read from the job file, or computed in code from the envelope.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Sequence

from .config import Job
from .envelope import Envelope
from .gate import GateVerdict
from .moonraker import PrinterState

if TYPE_CHECKING:  # pragma: no cover
    from .history import RepairHistoryStore

DEFAULT_RECENT_ATTEMPTS_LIMIT = 5
MAX_RECENT_ATTEMPTS_LIMIT = 10

# v1 heuristic, not a measured fact: which way flow should move for a class.
# Confirm with the technician before it decides a real correction.
_FLOW_DIRECTION = {
    "under_extrusion": 1,
    "over_extrusion": -1,
    "stringing_oozing": -1,
}

_FLOW_STEPS = (5, 10)


def candidate_steps(
    gate: GateVerdict, state: PrinterState, envelope: Envelope
) -> list[dict[str, Any]]:
    """Small in-envelope flow steps, smallest first. Advisory only."""
    direction = _FLOW_DIRECTION.get(gate.defect_class or "")
    if direction is None:
        return []
    current = state.flow_cumulative_pct()
    steps: list[dict[str, Any]] = []
    for delta in _FLOW_STEPS:
        target = current + direction * delta
        if envelope.flow_min <= target <= envelope.flow_max:
            steps.append(
                {
                    "action_id": "flow",
                    "command": f"M221 S{target}",
                    "resulting_value": target,
                    "distance_from_target": abs(delta),
                    "rank": len(steps) + 1,
                }
            )
    return steps


def load_recent_attempts(
    history: "RepairHistoryStore | None",
    *,
    defect_class: str | None,
    limit: int = DEFAULT_RECENT_ATTEMPTS_LIMIT,
) -> list[dict[str, Any]]:
    """Return up to `MAX_RECENT_ATTEMPTS_LIMIT` structured outcomes for `defect_class`."""
    if history is None or not defect_class:
        return []
    capped = min(max(0, int(limit)), MAX_RECENT_ATTEMPTS_LIMIT)
    if capped == 0:
        return []
    return [
        attempt.to_dict()
        for attempt in history.recent_attempts(defect_class, limit=capped)
    ]


def build_context(
    *,
    run_id: str,
    layer: int,
    gate: GateVerdict,
    state: PrinterState,
    job: Job,
    envelope: Envelope,
    recent_attempts: Sequence[dict[str, Any]] = (),
    fix_delay_layers: int = 5,
    must_not_repeat: Sequence[str] = (),
    history: "RepairHistoryStore | None" = None,
    history_limit: int = DEFAULT_RECENT_ATTEMPTS_LIMIT,
) -> dict[str, Any]:
    """The planner's only input. Field names follow the contracts."""
    fix_layer = min(layer + fix_delay_layers, max(job.total_layers, layer))
    cap = min(max(0, int(history_limit)), MAX_RECENT_ATTEMPTS_LIMIT)
    if recent_attempts:
        resolved_attempts = list(recent_attempts)[-cap:] if cap > 0 else []
    else:
        resolved_attempts = load_recent_attempts(
            history, defect_class=gate.defect_class, limit=cap
        )

    blocked = list(must_not_repeat)
    if history is not None and gate.defect_class:
        for cmd in history.failed_actions(
            job_id=run_id, defect_class=gate.defect_class, region=gate.region
        ):
            if cmd not in blocked:
                blocked.append(cmd)

    defect = {
        "primary_class": gate.defect_class,
        "severity": gate.severity,
        "confidence": gate.confidence,
        "region": gate.region,
        "location": "",
        "evidence": [],
        "temporal": "unknown",
        "vision_ref": gate.vision_ref,
    }
    return {
        "run_id": run_id,
        "layer": layer,
        "defect": defect,
        "state": {
            "extrude_factor": state.extrude_factor,
            "speed_factor": state.speed_factor,
            "hotend_target_c": state.hotend_target,
            "hotend_actual_c": state.hotend_temperature,
            "z_offset_mm": state.z_offset_mm,
            "flow_cumulative_pct": state.flow_cumulative_pct(),
        },
        "job": job.to_dict(),
        "allowed_actions": envelope.allowed_actions(),
        "candidate_steps": candidate_steps(gate, state, envelope),
        "recent_attempts": resolved_attempts,
        "constraints": {
            "max_commands_per_cycle": envelope.max_commands_per_cycle,
            "one_active_fix_per_class": True,
            "fix_layer": fix_layer,
            "must_not_repeat": blocked,
        },
        "envelope_version": envelope.version,
    }

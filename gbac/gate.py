"""Node 3, the vision gate. Three boolean tests and a parse check. No model.

This is the node that decides whether a reply is even allowed to reach the
planner. It is deliberately dull code.

The order of the checks is not arbitrary: `assessable` is checked before
`primary_class`, so a reply that could not see the part is never read as clean.

Two reason codes are added to the contract's enum, and both are documented
because the contract's list had no case for them:

  pending_rollback_escalate  the layer looks clean but a rollback is still
                             pending. Routing that as `clean_resume` would
                             auto-resume a print whose last fix failed.
  low_confidence_retake      the design rule is "low confidence retakes once,
                             then flags a human". The contract's enum only had
                             the escalate half of that pair.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .envelope import Envelope
from .vision import VisionResult

ROUTE_RESUME = "resume"
ROUTE_PLAN = "plan"
ROUTE_RETAKE = "retake"
ROUTE_ESCALATE = "escalate"

REASONS = frozenset(
    {
        "clean_resume",
        "defect_fixable",
        "unassessable_retake",
        "unassessable_escalate",
        "low_confidence_escalate",
        "not_fixable_escalate",
        "parse_failed",
        "vision_not_configured",
        "vision_no_frame",
        "vision_unparseable",
        "vision_repair_failed",
        "vision_timeout",
        "vision_http_error",
        "pending_rollback_escalate",
        "low_confidence_retake",
    }
)


@dataclass(frozen=True)
class GateVerdict:
    layer: int
    route: str
    defect_class: str | None
    severity: str
    confidence: str
    region: str
    fixable: bool
    tests: dict[str, bool]
    reason: str
    vision_ref: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "route": self.route,
            "defect_class": self.defect_class,
            "severity": self.severity,
            "confidence": self.confidence,
            "region": self.region,
            "fixable": self.fixable,
            "tests": dict(self.tests),
            "reason": self.reason,
            "vision_ref": self.vision_ref,
        }


def evaluate(
    vision: VisionResult,
    *,
    envelope: Envelope,
    retake_count: int = 0,
    pending_rollback: bool = False,
    vision_ref: str | None = None,
) -> GateVerdict:
    """Route one vision result. Pure: no I/O, no clock, no model.

    `active_fix` is not a gate input in this build. One active fix per defect
    class is enforced by the supervisor, which holds the counter.
    """
    ref = vision_ref or f"state.vision[{vision.layer}]"
    parse_ok = vision.parse_ok
    assessable = bool(parse_ok and vision.report.get("assessable"))
    primary = vision.primary_class
    confidence = vision.confidence or "low"
    severity = vision.severity or "none"
    region = vision.region or "full"
    in_fixable_set = primary in envelope.fixable_classes
    tests = {
        "parse_ok": parse_ok,
        "assessable": assessable,
        "confidence_ok": confidence != "low",
        "in_fixable_set": in_fixable_set,
    }

    def verdict(route: str, reason: str, defect_class: str | None, fixable: bool):
        if reason not in REASONS:
            raise KeyError(f"unknown gate reason {reason!r}")
        return GateVerdict(
            layer=vision.layer,
            route=route,
            defect_class=defect_class,
            severity=severity,
            confidence=confidence,
            region=region,
            fixable=fixable,
            tests=dict(tests),
            reason=reason,
            vision_ref=ref,
        )

    if not parse_ok:
        failure_reason = getattr(vision, "failure_reason", None)
        if failure_reason in (
            "vision_not_configured",
            "vision_no_frame",
            "vision_unparseable",
            "vision_repair_failed",
            "vision_timeout",
            "vision_http_error",
        ):
            return verdict(ROUTE_ESCALATE, failure_reason, None, False)
        if retake_count == 0:
            return verdict(ROUTE_RETAKE, "parse_failed", None, False)
        return verdict(ROUTE_ESCALATE, "parse_failed", None, False)

    if not assessable:
        if retake_count == 0:
            return verdict(ROUTE_RETAKE, "unassessable_retake", None, False)
        return verdict(ROUTE_ESCALATE, "unassessable_escalate", None, False)

    if confidence == "low":
        if retake_count == 0:
            return verdict(ROUTE_RETAKE, "low_confidence_retake", primary, False)
        return verdict(ROUTE_ESCALATE, "low_confidence_escalate", primary, False)

    if pending_rollback:
        return verdict(ROUTE_ESCALATE, "pending_rollback_escalate", primary, False)

    if primary == "clean":
        return verdict(ROUTE_RESUME, "clean_resume", None, False)

    if in_fixable_set:
        return verdict(ROUTE_PLAN, "defect_fixable", primary, True)

    return verdict(ROUTE_ESCALATE, "not_fixable_escalate", primary, False)

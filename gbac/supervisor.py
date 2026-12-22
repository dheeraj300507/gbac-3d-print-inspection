"""Node 9, the supervisor. Hard rules in code, a model later if it earns it.

Every decision in this build is `decided_by: code_rule`. The model that the design
reserves for the remaining calls has no authority here yet, and that is deliberate:
routing is a safety surface.

The rules that must never be softened:

  - a safety flag means a human, never a resume;
  - a pending rollback means a human, never a resume;
  - a refused plan gets one replan, then a human;
  - a fix that made things worse, or failed twice, gets rolled back and a human.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from .gate import ROUTE_PLAN, ROUTE_RESUME, GateVerdict
from .validator import ValidationVerdict
from .verifier import VerifyVerdict

NEXT_STATES = frozenset(
    {
        "capture",
        "vision",
        "gate",
        "info_agent",
        "planner",
        "validator",
        "executor",
        "verifier",
        "resume",
        "finish",
        "human",
    }
)

REASON_CODES = frozenset(
    {
        "clean_resume",
        "defect_fixable",
        "uncertain_retake",
        "uncertain_escalate",
        "fix_verified_resume",
        "fix_failed_rollback",
        "plan_rejected_replan",
        "plan_rejected_escalate",
        "mechanical_defect",
        "safety_flag",
        "retry_cap",
        "printer_unreachable",
        "printer_auth_error",
        "printer_http_error",
        "readback_failed",
    }
)

HUMAN_REASONS = frozenset(
    {
        "uncertain",
        "mechanical_defect",
        "fix_failed_twice",
        "envelope_refusal",
        "unassessable_twice",
    }
)


@dataclass(frozen=True)
class HumanFlag:
    layer: int
    images: tuple[str, ...]
    vision_observation: str
    reason: str
    printer_state: dict[str, Any]
    created_at: str = field(default_factory=lambda: datetime.now().astimezone().isoformat(timespec="seconds"))
    cleared_at: str | None = None
    cleared_by: str | None = None
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if self.reason not in HUMAN_REASONS:
            raise ValueError(f"unknown human flag reason {self.reason!r}")
        if self.reason_code is not None and self.reason_code not in REASON_CODES:
            raise ValueError(f"unknown reason code {self.reason_code!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "images": list(self.images),
            "vision_observation": self.vision_observation,
            "reason": self.reason,
            "reason_code": self.reason_code,
            "printer_state": self.printer_state,
            "created_at": self.created_at,
            "cleared_at": self.cleared_at,
            "cleared_by": self.cleared_by,
        }


@dataclass(frozen=True)
class Decision:
    next: str
    reason_code: str
    reason: str
    decided_by: str = "code_rule"
    human_flag: HumanFlag | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        if self.next not in NEXT_STATES:
            raise ValueError(f"unknown next state {self.next!r}")
        if self.reason_code not in REASON_CODES:
            raise ValueError(f"unknown reason code {self.reason_code!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "next": self.next,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "decided_by": self.decided_by,
            "human_flag": self.human_flag.to_dict() if self.human_flag else None,
            "model": self.model,
        }


def decide_after_gate(
    gate: GateVerdict,
    *,
    safety_flags: Sequence[str] = (),
    pending_rollback: bool = False,
    active_fix: dict[str, Any] | None = None,
) -> Decision:
    if safety_flags:
        return Decision(
            next="human",
            reason_code="safety_flag",
            reason=f"safety flags are set: {', '.join(safety_flags)}",
        )
    if pending_rollback:
        return Decision(
            next="human",
            reason_code="safety_flag",
            reason="a rollback is pending and has not been cleared by a person",
        )
    if gate.route == ROUTE_RESUME:
        return Decision(
            next="resume", reason_code="clean_resume", reason="the layer looks clean"
        )
    if gate.route == ROUTE_PLAN:
        if active_fix is not None:
            return Decision(
                next="human",
                reason_code="retry_cap",
                reason=(
                    "a fix is already active for "
                    f"{active_fix.get('defect_class')} at layer "
                    f"{active_fix.get('fix_layer')}; not stacking a second one"
                ),
            )
        return Decision(
            next="planner",
            reason_code="defect_fixable",
            reason=f"{gate.defect_class} is in the fixable set",
        )
    reason_code = "mechanical_defect" if gate.reason == "not_fixable_escalate" else "uncertain_escalate"
    return Decision(
        next="human",
        reason_code=reason_code,
        reason=f"gate escalated: {gate.reason}",
    )


def decide_after_validation(
    verdict: ValidationVerdict, *, replans_used: int = 0
) -> Decision:
    if verdict.allowed:
        return Decision(
            next="executor",
            reason_code="defect_fixable",
            reason=f"{len(verdict.approved_commands)} command(s) inside the envelope",
        )
    if verdict.replan_allowed:
        return Decision(
            next="planner",
            reason_code="plan_rejected_replan",
            reason=f"refused by {verdict.failed_rule}: {verdict.failed_reason}",
        )
    return Decision(
        next="human",
        reason_code="plan_rejected_escalate",
        reason=(
            f"refused by {verdict.failed_rule}: {verdict.failed_reason}, and the "
            "replan is already used"
        ),
    )


def decide_after_verify(
    verdict: VerifyVerdict, *, attempts_for_class: int
) -> Decision:
    if verdict.verdict == "better":
        return Decision(
            next="resume",
            reason_code="fix_verified_resume",
            reason=verdict.reason,
        )
    if verdict.verdict == "worse":
        return Decision(
            next="human",
            reason_code="fix_failed_rollback",
            reason=f"the fix made it worse: {verdict.reason}",
        )
    if verdict.verdict == "no_change":
        if attempts_for_class >= 2:
            return Decision(
                next="human",
                reason_code="retry_cap",
                reason=f"the same fix failed twice: {verdict.reason}",
            )
        return Decision(
            next="resume",
            reason_code="fix_failed_rollback",
            reason=f"no change, rolled back, one attempt left: {verdict.reason}",
        )
    return Decision(
        next="human",
        reason_code="uncertain_escalate",
        reason=f"the result could not be judged: {verdict.reason}",
    )

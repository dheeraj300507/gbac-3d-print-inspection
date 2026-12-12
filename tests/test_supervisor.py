"""The supervisor's hard rules. None of these may ever soften."""

from __future__ import annotations

from gbac.gate import GateVerdict
from gbac.supervisor import (
    Decision,
    HumanFlag,
    decide_after_gate,
    decide_after_validation,
    decide_after_verify,
)
from gbac.validator import CommandCheck, ValidationVerdict
from gbac.verifier import VerifyVerdict


def gate(route: str, reason: str, defect: str | None = None) -> GateVerdict:
    return GateVerdict(
        layer=20,
        route=route,
        defect_class=defect,
        severity="minor",
        confidence="high",
        region="center",
        fixable=route == "plan",
        tests={"parse_ok": True, "assessable": True, "confidence_ok": True},
        reason=reason,
        vision_ref="state.vision[20]",
    )


def verdict(allowed: bool, rule: str | None, replan: bool) -> ValidationVerdict:
    check = CommandCheck(
        index=0,
        raw="M221 S105",
        family="M221",
        parsed_value=105,
        allowed=allowed,
        rule=rule or "flow_range",
        reason="test",
        resulting_value=105,
    )
    return ValidationVerdict(
        plan_id="plan_1",
        layer=20,
        allowed=allowed,
        commands=(check,),
        failed_rule=None if allowed else rule,
        failed_reason=None if allowed else "test",
        replan_allowed=replan,
    )


def verify(kind: str) -> VerifyVerdict:
    return VerifyVerdict(
        plan_id="plan_1",
        layer=25,
        verdict=kind,
        reason="test",
        defect_class="under_extrusion",
        region="center",
        before_layer=20,
        after_layer=25,
        rollback=None,
        tolerance_used="scripted",
        attempt_outcome=kind,
    )


def test_a_safety_flag_always_means_a_human() -> None:
    decision = decide_after_gate(gate("resume", "clean_resume"), safety_flags=["x"])
    assert decision.next == "human"
    assert decision.reason_code == "safety_flag"


def test_a_pending_rollback_never_resumes() -> None:
    decision = decide_after_gate(gate("resume", "clean_resume"), pending_rollback=True)
    assert decision.next == "human"


def test_a_second_fix_for_the_same_class_is_not_stacked() -> None:
    decision = decide_after_gate(
        gate("plan", "defect_fixable", "under_extrusion"),
        active_fix={"defect_class": "under_extrusion", "fix_layer": 25},
    )
    assert decision.next == "human"
    assert decision.reason_code == "retry_cap"


def test_one_replan_then_a_human() -> None:
    first = decide_after_validation(verdict(False, "flow_range", replan=True))
    assert first.next == "planner"
    assert first.reason_code == "plan_rejected_replan"
    second = decide_after_validation(verdict(False, "flow_range", replan=False))
    assert second.next == "human"
    assert second.reason_code == "plan_rejected_escalate"


def test_a_verified_fix_resumes() -> None:
    decision = decide_after_verify(verify("better"), attempts_for_class=1)
    assert decision.next == "resume"
    assert decision.reason_code == "fix_verified_resume"


def test_a_worse_fix_rolls_back_and_flags_a_human() -> None:
    decision = decide_after_verify(verify("worse"), attempts_for_class=1)
    assert decision.next == "human"
    assert decision.reason_code == "fix_failed_rollback"


def test_two_failures_of_the_same_fix_stop() -> None:
    decision = decide_after_verify(verify("no_change"), attempts_for_class=2)
    assert decision.next == "human"
    assert decision.reason_code == "retry_cap"


def test_an_unjudged_result_goes_to_a_human() -> None:
    decision = decide_after_verify(verify("inconclusive"), attempts_for_class=1)
    assert decision.next == "human"
    assert decision.reason_code == "uncertain_escalate"


def test_unknown_states_and_reasons_are_rejected() -> None:
    import pytest

    with pytest.raises(ValueError):
        Decision(next="reboot", reason_code="clean_resume", reason="x")
    with pytest.raises(ValueError):
        Decision(next="resume", reason_code="because", reason="x")
    with pytest.raises(ValueError):
        HumanFlag(
            layer=1,
            images=(),
            vision_observation="x",
            reason="vibes",
            printer_state={},
        )

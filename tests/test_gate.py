"""The gate decides what is allowed to reach the planner.

Two rules matter most here: assessable is checked before the class, and low
confidence never authorises a fix.
"""

from __future__ import annotations

from gbac.envelope import Envelope
from gbac.gate import evaluate
from gbac.vision import VisionResult

CLEAN = {
    "assessable": True,
    "primary_class": "clean",
    "also_visible": [],
    "severity": "none",
    "confidence": "high",
    "region": "full",
    "location": "top surface, whole part",
    "evidence": ["lines are continuous"],
    "hypotheses": [],
    "temporal": "unknown",
    "image_limits": [],
    "summary": "No defect visible.",
}


def vision(**overrides) -> VisionResult:
    report = {**CLEAN, **overrides}
    return VisionResult(
        layer=20,
        report=report,
        parse_ok=True,
        parse_error=None,
        model="test",
        prompt_hash="sha256:test",
        latency_ms=1,
        images_ref="state.captures[20]",
    )


def route(result: VisionResult, envelope: Envelope, **kwargs):
    return evaluate(result, envelope=envelope, **kwargs)


def test_clean_resumes(envelope: Envelope) -> None:
    verdict = route(vision(), envelope)
    assert verdict.route == "resume"
    assert verdict.reason == "clean_resume"
    assert verdict.fixable is False


def test_fixable_defect_routes_to_the_planner(envelope: Envelope) -> None:
    for defect in ("under_extrusion", "over_extrusion", "stringing_oozing"):
        verdict = route(vision(primary_class=defect, severity="minor"), envelope)
        assert verdict.route == "plan", defect
        assert verdict.reason == "defect_fixable"
        assert verdict.fixable is True
        assert verdict.defect_class == defect


def test_mechanical_defect_escalates_with_no_command(envelope: Envelope) -> None:
    for defect in ("warping_detachment", "spaghetti"):
        verdict = route(vision(primary_class=defect, severity="severe"), envelope)
        assert verdict.route == "escalate", defect
        assert verdict.reason == "not_fixable_escalate"
        assert verdict.fixable is False


def test_assessable_false_is_never_read_as_clean(envelope: Envelope) -> None:
    first = route(vision(assessable=False, primary_class="clean"), envelope)
    assert first.route == "retake"
    assert first.reason == "unassessable_retake"
    second = route(
        vision(assessable=False, primary_class="clean"), envelope, retake_count=1
    )
    assert second.route == "escalate"
    assert second.reason == "unassessable_escalate"


def test_low_confidence_retakes_once_then_escalates(envelope: Envelope) -> None:
    first = route(
        vision(primary_class="under_extrusion", confidence="low"), envelope
    )
    assert first.route == "retake"
    assert first.reason == "low_confidence_retake"
    second = route(
        vision(primary_class="under_extrusion", confidence="low"),
        envelope,
        retake_count=1,
    )
    assert second.route == "escalate"
    assert second.reason == "low_confidence_escalate"
    assert second.fixable is False


def test_a_failed_parse_is_not_clean(envelope: Envelope) -> None:
    broken = VisionResult(
        layer=20,
        report={},
        parse_ok=False,
        parse_error="vision_report: primary_class: not one of the enums",
        model="test",
        prompt_hash="sha256:test",
        latency_ms=1,
        images_ref="state.captures[20]",
    )
    assert route(broken, envelope).reason == "parse_failed"
    assert route(broken, envelope).route == "retake"
    assert route(broken, envelope, retake_count=1).route == "escalate"


def test_pending_rollback_blocks_a_clean_resume(envelope: Envelope) -> None:
    verdict = route(vision(), envelope, pending_rollback=True)
    assert verdict.route == "escalate"
    assert verdict.reason == "pending_rollback_escalate"


def test_tests_dict_reports_each_check(envelope: Envelope) -> None:
    verdict = route(vision(primary_class="under_extrusion"), envelope)
    assert verdict.tests == {
        "parse_ok": True,
        "assessable": True,
        "confidence_ok": True,
        "in_fixable_set": True,
    }


def test_verdict_carries_the_vision_reference(envelope: Envelope) -> None:
    verdict = route(vision(), envelope)
    assert verdict.vision_ref == "state.vision[20]"

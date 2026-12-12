"""The schemas are the contracts. These tests stop them drifting."""

from __future__ import annotations

import json
from pathlib import Path

from gbac import contracts

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def test_all_three_schemas_are_present_and_valid() -> None:
    for name in (
        contracts.VISION_REPORT,
        contracts.FIX_PLAN,
        contracts.VALIDATION_VERDICT,
    ):
        schema = contracts.load_schema(name)
        assert schema["title"]


def test_the_canned_vision_fixture_matches_the_schema() -> None:
    fixture = load(ROOT / "fixtures" / "canned_vision.json")
    contracts.validate(contracts.VISION_REPORT, fixture["default"])
    for layer, report in fixture["by_layer"].items():
        contracts.validate(contracts.VISION_REPORT, report)


def test_the_canned_plan_fixture_matches_the_schema() -> None:
    fixture = load(ROOT / "fixtures" / "canned_plan.json")
    contracts.validate(contracts.FIX_PLAN, fixture["default"])
    contracts.validate(contracts.FIX_PLAN, fixture["replan"])
    for layer, reply in fixture["by_layer"].items():
        contracts.validate(contracts.FIX_PLAN, reply)


def test_a_plan_with_three_commands_breaks_the_contract() -> None:
    reply = {
        "decision": "plan",
        "diagnosis": "too much",
        "commands": ["M221 S105", "M220 S95", "M104 S210"],
        "rationale": "no",
        "needs_human": False,
        "expected_effect": "no",
    }
    error = contracts.check(contracts.FIX_PLAN, reply)
    assert error is not None
    assert "commands" in error


def test_a_plan_using_action_instead_of_commands_breaks_the_contract() -> None:
    reply = {
        "decision": "plan",
        "diagnosis": "old field name",
        "action": "M221 S105",
        "rationale": "no",
        "needs_human": False,
        "expected_effect": "no",
    }
    assert contracts.check(contracts.FIX_PLAN, reply) is not None


def test_a_dropped_class_breaks_the_vision_contract() -> None:
    report = {
        "assessable": True,
        "primary_class": "stringing",
        "also_visible": [],
        "severity": "minor",
        "confidence": "high",
        "region": "center",
        "location": "x",
        "evidence": [],
        "hypotheses": [],
        "temporal": "new",
        "image_limits": [],
        "summary": "x",
    }
    error = contracts.check(contracts.VISION_REPORT, report)
    assert error is not None
    assert "primary_class" in error


def test_a_vision_report_without_a_layer_field_is_fine_and_one_with_it_is_not() -> None:
    report = {
        "assessable": True,
        "primary_class": "clean",
        "also_visible": [],
        "severity": "none",
        "confidence": "high",
        "region": "full",
        "location": "x",
        "evidence": [],
        "hypotheses": [],
        "temporal": "unknown",
        "image_limits": [],
        "summary": "x",
    }
    contracts.validate(contracts.VISION_REPORT, report)
    assert contracts.check(contracts.VISION_REPORT, {**report, "layer": 20}) is not None


def test_numeric_confidence_breaks_the_contract() -> None:
    report = {
        "assessable": True,
        "primary_class": "clean",
        "also_visible": [],
        "severity": "none",
        "confidence": 0.6,
        "region": "full",
        "location": "x",
        "evidence": [],
        "hypotheses": [],
        "temporal": "unknown",
        "image_limits": [],
        "summary": "x",
    }
    assert contracts.check(contracts.VISION_REPORT, report) is not None

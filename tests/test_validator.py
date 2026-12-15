"""Every envelope limit, at the boundary, inside it and beyond it.

If one of these goes red, the safety envelope changed and the change was not
approved. That is the whole point of the file.
"""

from __future__ import annotations

import pytest

from gbac import contracts
from gbac.envelope import Envelope
from gbac.planner import FixPlan
from gbac.validator import (
    RULES,
    ValidatorState,
    check_command,
    parse_command,
    validate_commands,
    validate_plan,
)

STATE = ValidatorState(hotend_target_c=205.0, z_offset_total_mm=0.0)


def check(raw, *, state: ValidatorState = STATE, envelope: Envelope):
    return check_command(0, raw, state, envelope)


# -- the envelope itself ----------------------------------------------------


def test_envelope_numbers_match_the_approved_table(envelope: Envelope) -> None:
    assert (envelope.flow_min, envelope.flow_max) == (90, 110)
    assert (envelope.speed_min, envelope.speed_max) == (80, 110)
    assert envelope.hotend_max_delta_c == 15
    assert envelope.hotend_max_abs_c == 260
    assert envelope.z_per_step_mm == 0.05
    assert envelope.z_total_mm == 0.2
    assert envelope.max_commands_per_cycle == 2
    assert envelope.allowlist == {"M221", "M220", "M104", "SET_GCODE_OFFSET"}


def test_fixable_set_is_the_three_print_parameter_classes(envelope: Envelope) -> None:
    assert envelope.fixable_classes == {
        "under_extrusion",
        "over_extrusion",
        "stringing_oozing",
    }
    assert "warping_detachment" not in envelope.fixable_classes


# -- flow, M221 -------------------------------------------------------------


@pytest.mark.parametrize("value", [90, 100, 105, 110])
def test_flow_at_and_inside_bounds_is_allowed(value: int, envelope: Envelope) -> None:
    result = check(f"M221 S{value}", envelope=envelope)
    assert result.allowed is True
    assert result.rule == "flow_range"
    assert result.resulting_value == value


@pytest.mark.parametrize("value", [89, 80, 111, 130, 0])
def test_flow_outside_bounds_is_refused(value: int, envelope: Envelope) -> None:
    result = check(f"M221 S{value}", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "flow_range"
    assert f"{value}" in result.reason


# -- speed, M220 ------------------------------------------------------------


@pytest.mark.parametrize("value", [80, 100, 110])
def test_speed_at_and_inside_bounds_is_allowed(value: int, envelope: Envelope) -> None:
    result = check(f"M220 S{value}", envelope=envelope)
    assert result.allowed is True
    assert result.rule == "speed_range"


@pytest.mark.parametrize("value", [79, 111, 50])
def test_speed_outside_bounds_is_refused(value: int, envelope: Envelope) -> None:
    result = check(f"M220 S{value}", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "speed_range"


# -- hotend, M104 -----------------------------------------------------------


@pytest.mark.parametrize("value", [190, 195, 205, 215, 220])
def test_hotend_within_fifteen_degrees_is_allowed(
    value: int, envelope: Envelope
) -> None:
    result = check(f"M104 S{value}", envelope=envelope)
    assert result.allowed is True
    assert result.rule == "hotend_delta"


@pytest.mark.parametrize("value", [189, 221, 230, 0])
def test_hotend_beyond_fifteen_degrees_is_refused(
    value: int, envelope: Envelope
) -> None:
    result = check(f"M104 S{value}", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "hotend_delta"


def test_hotend_ceiling_applies_above_the_delta_rule(envelope: Envelope) -> None:
    # target 250: 265 is inside the 15 C delta but above the 260 C ceiling
    hot = ValidatorState(hotend_target_c=250.0, z_offset_total_mm=0.0)
    refused = check("M104 S265", state=hot, envelope=envelope)
    assert refused.allowed is False
    assert refused.rule == "hotend_ceiling"
    allowed = check("M104 S260", state=hot, envelope=envelope)
    assert allowed.allowed is True


# -- Z offset ---------------------------------------------------------------


def test_z_offset_step_at_the_boundary_is_allowed(envelope: Envelope) -> None:
    for command in ("SET_GCODE_OFFSET Z=0.05", "SET_GCODE_OFFSET Z=-0.05"):
        result = check(command, envelope=envelope)
        assert result.allowed is True
        assert result.rule == "z_offset_step"


def test_z_offset_step_beyond_the_boundary_is_refused(envelope: Envelope) -> None:
    result = check("SET_GCODE_OFFSET Z=0.06", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "z_offset_step"


def test_z_offset_total_at_the_boundary_is_allowed(envelope: Envelope) -> None:
    near = ValidatorState(hotend_target_c=205.0, z_offset_total_mm=0.15)
    result = check("SET_GCODE_OFFSET Z=0.2", state=near, envelope=envelope)
    assert result.allowed is True
    assert result.resulting_value == pytest.approx(0.2)


def test_z_offset_total_beyond_the_boundary_is_refused(envelope: Envelope) -> None:
    near = ValidatorState(hotend_target_c=205.0, z_offset_total_mm=0.19)
    result = check("SET_GCODE_OFFSET Z_ADJUST=0.03", state=near, envelope=envelope)
    assert result.allowed is False
    assert result.rule == "z_offset_total"


def test_z_adjust_is_relative_and_z_is_absolute(envelope: Envelope) -> None:
    base = ValidatorState(hotend_target_c=205.0, z_offset_total_mm=-0.04)
    relative = check("SET_GCODE_OFFSET Z_ADJUST=0.02", state=base, envelope=envelope)
    assert relative.allowed is True
    assert relative.resulting_value == pytest.approx(-0.02)
    absolute = check("SET_GCODE_OFFSET Z=0.0", state=base, envelope=envelope)
    assert absolute.allowed is True
    assert absolute.resulting_value == pytest.approx(0.0)


def test_z_offset_needs_exactly_one_of_z_or_z_adjust(envelope: Envelope) -> None:
    assert check("SET_GCODE_OFFSET", envelope=envelope).rule == "z_offset_syntax"
    both = check("SET_GCODE_OFFSET Z=0.01 Z_ADJUST=0.01", envelope=envelope)
    assert both.allowed is False
    assert both.rule == "z_offset_syntax"


def test_z_offset_move_parameter_must_be_zero_or_one(envelope: Envelope) -> None:
    assert check("SET_GCODE_OFFSET Z=0.01 MOVE=1", envelope=envelope).allowed is True
    bad = check("SET_GCODE_OFFSET Z=0.01 MOVE=2", envelope=envelope)
    assert bad.allowed is False
    assert bad.rule == "z_offset_move"


def test_z_offset_refuses_axis_parameters(envelope: Envelope) -> None:
    result = check("SET_GCODE_OFFSET X=1", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "unsupported_parameter"


# -- allowlist --------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "M84",
        "G28",
        "M112",
        "M600",
        "M500",
        "RESTART",
        "FIRMWARE_RESTART",
        "G1 X10 Y10",
        "SET_VELOCITY_LIMIT ACCEL=1000",
        "M117 hello",
    ],
)
def test_anything_not_allowlisted_is_refused(command: str, envelope: Envelope) -> None:
    result = check(command, envelope=envelope)
    assert result.allowed is False
    assert result.rule == "allowlist"


# -- parsing ----------------------------------------------------------------


def test_two_commands_in_one_string_are_refused(envelope: Envelope) -> None:
    result = check("M104 S205 M221 S105", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "parse"
    assert "more than one command" in result.reason


def test_missing_parameter_is_refused(envelope: Envelope) -> None:
    result = check("M221", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "missing_parameter"


def test_unreadable_parameter_is_refused(envelope: Envelope) -> None:
    result = check("M221 Sfast", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "parse"


def test_extra_parameter_is_refused(envelope: Envelope) -> None:
    result = check("M221 S105 X1", envelope=envelope)
    assert result.allowed is False
    assert result.rule == "unsupported_parameter"


@pytest.mark.parametrize("raw", ["", "   ", None, 105])
def test_empty_or_non_string_is_refused(raw, envelope: Envelope) -> None:
    result = check(raw, envelope=envelope)
    assert result.allowed is False
    assert result.rule == "parse"


def test_case_and_spacing_do_not_matter(envelope: Envelope) -> None:
    assert check("m221 s105", envelope=envelope).allowed is True
    assert check("M221 S 105", envelope=envelope).allowed is True
    assert check("  M221   S105  ", envelope=envelope).allowed is True


def test_parse_command_returns_family_and_params() -> None:
    family, params, error = parse_command("SET_GCODE_OFFSET Z_ADJUST=0.03")
    assert error is None
    assert family == "SET_GCODE_OFFSET"
    assert params == {"Z_ADJUST": 0.03}


# -- plan level -------------------------------------------------------------


def plan_verdict(commands, envelope: Envelope, replans_used: int = 0):
    return validate_commands(
        plan_id="plan_test",
        layer=87,
        commands=commands,
        state=STATE,
        envelope=envelope,
        replans_used=replans_used,
    )


def test_two_commands_in_one_cycle_are_allowed(envelope: Envelope) -> None:
    verdict = plan_verdict(["M221 S105", "M220 S95"], envelope)
    assert verdict.allowed is True
    assert verdict.approved_commands == ("M221 S105", "M220 S95")
    assert verdict.failed_rule is None


def test_three_commands_are_refused(envelope: Envelope) -> None:
    verdict = plan_verdict(["M221 S105", "M220 S95", "M104 S210"], envelope)
    assert verdict.allowed is False
    assert verdict.failed_rule == "max_commands_per_cycle"
    assert len(verdict.commands) == 3


def test_empty_plan_is_refused(envelope: Envelope) -> None:
    verdict = plan_verdict([], envelope)
    assert verdict.allowed is False
    assert verdict.failed_rule == "empty_command_set"
    assert verdict.approved_commands == ()


def test_all_or_nothing(envelope: Envelope) -> None:
    verdict = plan_verdict(["M221 S105", "M104 S300"], envelope)
    assert verdict.allowed is False
    assert verdict.commands[0].allowed is True
    assert verdict.commands[1].allowed is False
    assert verdict.failed_rule == "hotend_delta"
    # the good half is never released for sending
    assert verdict.approved_commands == ()


def test_failed_rule_is_the_first_refusal(envelope: Envelope) -> None:
    verdict = plan_verdict(["M221 S200", "M220 S50"], envelope)
    assert verdict.failed_rule == "flow_range"


def test_replan_allowed_flag(envelope: Envelope) -> None:
    assert plan_verdict(["M221 S105"], envelope, replans_used=0).replan_allowed is True
    assert plan_verdict(["M221 S105"], envelope, replans_used=1).replan_allowed is False


def test_verdict_matches_its_schema(envelope: Envelope) -> None:
    allowed = plan_verdict(["M221 S105"], envelope)
    refused = plan_verdict(["M221 S300"], envelope)
    contracts.validate(contracts.VALIDATION_VERDICT, allowed.to_dict())
    contracts.validate(contracts.VALIDATION_VERDICT, refused.to_dict())


def test_every_refusal_uses_a_named_rule(envelope: Envelope) -> None:
    for command in (
        "M84",
        "M221",
        "M221 Sfast",
        "M221 S105 X1",
        "M221 S200",
        "M220 S50",
        "M104 S300",
        "SET_GCODE_OFFSET",
        "SET_GCODE_OFFSET X=1",
        "SET_GCODE_OFFSET Z=0.09",
    ):
        result = check(command, envelope=envelope)
        assert result.allowed is False, command
        assert result.rule in RULES, command
        assert result.reason, command


# -- the plan wrapper -------------------------------------------------------


def make_plan(commands, decision: str = "plan") -> FixPlan:
    return FixPlan(
        plan_id="plan_test",
        layer=87,
        decision=decision,
        diagnosis="test",
        commands=tuple(commands),
        rationale="test",
        needs_human=False,
        expected_effect="test",
        fix_layer=92,
        model="test",
    )


def test_validate_plan_wraps_the_command_check(envelope: Envelope) -> None:
    verdict = validate_plan(make_plan(["M221 S105"]), STATE, envelope)
    assert verdict.allowed is True
    assert verdict.plan_id == "plan_test"


def test_a_wait_decision_has_nothing_to_validate(envelope: Envelope) -> None:
    verdict = validate_plan(make_plan([], decision="wait"), STATE, envelope)
    assert verdict.allowed is False
    assert "wait" in (verdict.failed_reason or "")


def test_allowed_actions_hotend_range_passes_validator_at_205c(
    envelope: Envelope,
) -> None:
    actions = envelope.allowed_actions(205.0)
    hotend = next(action for action in actions if action["id"] == "hotend")
    assert hotend["bounds"] == {"min": 190.0, "max": 220.0}
    low = int(hotend["bounds"]["min"])
    high = int(hotend["bounds"]["max"])
    for temp in range(low, high + 1):
        result = check(f"M104 S{temp}", state=STATE, envelope=envelope)
        assert result.allowed is True, f"M104 S{temp}: {result.reason}"


def test_repeated_fix_is_refused_with_distinct_rule(envelope: Envelope) -> None:
    assert "repeated_fix" in RULES
    verdict = validate_commands(
        plan_id="plan_repeat",
        layer=25,
        commands=["m221 s 105"],
        state=STATE,
        envelope=envelope,
        forbidden_commands=["M221 S105"],
    )
    assert verdict.allowed is False
    assert verdict.failed_rule == "repeated_fix"
    assert verdict.commands[0].rule == "repeated_fix"
    assert verdict.approved_commands == ()
    contracts.validate(contracts.VALIDATION_VERDICT, verdict.to_dict())

    plan_verdict_obj = validate_plan(
        make_plan(["M221 S105"]),
        STATE,
        envelope,
        forbidden_commands=["M221 S105"],
    )
    assert plan_verdict_obj.allowed is False
    assert plan_verdict_obj.failed_rule == "repeated_fix"


def test_allowed_actions_hotend_range_clamped_by_max_abs_c(
    envelope: Envelope,
) -> None:
    actions = envelope.allowed_actions(250.0)
    hotend = next(action for action in actions if action["id"] == "hotend")
    assert hotend["bounds"] == {"min": 235.0, "max": 260.0}
    hot = ValidatorState(hotend_target_c=250.0, z_offset_total_mm=0.0)
    for temp in range(int(hotend["bounds"]["min"]), int(hotend["bounds"]["max"]) + 1):
        result = check(f"M104 S{temp}", state=hot, envelope=envelope)
        assert result.allowed is True, f"M104 S{temp}: {result.reason}"


def test_repeated_fix_is_refused_with_distinct_rule(envelope: Envelope) -> None:
    assert "repeated_fix" in RULES
    verdict = validate_commands(
        plan_id="plan_repeat",
        layer=25,
        commands=["m221 s 105"],
        state=STATE,
        envelope=envelope,
        forbidden_commands=["M221 S105"],
    )
    assert verdict.allowed is False
    assert verdict.failed_rule == "repeated_fix"
    assert verdict.commands[0].rule == "repeated_fix"
    assert verdict.approved_commands == ()
    contracts.validate(contracts.VALIDATION_VERDICT, verdict.to_dict())

    plan_verdict_obj = validate_plan(
        make_plan(["M221 S105"]),
        STATE,
        envelope,
        forbidden_commands=["M221 S105"],
    )
    assert plan_verdict_obj.allowed is False
    assert plan_verdict_obj.failed_rule == "repeated_fix"


def test_per_backend_envelope_allowlist_and_explicit_z_dispatch() -> None:
    from dataclasses import replace
    from pathlib import Path

    env_path = Path(__file__).resolve().parents[1] / "configs" / "envelope.json"
    moonraker_env = Envelope.load(env_path, backend="moonraker")
    mock_env = Envelope.load(env_path, backend="mock")
    serial_env = Envelope.load(env_path, backend="serial")

    assert moonraker_env.allowlist == {"M221", "M220", "M104", "SET_GCODE_OFFSET"}
    assert mock_env.allowlist == {"M221", "M220", "M104", "SET_GCODE_OFFSET"}
    assert serial_env.allowlist == {"M221", "M220", "M104", "M206"}

    # Serial refuses Klipper SET_GCODE_OFFSET and Moonraker refuses M206
    assert check("SET_GCODE_OFFSET Z_ADJUST=0.05", state=STATE, envelope=serial_env).rule == "allowlist"
    assert check("SET_GCODE_OFFSET Z_ADJUST=0.05", state=STATE, envelope=serial_env).allowed is False
    assert check("M206 Z0.05", state=STATE, envelope=moonraker_env).rule == "allowlist"
    assert check("M206 Z0.05", state=STATE, envelope=moonraker_env).allowed is False

    # Serial accepts M206 within bounds and enforces parameter/step/total rules
    assert check("M206 Z0.05", state=STATE, envelope=serial_env).allowed is True
    assert check("M206 Z0.08", state=STATE, envelope=serial_env).rule == "z_offset_step"
    assert check("M206 X1", state=STATE, envelope=serial_env).rule == "unsupported_parameter"
    assert check("M206", state=STATE, envelope=serial_env).rule == "z_offset_syntax"

    serial_actions = {a["id"]: a for a in serial_env.allowed_actions(205.0)}
    assert serial_actions["z_offset"]["command_template"] == "M206 Z{n}"

    # An unknown allowlisted family must NOT be treated as a Z-offset command
    weird_env = replace(serial_env, allowlist=frozenset({"M221", "M220", "M104", "G92"}))
    weird_res = check("G92 Z0", state=STATE, envelope=weird_env)
    assert weird_res.allowed is False
    assert weird_res.rule == "allowlist"

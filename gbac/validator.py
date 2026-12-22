"""Node 6, the command validator. Plain code. No model, no I/O, no clock.

Two properties this module must never lose:

  1. It refuses. It never clamps, rewrites, reorders or drops a command. A plan
     outside the envelope comes back refused, with the rule that refused it and a
     reason a person can read.
  2. All or nothing. A plan with one bad command is refused as a whole, so the
     executor never sends the good half of a bad plan.

The rules are the safety envelope in configs/envelope.json. No limit is hardcoded
here.

A note on M221 and M220: both set an absolute percentage, not a delta. So the
"cumulative from print start" rule is exactly the S value, and the range check on
S is the cumulative check. M104 sets the hotend target. SET_GCODE_OFFSET Z= sets
the offset absolutely, while Z_ADJUST= moves it by a delta; both forms are
checked against the per-step limit and the total-from-print-start limit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Sequence

from .envelope import (
    FAMILY_FLOW,
    FAMILY_HOTEND,
    FAMILY_MARLIN_Z_OFFSET,
    FAMILY_SPEED,
    FAMILY_Z_OFFSET,
    Envelope,
)

SUPPORTED_FAMILIES = frozenset(
    {
        FAMILY_FLOW,
        FAMILY_SPEED,
        FAMILY_HOTEND,
        FAMILY_Z_OFFSET,
        FAMILY_MARLIN_Z_OFFSET,
    }
)

if TYPE_CHECKING:  # pragma: no cover
    from .planner import FixPlan

EPS = 1e-9

_NUMBER = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_PARAM_RE = re.compile(rf"^([A-Za-z][A-Za-z_]*)={{0,1}}({_NUMBER})$")
_FAMILY_TOKEN_RE = re.compile(r"^[MGT][0-9]{1,3}$")
_NUM_RE = re.compile(rf"^{_NUMBER}$")

# Rule names. A test asserts every one of these can fire, so a rule that silently
# stops existing shows up as a red test rather than a hole in the envelope.
RULES = frozenset(
    {
        "parse",
        "allowlist",
        "missing_parameter",
        "unsupported_parameter",
        "flow_range",
        "speed_range",
        "hotend_delta",
        "hotend_ceiling",
        "z_offset_syntax",
        "z_offset_move",
        "z_offset_step",
        "z_offset_total",
        "empty_command_set",
        "max_commands_per_cycle",
        "repeated_fix",
    }
)


@dataclass(frozen=True)
class ValidatorState:
    """The live values the envelope is measured against."""

    hotend_target_c: float
    z_offset_total_mm: float | None
    extrude_factor: float = 1.0
    speed_factor: float = 1.0

    @property
    def flow_pct(self) -> int:
        return int(round(self.extrude_factor * 100))

    @property
    def speed_pct(self) -> int:
        return int(round(self.speed_factor * 100))


@dataclass(frozen=True)
class CommandCheck:
    index: int
    raw: str
    family: str | None
    parsed_value: float | None
    allowed: bool
    rule: str
    reason: str
    resulting_value: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "raw": self.raw,
            "family": self.family,
            "parsed_value": self.parsed_value,
            "allowed": self.allowed,
            "rule": self.rule,
            "reason": self.reason,
            "resulting_value": self.resulting_value,
        }


@dataclass(frozen=True)
class ValidationVerdict:
    plan_id: str
    layer: int
    allowed: bool
    commands: tuple[CommandCheck, ...]
    failed_rule: str | None
    failed_reason: str | None
    replan_allowed: bool

    @property
    def approved_commands(self) -> tuple[str, ...]:
        """Only meaningful when allowed is true. The executor sends this."""
        if not self.allowed:
            return ()
        return tuple(check.raw for check in self.commands if check.allowed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "layer": self.layer,
            "allowed": self.allowed,
            "commands": [check.to_dict() for check in self.commands],
            "failed_rule": self.failed_rule,
            "failed_reason": self.failed_reason,
            "replan_allowed": self.replan_allowed,
        }


def parse_command(raw: Any) -> tuple[str, dict[str, float], str | None]:
    """Return (family, params, error). Family is upper case, params keyed by letter."""
    if not isinstance(raw, str):
        return "", {}, f"command is {type(raw).__name__}, not a string"
    text = raw.strip()
    if not text:
        return "", {}, "command is empty"
    tokens = text.split()
    family = tokens[0].upper()
    params: dict[str, float] = {}
    index = 1
    while index < len(tokens):
        token = tokens[index]
        # One command per entry. A second family token means the planner packed
        # two commands into one string, which the executor must never send.
        if _FAMILY_TOKEN_RE.match(token.upper()):
            return family, params, f"more than one command in {text!r}"
        match = _PARAM_RE.match(token)
        if match:
            params[match.group(1).upper()] = float(match.group(2))
            index += 1
            continue
        # Klipper accepts "M221 S 105" as well as "M221 S105".
        if (
            len(token) == 1
            and token.isalpha()
            and index + 1 < len(tokens)
            and _NUM_RE.match(tokens[index + 1])
        ):
            params[token.upper()] = float(tokens[index + 1])
            index += 2
            continue
        return family, params, f"cannot read parameter {token!r}"
    return family, params, None


def _fail(
    index: int,
    raw: str,
    family: str | None,
    rule: str,
    reason: str,
    parsed: float | None = None,
    resulting: float | None = None,
) -> CommandCheck:
    return CommandCheck(index, raw, family, parsed, False, rule, reason, resulting)


def _ok(
    index: int,
    raw: str,
    family: str,
    rule: str,
    reason: str,
    parsed: float | None,
    resulting: float | None,
) -> CommandCheck:
    return CommandCheck(index, raw, family, parsed, True, rule, reason, resulting)


def check_command(
    index: int, raw: Any, state: ValidatorState, envelope: Envelope
) -> CommandCheck:
    family, params, error = parse_command(raw)
    raw_text = raw if isinstance(raw, str) else repr(raw)

    # The allowlist is checked before anything else about the command matters.
    # An unknown family is refused for being unknown, whatever it carries.
    if family and family not in envelope.allowlist:
        return _fail(
            index,
            raw_text,
            family,
            "allowlist",
            f"{family} is not on the allowlist "
            f"({', '.join(sorted(envelope.allowlist))}); nothing else may be sent",
        )

    if error is not None:
        return _fail(index, raw_text, family or None, "parse", error)

    if family not in SUPPORTED_FAMILIES:
        return _fail(
            index,
            raw_text,
            family or None,
            "allowlist",
            f"{family or raw_text} has no validator handler",
        )

    extra = set(params) - _allowed_params(family)
    if extra:
        return _fail(
            index,
            raw_text,
            family,
            "unsupported_parameter",
            f"{family} does not take {', '.join(sorted(extra))}",
        )

    if family in (FAMILY_FLOW, FAMILY_SPEED, FAMILY_HOTEND) and "S" not in params:
        return _fail(
            index,
            raw_text,
            family,
            "missing_parameter",
            f"{family} needs an S value",
        )

    if family == FAMILY_FLOW:
        value = params["S"]
        if not (
            envelope.flow_min - EPS <= value <= envelope.flow_max + EPS
        ):
            return _fail(
                index,
                raw_text,
                family,
                "flow_range",
                f"flow {value:g}% is outside {envelope.flow_min} to "
                f"{envelope.flow_max}% cumulative",
                value,
                value,
            )
        return _ok(
            index,
            raw_text,
            family,
            "flow_range",
            f"flow {value:g}% is inside {envelope.flow_min} to "
            f"{envelope.flow_max}% cumulative",
            value,
            value,
        )

    if family == FAMILY_SPEED:
        value = params["S"]
        if not (
            envelope.speed_min - EPS <= value <= envelope.speed_max + EPS
        ):
            return _fail(
                index,
                raw_text,
                family,
                "speed_range",
                f"speed {value:g}% is outside {envelope.speed_min} to "
                f"{envelope.speed_max}% cumulative",
                value,
                value,
            )
        return _ok(
            index,
            raw_text,
            family,
            "speed_range",
            f"speed {value:g}% is inside {envelope.speed_min} to "
            f"{envelope.speed_max}% cumulative",
            value,
            value,
        )

    if family == FAMILY_HOTEND:
        value = params["S"]
        delta = abs(value - state.hotend_target_c)
        if delta > envelope.hotend_max_delta_c + EPS:
            return _fail(
                index,
                raw_text,
                family,
                "hotend_delta",
                f"hotend {value:g} C is {delta:g} C from the job target "
                f"{state.hotend_target_c:g} C, limit "
                f"{envelope.hotend_max_delta_c:g} C",
                value,
                value,
            )
        if value > envelope.hotend_max_abs_c + EPS:
            return _fail(
                index,
                raw_text,
                family,
                "hotend_ceiling",
                f"hotend {value:g} C is above the hard ceiling "
                f"{envelope.hotend_max_abs_c:g} C",
                value,
                value,
            )
        return _ok(
            index,
            raw_text,
            family,
            "hotend_delta",
            f"hotend {value:g} C is {delta:g} C from the job target and below "
            f"{envelope.hotend_max_abs_c:g} C",
            value,
            value,
        )

    if family in (FAMILY_Z_OFFSET, FAMILY_MARLIN_Z_OFFSET):
        if family == FAMILY_MARLIN_Z_OFFSET:
            has_absolute = "Z" in params
            has_relative = False
            if not has_absolute:
                return _fail(
                    index,
                    raw_text,
                    family,
                    "z_offset_syntax",
                    "M206 needs Z=<absolute>",
                )
        else:
            if "MOVE" in params and params["MOVE"] not in (0.0, 1.0):
                return _fail(
                    index,
                    raw_text,
                    family,
                    "z_offset_move",
                    f"MOVE must be 0 or 1, got {params['MOVE']:g}",
                    params["MOVE"],
                )
            has_absolute = "Z" in params
            has_relative = "Z_ADJUST" in params
            if has_absolute == has_relative:
                return _fail(
                    index,
                    raw_text,
                    family,
                    "z_offset_syntax",
                    "SET_GCODE_OFFSET needs exactly one of Z=<absolute> or "
                    "Z_ADJUST=<relative>",
                )
        current_total = state.z_offset_total_mm
        if current_total is None:
            return _fail(
                index,
                raw_text,
                family,
                "z_offset_step",
                "current Z offset is unknown on this printer backend",
            )
        if has_absolute:
            new_total = params["Z"]
            step = new_total - current_total
            parsed = params["Z"]
        else:
            step = params["Z_ADJUST"]
            new_total = current_total + step
            parsed = step
        if abs(step) > envelope.z_per_step_mm + EPS:
            return _fail(
                index,
                raw_text,
                family,
                "z_offset_step",
                f"Z offset moves {step:+g} mm in one step, limit "
                f"{envelope.z_per_step_mm:g} mm",
                parsed,
                new_total,
            )
        if abs(new_total) > envelope.z_total_mm + EPS:
            return _fail(
                index,
                raw_text,
                family,
                "z_offset_total",
                f"Z offset would reach {new_total:+g} mm from print start, limit "
                f"{envelope.z_total_mm:g} mm",
                parsed,
                new_total,
            )
        return _ok(
            index,
            raw_text,
            family,
            "z_offset_step",
            f"Z offset moves {step:+g} mm to {new_total:+g} mm from print start, "
            f"inside {envelope.z_per_step_mm:g} mm per step and "
            f"{envelope.z_total_mm:g} mm total",
            parsed,
            new_total,
        )

    return _fail(
        index,
        raw_text,
        family or None,
        "allowlist",
        f"{family or raw_text} has no validator handler",
    )


def _allowed_params(family: str) -> set[str]:
    if family == FAMILY_Z_OFFSET:
        return {"Z", "Z_ADJUST", "MOVE"}
    if family == FAMILY_MARLIN_Z_OFFSET:
        return {"Z"}
    if family in (FAMILY_FLOW, FAMILY_SPEED, FAMILY_HOTEND):
        return {"S"}
    return set()


def normalize_command(
    raw: Any,
) -> tuple[str, tuple[tuple[str, float], ...]] | None:
    """Canonical representation of a valid command for repeat detection."""
    family, params, error = parse_command(raw)
    if error is not None or not family:
        return None
    return (family, tuple(sorted(params.items())))


def validate_commands(
    *,
    plan_id: str,
    layer: int,
    commands: Sequence[Any],
    state: ValidatorState,
    envelope: Envelope,
    replans_used: int = 0,
    forbidden_commands: Sequence[str] = (),
) -> ValidationVerdict:
    """Validate a whole plan. Refuse all of it or allow all of it."""
    raw_commands = list(commands)
    forbidden_keys = {
        key
        for key in (normalize_command(cmd) for cmd in forbidden_commands)
        if key is not None
    }
    checked: list[CommandCheck] = []
    for index, raw in enumerate(raw_commands):
        check = check_command(index, raw, state, envelope)
        if check.allowed and forbidden_keys:
            key = normalize_command(raw)
            if key in forbidden_keys:
                check = _fail(
                    index,
                    check.raw,
                    check.family,
                    "repeated_fix",
                    f"{check.raw} already failed for this defect class and region in this job",
                    check.parsed_value,
                    check.resulting_value,
                )
        checked.append(check)
    checks = tuple(checked)

    plan_rule: str | None = None
    plan_reason: str | None = None
    if not raw_commands:
        plan_rule = "empty_command_set"
        plan_reason = "the plan carries no commands"
    elif len(raw_commands) > envelope.max_commands_per_cycle:
        plan_rule = "max_commands_per_cycle"
        plan_reason = (
            f"{len(raw_commands)} commands in one cycle, limit "
            f"{envelope.max_commands_per_cycle}"
        )

    allowed = plan_rule is None and all(check.allowed for check in checks)
    if plan_rule is not None:
        failed_rule: str | None = plan_rule
        failed_reason: str | None = plan_reason
    else:
        first_refusal = next((check for check in checks if not check.allowed), None)
        failed_rule = first_refusal.rule if first_refusal else None
        failed_reason = first_refusal.reason if first_refusal else None

    return ValidationVerdict(
        plan_id=plan_id,
        layer=layer,
        allowed=allowed,
        commands=checks,
        failed_rule=failed_rule,
        failed_reason=failed_reason,
        replan_allowed=replans_used < envelope.max_replans,
    )


def validate_plan(
    plan: "FixPlan",
    state: ValidatorState,
    envelope: Envelope,
    replans_used: int = 0,
    forbidden_commands: Sequence[str] = (),
) -> ValidationVerdict:
    """Convenience wrapper. A plan that is not a plan is refused, not sent."""
    if plan.decision != "plan":
        return ValidationVerdict(
            plan_id=plan.plan_id,
            layer=plan.layer,
            allowed=False,
            commands=(),
            failed_rule="empty_command_set",
            failed_reason=(
                f"decision is {plan.decision!r}, which carries no command to validate"
            ),
            replan_allowed=replans_used < envelope.max_replans,
        )
    return validate_commands(
        plan_id=plan.plan_id,
        layer=plan.layer,
        commands=plan.commands,
        state=state,
        envelope=envelope,
        replans_used=replans_used,
        forbidden_commands=forbidden_commands,
    )

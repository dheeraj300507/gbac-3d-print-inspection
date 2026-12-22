"""Node 5, solution planner.

The planner has no printer access and no tools. It reads a PlannerContext and
returns at most two commands, or a wait, or an escalation. Everything it returns
goes through the validator before anything is sent.

`commands` is the field name. The draft prompt's `action` is dead: one name, one
meaning.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from . import contracts
from .config import ConfigError, ModelConfig, from_env
from .llm import LLMClient, LLMParseError, LLMSchemaError
from .validator import parse_command

DEFAULT_ALLOWLIST: tuple[str, ...] = ("M104", "M220", "M221", "SET_GCODE_OFFSET")

PLANNER_SYSTEM_PROMPT = """You choose a single small correction for a 3D printer, or you escalate.
Rules:
- Exactly one command when decision is "plan", and only from the allowlist in the request.
- Include a short rationale.
- Mechanical defects (warping, layer shift, spaghetti) get no G-code: escalate.
- If the evidence is weak, decide wait or escalate_human with empty commands.
- You never claim a correction worked. You do not know yet.
Return only the JSON object."""


def render_planner_prompt(
    request_context: Mapping[str, Any],
    *,
    system_prompt: str = PLANNER_SYSTEM_PROMPT,
) -> tuple[str, str]:
    """Render deterministic planner user JSON and combined audit prompt text."""
    user_text = json.dumps(dict(request_context))
    rendered = f"[SYSTEM]\n{system_prompt}\n\n[USER]\n{user_text}"
    return user_text, rendered


class _AllowlistViolation(LLMSchemaError):
    """Client-side allowlist or multi-action violation; refused without repair retry."""


@dataclass(frozen=True)
class FixPlan:
    plan_id: str
    layer: int
    decision: str
    diagnosis: str
    commands: tuple[str, ...]
    rationale: str
    needs_human: bool
    expected_effect: str
    fix_layer: int
    model: str
    decoding: dict[str, Any] = field(default_factory=dict)
    source: str = "scripted"
    prompt: str | None = None
    prompt_hash: str | None = None
    call_id: str | None = None

    @classmethod
    def from_reply(
        cls,
        reply: dict[str, Any],
        *,
        plan_id: str,
        layer: int,
        model: str,
        total_layers: int,
        fix_delay_layers: int,
        decoding: dict[str, Any] | None = None,
        source: str = "scripted",
        prompt: str | None = None,
        prompt_hash: str | None = None,
        call_id: str | None = None,
    ) -> "FixPlan":
        """Wrap the model's reply. fix_layer is computed here, not by the model."""
        return cls(
            plan_id=plan_id,
            layer=layer,
            decision=str(reply["decision"]),
            diagnosis=str(reply["diagnosis"]),
            commands=tuple(str(item) for item in reply.get("commands", ())),
            rationale=str(reply["rationale"]),
            needs_human=bool(reply["needs_human"]),
            expected_effect=str(reply["expected_effect"]),
            fix_layer=min(layer + fix_delay_layers, max(total_layers, layer)),
            model=model,
            decoding=decoding or {"temperature": 0.1, "thinking": "medium"},
            source=source,
            prompt=prompt,
            prompt_hash=prompt_hash,
            call_id=call_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "layer": self.layer,
            "decision": self.decision,
            "diagnosis": self.diagnosis,
            "commands": list(self.commands),
            "rationale": self.rationale,
            "needs_human": self.needs_human,
            "expected_effect": self.expected_effect,
            "fix_layer": self.fix_layer,
            "model": self.model,
            "decoding": self.decoding,
            "source": self.source,
            "prompt": self.prompt,
            "prompt_hash": self.prompt_hash,
            "call_id": self.call_id,
        }


class CannedPlanner:
    """Fixture-driven stand-in. `default` is used unless the layer has an entry."""

    def __init__(self, fixture: str | Path, *, source: str = "scripted") -> None:
        with open(fixture, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.source = source
        self.default: dict[str, Any] = data["default"]
        self.by_layer: dict[str, dict[str, Any]] = {
            str(k): v for k, v in data.get("by_layer", {}).items()
        }
        self.replan: dict[str, Any] = data.get("replan", self.default)

    def plan(self, context: dict[str, Any], attempt: int = 1) -> FixPlan:
        layer = int(context["layer"])
        reply = self.replan if attempt > 1 else self.by_layer.get(str(layer), self.default)
        error = contracts.check(contracts.FIX_PLAN, reply)
        if error is not None:
            raise contracts.ContractError(error)
        return FixPlan.from_reply(
            reply,
            plan_id=f"plan_{layer:04d}_{attempt}",
            layer=layer,
            model="canned",
            total_layers=int(context["job"]["total_layers"]),
            fix_delay_layers=int(context["constraints"]["fix_layer"]) - layer,
            source=self.source,
            prompt=None,
            prompt_hash="sha256:canned",
        )


class HttpPlanner:
    """The real node, speaking OpenAI-compatible chat completions."""

    source = "remote"

    def __init__(
        self,
        client: LLMClient,
        model: str,
        *,
        max_tokens: int = 1024,
        allowlist: Sequence[str] | None = None,
        repair_attempts: int = 1,
    ) -> None:
        self.client = client
        self.model = model
        self.max_tokens = max_tokens
        self.allowlist = (
            tuple(str(item).upper() for item in allowlist)
            if allowlist is not None
            else None
        )
        self.repair_attempts = max(0, int(repair_attempts))

    @classmethod
    def from_config(
        cls, config: ModelConfig, *, repair_attempts: int = 1
    ) -> "HttpPlanner":
        if not config.base_url:
            raise ConfigError("PLANNER_BASE_URL is required for HttpPlanner")
        client = LLMClient(
            config.base_url,
            config.model,
            api_key=config.api_key,
            timeout_s=config.timeout_s,
            retries=config.retries,
        )
        return cls(
            client,
            config.model,
            max_tokens=config.max_tokens,
            repair_attempts=repair_attempts,
        )

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> "HttpPlanner":
        return cls.from_config(from_env(env_file).planner)

    def _resolve_allowlist(self, context: dict[str, Any]) -> list[str]:
        if self.allowlist is not None:
            return sorted(set(self.allowlist))
        if context.get("allowlist"):
            return sorted({str(item).upper() for item in context["allowlist"]})
        allowed_actions = context.get("allowed_actions") or ()
        families = {
            str(item["command_template"]).split()[0].upper()
            for item in allowed_actions
            if isinstance(item, dict) and item.get("command_template")
        }
        if families:
            return sorted(families)
        return list(DEFAULT_ALLOWLIST)

    def _check_reply(
        self,
        reply: dict[str, Any],
        allowed_set: set[str],
        allowed_families: list[str],
    ) -> None:
        try:
            contracts.validate(contracts.FIX_PLAN, reply)
        except contracts.ContractError as exc:
            raise LLMSchemaError(str(exc), raw_reply=json.dumps(reply)) from exc

        rationale = str(reply.get("rationale", "")).strip()
        if not rationale:
            raise LLMSchemaError(
                "planner requires a non-empty rationale",
                raw_reply=json.dumps(reply),
            )

        decision = str(reply["decision"])
        commands = list(reply.get("commands", ()))
        if decision == "plan":
            if len(commands) != 1:
                raise _AllowlistViolation(
                    f"planner requires exactly 1 action when decision='plan', got {len(commands)}",
                    raw_reply=json.dumps(reply),
                )
            family, _params, parse_err = parse_command(commands[0])
            if parse_err is not None or family not in allowed_set:
                raise _AllowlistViolation(
                    f"planner action {commands[0]!r} is outside allowlist {allowed_families}",
                    raw_reply=json.dumps(reply),
                )
        elif commands:
            raise _AllowlistViolation(
                f"planner decision {decision!r} must carry 0 commands, got {len(commands)}",
                raw_reply=json.dumps(reply),
            )

    def plan(self, context: dict[str, Any], attempt: int = 1) -> FixPlan:
        allowed_families = self._resolve_allowlist(context)
        allowed_set = set(allowed_families)
        request_context = {**context, "allowlist": allowed_families}
        user_text, rendered_prompt = render_planner_prompt(request_context)
        prompt_hash = (
            "sha256:" + hashlib.sha256(rendered_prompt.encode("utf-8")).hexdigest()[:16]
        )
        schema = contracts.load_schema(contracts.FIX_PLAN)

        try:
            reply = self.client.chat_json(
                model=self.model,
                system_prompt=PLANNER_SYSTEM_PROMPT,
                user_text=user_text,
                schema=schema,
                schema_name="FixPlanReply",
                temperature=0.0,
                max_tokens=self.max_tokens,
            )
            self._check_reply(reply, allowed_set, allowed_families)
        except _AllowlistViolation:
            raise
        except (LLMParseError, LLMSchemaError, contracts.ContractError) as first_exc:
            if self.repair_attempts <= 0:
                raise
            raw_output = getattr(first_exc, "raw_reply", None) or ""
            repair_messages = [
                {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": raw_output},
                {
                    "role": "user",
                    "content": (
                        f"Your previous response failed validation ({first_exc}). "
                        f"Raw output was:\n{raw_output}\n"
                        f"Return a single corrected JSON object matching FixPlanReply using only allowlist {allowed_families}."
                    ),
                },
            ]
            reply = self.client.chat_json(
                model=self.model,
                system_prompt=PLANNER_SYSTEM_PROMPT,
                messages=repair_messages,
                schema=schema,
                schema_name="FixPlanReply",
                temperature=0.0,
                max_tokens=self.max_tokens,
            )
            self._check_reply(reply, allowed_set, allowed_families)

        exchanges = getattr(self.client, "exchanges", None)
        call_id: str | None = None
        if isinstance(exchanges, list) and exchanges:
            last_ex = exchanges[-1]
            if isinstance(last_ex, Mapping):
                raw_id = last_ex.get("call_id") or last_ex.get("response_id")
                if raw_id:
                    call_id = str(raw_id)
        if call_id is None:
            call_id = f"call_{secrets.token_hex(8)}"

        layer = int(context["layer"])
        return FixPlan.from_reply(
            reply,
            plan_id=f"plan_{layer:04d}_{attempt}",
            layer=layer,
            model=self.model,
            total_layers=int(context["job"]["total_layers"]),
            fix_delay_layers=int(context["constraints"]["fix_layer"]) - layer,
            decoding={"temperature": 0.0, "max_tokens": self.max_tokens},
            source=self.source,
            prompt=rendered_prompt,
            prompt_hash=prompt_hash,
            call_id=call_id,
        )

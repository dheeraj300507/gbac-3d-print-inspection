"""The state machine. One inspection cycle, and the loop that drives it.

The order inside a cycle is the design's, and it is not arbitrary:

    pause -> park -> capture -> resume -> vision -> gate -> info -> planner
          -> validator -> executor -> (next inspection) verify -> supervisor

The model calls sit after the resume, because change 1 of the seven delay fixes is
to move them out of the pause. The park macro and the slicer's layer-change block
are NOT generated here: this repo consumes `pause_resume.is_paused` and a layer
number, and the gcode that produces them lives in the slicer profile.

Nothing in this module may bypass the validator. If a command is going to the
printer, it arrived here as a ValidationVerdict that allowed it.
"""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from .audit import AuditLog
from .capture import (
    CaptureBundle,
    CaptureNode,
    DirectoryFrameSource,
    FrameMissing,
    HttpFrameSource,
    NoFrameSource,
    RasterFrameSource,
)
from .config import ConfigError, ModelConfig, RunConfig
from .contracts import ContractError
from .envelope import Envelope
from .executor import Executor, ExecutionResult, inverse_command
from .gate import GateVerdict, evaluate
from .guard import MeasurementGuard, ScriptedGuard
from .history import RepairHistoryStore
from .info import build_context
from .llm import LLMError
from .moonraker import HttpTransport, MoonrakerClient, MoonrakerError, PrinterState
from .mock_transport import MockTransport
from .planner import CannedPlanner, FixPlan, HttpPlanner
from .supervisor import (
    Decision,
    HumanFlag,
    decide_after_gate,
    decide_after_validation,
    decide_after_verify,
)
from .validator import ValidationVerdict, ValidatorState, validate_plan
from .verifier import DifferenceVerifier, ScriptedVerifier, VerifyVerdict
from .vision import (
    CannedVision,
    HttpVision,
    NoVision,
    RemoteVision,
    ScriptedVision,
    VisionResult,
)

_HUMAN_REASON = {
    "uncertain_escalate": "uncertain",
    "mechanical_defect": "mechanical_defect",
    "retry_cap": "fix_failed_twice",
    "fix_failed_rollback": "fix_failed_twice",
    "plan_rejected_escalate": "envelope_refusal",
    "safety_flag": "fix_failed_twice",
}

logger = logging.getLogger(__name__)


def new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"run_{stamp}_{secrets.token_hex(3)}"


class Pipeline:
    def __init__(
        self,
        config: RunConfig,
        *,
        client: MoonrakerClient,
        capture: CaptureNode,
        vision: Any,
        planner: Any,
        verifier: Any,
        audit: AuditLog,
        envelope: Envelope,
        run_id: str,
        history: RepairHistoryStore | None = None,
        guard: Any = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.client = client
        self.capture = capture
        self.vision = vision
        self.planner = planner
        self.verifier = verifier
        self.guard = guard or (
            ScriptedGuard()
            if config.mode == "mock"
            else MeasurementGuard(threshold=config.guard_threshold)
        )
        self.audit = audit
        self.envelope = envelope
        self.run_id = run_id
        self.history = history or RepairHistoryStore(
            config.history_path or (Path(config.runs_dir) / "repair_history.db")
        )
        self._sleep = sleep_fn
        self._clock = clock_fn
        self.executor = Executor(
            client, mode=config.mode, runs_dir=config.runs_dir, run_id=run_id
        )
        self.state: dict[str, Any] = {
            "captures": {},
            "reference_capture": None,
            "vision": {},
            "gates": {},
            "guards": {},
            "validations": [],
            "executions": [],
            "verifies": [],
            "decisions": [],
            "human_flags": [],
            "active_fix": None,
            "active_adjustments": {},
            "pending_rollback": None,
            "safety_flags": [],
            "capture_failures": [],
            "klipper_shutdown": False,
            "halted_reason": None,
            "counters": {
                "retries": {"vision": 0, "capture": 0, "planner": 0, "validator": 0},
                "attempts": {},
                "replans_used": 0,
            },
        }
        self._resumed_layers: set[int] = set()
        self._shutdown_handled = False

    # -- wiring -------------------------------------------------------------

    @classmethod
    def build(cls, config: RunConfig, *, run_id: str | None = None) -> "Pipeline":
        run_id = run_id or new_run_id()
        if config.mode == "software_loop" and not config.software_loop:
            raise ConfigError(
                "software_loop mode requires explicit software_loop=True (--software-loop)"
            )
        if config.mode in ("mock", "software_loop"):
            client = MoonrakerClient(MockTransport())
        else:
            client = MoonrakerClient(
                HttpTransport(config.endpoint.url, config.endpoint.timeout_s)
            )
        if config.camera.top_url:
            frame_source: Any = HttpFrameSource(config.camera.top_url)
        elif config.gcode_path is not None:
            raster = RasterFrameSource(config.gcode_path)
            frame_source = raster if raster.has_path_data else NoFrameSource()
        elif any(Path(config.frames_dir).glob("*.png")) or any(
            Path(config.frames_dir).glob("*.jpg")
        ):
            frame_source = DirectoryFrameSource(config.frames_dir)
        elif config.mode == "mock":
            frame_source = NoFrameSource()
        else:
            frame_source = DirectoryFrameSource(config.frames_dir)
        capture = CaptureNode(
            client,
            frame_source,
            runs_dir=config.runs_dir,
            run_id=run_id,
            mode=config.mode,
            settle_ms=config.camera.settle_ms,
            part_bounds_mm=config.job.part_bounds_mm,
        )
        fixtures = Path(__file__).resolve().parents[1] / "fixtures"
        if config.mode == "mock":
            vision: Any = ScriptedVision(fixtures / "canned_vision.json")
            planner: Any = CannedPlanner(fixtures / "canned_plan.json")
        else:
            vision_url = config.vision.base_url or config.llm_base_url
            vision_model = config.vision.model or config.vision_model
            if vision_url and vision_model:
                vision = RemoteVision.from_config(
                    ModelConfig(
                        base_url=vision_url,
                        model=vision_model,
                        api_key=config.vision.api_key,
                        timeout_s=config.vision.timeout_s,
                        max_tokens=config.vision.max_tokens,
                        retries=config.vision.retries,
                    )
                )
            else:
                vision = NoVision()

            planner_url = config.planner.base_url or config.llm_base_url
            if planner_url:
                planner = HttpPlanner.from_config(
                    ModelConfig(
                        base_url=planner_url,
                        model=config.planner.model or config.planner_model,
                        api_key=config.planner.api_key,
                        timeout_s=config.planner.timeout_s,
                        max_tokens=config.planner.max_tokens,
                        retries=config.planner.retries,
                    )
                )
            else:
                planner = CannedPlanner(fixtures / "canned_plan.json")
        if config.is_provisional_tolerance:
            logger.warning(
                "VERIFY_TOLERANCE is using the provisional 3-step mapping; "
                "re-calibrate before trusting real camera frames with noise or "
                "after changing SUPERSAMPLE_FACTOR, px_per_mm, or bbox rules."
            )
        verifier: Any = (
            ScriptedVerifier("better")
            if config.mode == "mock"
            else DifferenceVerifier(tolerance=config.verify_tolerance)
        )
        guard: Any = (
            ScriptedGuard()
            if config.mode == "mock"
            else MeasurementGuard(threshold=config.guard_threshold)
        )
        envelope = Envelope.load(config.envelope_path)
        audit = AuditLog(
            Path(config.runs_dir) / run_id / "audit.jsonl", run_id, config.mode
        )
        history = RepairHistoryStore(
            config.history_path or (Path(config.runs_dir) / "repair_history.db")
        )
        return cls(
            config,
            client=client,
            capture=capture,
            vision=vision,
            planner=planner,
            verifier=verifier,
            guard=guard,
            audit=audit,
            envelope=envelope,
            run_id=run_id,
            history=history,
        )

    # -- one cycle ----------------------------------------------------------

    def inspect(self, layer: int) -> dict[str, Any]:
        if self.config.mode == "live":
            try:
                state = self.client.state()
                if state.state == "printing" and not state.is_paused:
                    paused = self.executor.pause()
                    self.audit.write(
                        stage="supervisor",
                        event="print_paused",
                        payload={"reason": "layer_inspection", "sent": paused},
                        layer=layer,
                    )
            except MoonrakerError as exc:
                is_sd, sd_msg = self.client.is_shutdown()
                self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
                return {"layer": layer, "klipper_shutdown": True, "error": str(exc)}
        capture_attempt = 1
        try:
            bundle = self._capture(layer, attempt=1)
            if self._shutdown_handled:
                return {"layer": layer, "klipper_shutdown": True}
            vision = self._analyse_vision(bundle, layer)
            self._record_vision(vision)

            gate = evaluate(
                vision,
                envelope=self.envelope,
                retake_count=0,
                pending_rollback=self.state["pending_rollback"] is not None,
            )
            if gate.route == "retake":
                self.state["counters"]["retries"]["capture"] += 1
                capture_attempt = 2
                bundle = self._capture(layer, attempt=2)
                if self._shutdown_handled:
                    return {"layer": layer, "klipper_shutdown": True}
                vision = self._analyse_vision(bundle, layer)
                self._record_vision(vision)
                gate = evaluate(
                    vision,
                    envelope=self.envelope,
                    retake_count=1,
                    pending_rollback=self.state["pending_rollback"] is not None,
                )
            self.state["gates"][layer] = gate
            self.audit.write(
                stage="gate",
                event="gate_verdict",
                payload=gate.to_dict(),
                layer=layer,
                inputs_ref=gate.vision_ref,
            )

            if gate.reason == "clean_resume" and self.state["reference_capture"] is None:
                self.state["reference_capture"] = bundle

            # The frame is in hand, so the pause is over. Model calls run while the
            # next layer prints.
            self._resume(layer, reason="inspection frame captured")
            if self._shutdown_handled:
                return {"layer": layer, "klipper_shutdown": True}
        except FrameMissing as exc:
            return self._handle_capture_failure(
                layer, exc, attempt=capture_attempt
            )
        except MoonrakerError as exc:
            is_sd, sd_msg = self.client.is_shutdown()
            self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
            return {"layer": layer, "klipper_shutdown": True, "error": str(exc)}
        finally:
            if (
                self.config.mode == "live"
                and layer not in self._resumed_layers
                and not self._shutdown_handled
            ):
                try:
                    self._resume(
                        layer, reason="watchdog resume after unexpected error"
                    )
                except MoonrakerError as exc:
                    self._handle_shutdown(layer, str(exc))

        if self._shutdown_handled:
            return {"layer": layer, "klipper_shutdown": True}

        due = self._verify_if_due(layer, bundle)
        if due in ("resumed", "blocked"):
            return {"layer": layer, "stopped_at": due}

        decision = decide_after_gate(
            gate,
            safety_flags=self.state["safety_flags"],
            pending_rollback=self.state["pending_rollback"] is not None,
            active_fix=self.state["active_fix"],
        )

        if decision.next == "planner":
            ref_bundle = self.state.get("reference_capture")
            guard_verdict = self.guard.evaluate(
                bundle,
                layer=layer,
                defect_class=str(gate.defect_class or "unknown"),
                region=gate.region,
                reference_frame=ref_bundle,
                reference_layer=(
                    int(ref_bundle.layer) if ref_bundle is not None else None
                ),
            )
            self.state["guards"][layer] = guard_verdict
            self.audit.write(
                stage="guard",
                event="guard_passed" if guard_verdict.allowed else "guard_blocked",
                payload=guard_verdict.to_dict(),
                layer=layer,
                inputs_ref=gate.vision_ref,
            )
            if not guard_verdict.allowed:
                decision = Decision(
                    next="human",
                    reason_code="uncertain_escalate",
                    reason=(
                        f"measurement guard refused ({guard_verdict.failed_check}): "
                        f"{guard_verdict.reason}"
                    ),
                )

        self._record_decision(decision, layer)

        if decision.next == "resume":
            self._resume(layer, reason=decision.reason)
        elif decision.next == "planner":
            self._plan_and_apply(layer, gate)
        else:
            self._flag_human(layer, decision, vision, bundle)
        return {"layer": layer, "gate": gate.to_dict()}

    def _finish_run(self) -> dict[str, Any]:
        summary = self.summary()
        self.audit.write(stage="supervisor", event="run_finished", payload=summary)
        return summary

    def run(self, max_layer: int | None = None) -> dict[str, Any]:
        total = self.config.job.total_layers
        last = max_layer if max_layer is not None else total
        if self.config.mode in ("mock", "software_loop"):
            layer = self.config.inspect_every_layers
            while layer <= last:
                try:
                    self.inspect(layer)
                except MoonrakerError as exc:
                    is_sd, sd_msg = self.client.is_shutdown()
                    self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
                    break
                if self._shutdown_handled:
                    break
                layer += self.config.inspect_every_layers
            return self._finish_run()

        # Step A: Wait for an active print before inspecting any layers.
        wait_start = self._clock()
        while True:
            try:
                state = self.client.state()
            except MoonrakerError as exc:
                is_sd, sd_msg = self.client.is_shutdown()
                self._handle_shutdown(None, sd_msg or str(exc))
                return self._finish_run()

            if state.state in ("shutdown", "error"):
                is_sd, sd_msg = self.client.is_shutdown()
                if is_sd or state.state == "shutdown":
                    self._handle_shutdown(None, sd_msg or f"klipper {state.state}")
                else:
                    reason = f"printer_state_{state.state}"
                    self.state["halted_reason"] = reason
                    self.audit.write(
                        stage="supervisor",
                        event="print_stopped",
                        payload={"reason": reason},
                    )
                return self._finish_run()

            if state.state in ("complete", "cancelled"):
                if state.state == "cancelled":
                    self.state["halted_reason"] = "print_cancelled"
                    self.audit.write(
                        stage="supervisor",
                        event="print_stopped",
                        payload={"reason": "print_cancelled"},
                    )
                return self._finish_run()

            if state.state in ("printing", "paused"):
                break

            is_sd, sd_msg = self.client.is_shutdown()
            if is_sd:
                self._handle_shutdown(None, sd_msg or "klipper shutdown")
                return self._finish_run()

            if (
                self.config.sync_timeout_s is not None
                and (self._clock() - wait_start) >= self.config.sync_timeout_s
            ):
                reason = "sync_timeout_waiting_for_print"
                self.state["safety_flags"].append(reason)
                self.state["halted_reason"] = reason
                self.audit.write(
                    stage="supervisor",
                    event="print_stopped",
                    payload={"reason": reason},
                )
                return self._finish_run()

            self._sleep(self.config.poll_interval_s)

        # Step B: Wait for each target layer checkpoint.
        step = self.config.inspect_every_layers
        layer = step
        while layer <= last:
            wait_start = self._clock()
            should_stop = False
            while True:
                try:
                    state = self.client.state()
                except MoonrakerError as exc:
                    is_sd, sd_msg = self.client.is_shutdown()
                    self._handle_shutdown(layer, sd_msg or str(exc))
                    should_stop = True
                    break

                if state.state in ("shutdown", "error"):
                    is_sd, sd_msg = self.client.is_shutdown()
                    if is_sd or state.state == "shutdown":
                        self._handle_shutdown(layer, sd_msg or f"klipper {state.state}")
                    else:
                        reason = f"printer_state_{state.state}"
                        self.state["halted_reason"] = reason
                        self.audit.write(
                            stage="supervisor",
                            event="print_stopped",
                            payload={"reason": reason},
                            layer=layer,
                        )
                    should_stop = True
                    break

                if state.state == "standby":
                    is_sd, sd_msg = self.client.is_shutdown()
                    if is_sd:
                        self._handle_shutdown(layer, sd_msg or "klipper shutdown")
                    else:
                        reason = "print_returned_to_standby"
                        self.state["halted_reason"] = reason
                        self.audit.write(
                            stage="supervisor",
                            event="print_stopped",
                            payload={"reason": reason},
                            layer=layer,
                        )
                    should_stop = True
                    break

                if state.state in ("complete", "cancelled"):
                    if state.state == "cancelled":
                        self.state["halted_reason"] = "print_cancelled"
                        self.audit.write(
                            stage="supervisor",
                            event="print_stopped",
                            payload={"reason": "print_cancelled"},
                            layer=layer,
                        )
                    should_stop = True
                    break

                if (
                    state.state in ("printing", "paused")
                    and state.current_layer is not None
                    and state.current_layer >= layer
                ):
                    break

                is_sd, sd_msg = self.client.is_shutdown()
                if is_sd:
                    self._handle_shutdown(layer, sd_msg or "klipper shutdown")
                    should_stop = True
                    break

                if (
                    self.config.sync_timeout_s is not None
                    and (self._clock() - wait_start) >= self.config.sync_timeout_s
                ):
                    reason = f"sync_timeout_at_layer_{layer}"
                    self.state["safety_flags"].append(reason)
                    self.state["halted_reason"] = reason
                    self.audit.write(
                        stage="supervisor",
                        event="print_stopped",
                        payload={"reason": reason},
                        layer=layer,
                    )
                    should_stop = True
                    break

                self._sleep(self.config.poll_interval_s)

            if should_stop:
                break

            try:
                self.inspect(layer)
            except MoonrakerError as exc:
                is_sd, sd_msg = self.client.is_shutdown()
                self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
                break

            if self._shutdown_handled:
                break

            layer += step
            if state.current_layer is not None and state.current_layer >= layer:
                layer = ((state.current_layer // step) + 1) * step

        return self._finish_run()

    # -- planning -----------------------------------------------------------

    def _plan_and_apply(self, layer: int, gate: GateVerdict) -> None:
        try:
            printer_state = self.client.state()
        except MoonrakerError as exc:
            is_sd, sd_msg = self.client.is_shutdown()
            self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
            return
        context = build_context(
            run_id=self.run_id,
            layer=layer,
            gate=gate,
            state=printer_state,
            job=self.config.job,
            envelope=self.envelope,
            fix_delay_layers=self.config.fix_delay_layers,
            history=self.history,
        )
        context["allowed_actions"] = self.envelope.allowed_actions(
            self.config.job.hotend_target_c
        )
        forbidden = tuple(context["constraints"]["must_not_repeat"])
        try:
            plan = self.planner.plan(context, attempt=1)
        except (LLMError, ContractError) as exc:
            self._record_llm_exchanges(self.planner, stage="planner", layer=layer)
            decision = Decision(
                next="human",
                reason_code="uncertain_escalate",
                reason=f"planner failed: {type(exc).__name__}: {exc}",
            )
            self._record_decision(decision, layer)
            self._flag_human(layer, decision, self.state["vision"].get(layer), None)
            return
        self._record_llm_exchanges(self.planner, stage="planner", layer=layer)
        self.audit.write(
            stage="planner",
            event="plan_proposed",
            payload=plan.to_dict(),
            layer=layer,
            model=plan.model,
        )
        try:
            verdict = self._validate(plan, forbidden_commands=forbidden)
        except MoonrakerError as exc:
            is_sd, sd_msg = self.client.is_shutdown()
            self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
            return
        decision = decide_after_validation(
            verdict, replans_used=self.state["counters"]["replans_used"]
        )
        if decision.next == "planner":
            self.state["counters"]["replans_used"] += 1
            self.state["counters"]["retries"]["planner"] += 1
            self._record_decision(decision, layer)
            try:
                plan = self.planner.plan(context, attempt=2)
            except (LLMError, ContractError) as exc:
                self._record_llm_exchanges(
                    self.planner, stage="planner", layer=layer
                )
                escalation = Decision(
                    next="human",
                    reason_code="uncertain_escalate",
                    reason=f"planner replan failed: {type(exc).__name__}: {exc}",
                )
                self._record_decision(escalation, layer)
                self._flag_human(
                    layer, escalation, self.state["vision"].get(layer), None
                )
                return
            self._record_llm_exchanges(self.planner, stage="planner", layer=layer)
            self.audit.write(
                stage="planner",
                event="plan_proposed",
                payload=plan.to_dict(),
                layer=layer,
                model=plan.model,
            )
            try:
                verdict = self._validate(plan, forbidden_commands=forbidden)
            except MoonrakerError as exc:
                is_sd, sd_msg = self.client.is_shutdown()
                self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
                return
            decision = decide_after_validation(
                verdict, replans_used=self.state["counters"]["replans_used"]
            )

        if decision.next != "executor":
            self._record_decision(decision, layer)
            self._flag_human(layer, decision, self.state["vision"].get(layer), None)
            return

        try:
            before = self.client.state()
        except MoonrakerError as exc:
            is_sd, sd_msg = self.client.is_shutdown()
            self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
            return
        result = self.executor.execute(verdict, layer)
        self.state["executions"].append(result)
        for event in result.audit_events:
            self.audit.write(
                stage="executor",
                event=event["event"],
                payload=event,
                layer=layer,
                inputs_ref=verdict.plan_id,
            )
        if not result.all_ok:
            is_sd, sd_msg = self.client.is_shutdown()
            if is_sd:
                self._handle_shutdown(
                    layer, sd_msg or result.error or "klipper shutdown"
                )
                return
            self.state["safety_flags"].append(f"send_failed_at_layer_{layer}")
            self._flag_human(
                layer,
                Decision(
                    next="human",
                    reason_code="safety_flag",
                    reason=f"a command failed to send: {result.error}",
                ),
                self.state["vision"].get(layer),
                None,
            )
            return

        self._update_active_adjustments(result)
        self._record_decision(decision, layer)
        attempts = self.state["counters"]["attempts"]
        attempts[gate.defect_class or "unknown"] = (
            attempts.get(gate.defect_class or "unknown", 0) + 1
        )
        self.state["active_fix"] = {
            "plan_id": plan.plan_id,
            "defect_class": gate.defect_class,
            "region": gate.region,
            "before_layer": layer,
            "fix_layer": plan.fix_layer,
            "commands": list(plan.commands),
            "validated_commands": list(verdict.approved_commands),
            "before_state": before.to_dict(),
            "withheld": result.withheld,
        }
        self._resume(layer, reason="fix queued")

    def _validate(
        self, plan: FixPlan, *, forbidden_commands: Sequence[str] = ()
    ) -> ValidationVerdict:
        state = self.client.state()
        verdict = validate_plan(
            plan,
            ValidatorState(
                hotend_target_c=state.hotend_target,
                z_offset_total_mm=state.z_offset_mm,
                extrude_factor=state.extrude_factor,
                speed_factor=state.speed_factor,
            ),
            self.envelope,
            replans_used=self.state["counters"]["replans_used"],
            forbidden_commands=forbidden_commands,
        )
        self.state["validations"].append(verdict)
        self.audit.write(
            stage="validator",
            event="command_validated" if verdict.allowed else "command_rejected",
            payload=verdict.to_dict(),
            layer=plan.layer,
            inputs_ref=plan.plan_id,
        )
        return verdict

    # -- verification -------------------------------------------------------

    def _verify_if_due(
        self, layer: int, bundle: CaptureBundle
    ) -> str | None:
        fix = self.state["active_fix"]
        if not fix or layer < int(fix["fix_layer"]):
            return None
        vision = self.state["vision"].get(layer)
        verdict: VerifyVerdict = self.verifier.verify(
            plan_id=fix["plan_id"],
            before=self.state["captures"].get(int(fix["before_layer"])),
            after=bundle,
            fix=fix,
            defect_class=fix["defect_class"],
            region=fix["region"],
            tolerance=self.config.verify_tolerance,
        )
        self.state["verifies"].append(verdict)
        self.history.record_attempt(
            job_id=self.run_id,
            layer=int(fix["before_layer"]),
            defect_class=str(fix["defect_class"] or "unknown"),
            region=str(fix["region"]),
            proposed_action=fix["commands"],
            validated_action=fix.get("validated_commands", fix["commands"]),
            verifier_score=verdict.score,
            classification=verdict.verdict,
            tolerance_used=(
                float(verdict.tolerance_used)
                if isinstance(verdict.tolerance_used, (int, float))
                else None
            ),
        )
        self.audit.write(
            stage="verifier",
            event="fix_verified",
            payload=verdict.to_dict(),
            layer=layer,
            inputs_ref=fix["plan_id"],
        )
        attempts = self.state["counters"]["attempts"].get(
            str(fix["defect_class"]), 0
        )
        decision = decide_after_verify(verdict, attempts_for_class=attempts)
        self._record_decision(decision, layer)

        if verdict.verdict == "better":
            self.state["active_fix"] = None
            self._resume(layer, reason=decision.reason)
            return "resumed"

        # worse, no_change or inconclusive: put the lever back before anything else
        command = inverse_command(
            str(fix["commands"][0]), self._state_from(fix["before_state"])
        )
        if command is not None:
            try:
                current_state = self.client.state()
            except MoonrakerError as exc:
                is_sd, sd_msg = self.client.is_shutdown()
                self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
                self.state["pending_rollback"] = {"plan_id": fix["plan_id"]}
                self.state["active_fix"] = None
                return "blocked"
            rollback_verdict = validate_plan(
                FixPlan(
                    plan_id=f"{fix['plan_id']}_rollback",
                    layer=layer,
                    decision="plan",
                    diagnosis="rollback",
                    commands=(command,),
                    rationale="restore the value from before the fix",
                    needs_human=False,
                    expected_effect="none",
                    fix_layer=layer,
                    model="code",
                ),
                ValidatorState(
                    hotend_target_c=current_state.hotend_target,
                    z_offset_total_mm=current_state.z_offset_mm,
                ),
                self.envelope,
                replans_used=0,
            )
            self.state["validations"].append(rollback_verdict)
            if rollback_verdict.allowed:
                result: ExecutionResult = self.executor.execute(rollback_verdict, layer)
                self.state["executions"].append(result)
                if result.all_ok:
                    self._update_active_adjustments(result)
                    verdict = verdict.with_rollback(command, None)
                    self.audit.write(
                        stage="verifier",
                        event="fix_rolled_back",
                        payload={"plan_id": fix["plan_id"], "command": command},
                        layer=layer,
                        inputs_ref=fix["plan_id"],
                    )
                else:
                    is_sd, sd_msg = self.client.is_shutdown()
                    if is_sd:
                        self._handle_shutdown(
                            layer, sd_msg or result.error or "klipper shutdown"
                        )
                    else:
                        self.state["safety_flags"].append(
                            f"rollback_failed_at_layer_{layer}"
                        )
                        self._flag_human(
                            layer,
                            Decision(
                                next="human",
                                reason_code="safety_flag",
                                reason=f"rollback command failed to send: {result.error}",
                            ),
                            vision,
                            bundle,
                        )
                    self.state["pending_rollback"] = {"plan_id": fix["plan_id"]}
                    self.state["active_fix"] = None
                    return "blocked"
            else:
                self._flag_human(
                    layer,
                    Decision(
                        next="human",
                        reason_code="plan_rejected_escalate",
                        reason=(
                            "the rollback itself was refused: "
                            f"{rollback_verdict.failed_reason}"
                        ),
                    ),
                    vision,
                    bundle,
                )
                self.state["pending_rollback"] = {"plan_id": fix["plan_id"]}
                self.state["active_fix"] = None
                return "blocked"

        self.state["pending_rollback"] = {"plan_id": fix["plan_id"]}
        self.state["active_fix"] = None
        self._flag_human(layer, decision, vision, bundle)
        return "blocked"

    # -- helpers ------------------------------------------------------------

    def _state_from(self, snapshot: dict[str, Any]) -> PrinterState:
        """Rebuild the pre-fix state from the snapshot taken before the send."""
        status = {
            "print_stats": {
                "state": snapshot.get("state", "printing"),
                "print_duration": snapshot.get("print_duration", 0.0),
            },
            "pause_resume": {"is_paused": snapshot.get("is_paused", False)},
            "toolhead": {
                "position": snapshot.get("position", [0, 0, 0]),
                "homed_axes": snapshot.get("homed_axes", ""),
            },
            "gcode_move": {
                "extrude_factor": snapshot.get("extrude_factor", 1.0),
                "speed_factor": snapshot.get("speed_factor", 1.0),
                "homing_origin": [0.0, 0.0, snapshot.get("z_offset_mm", 0.0)],
            },
            "extruder": {
                "temperature": snapshot.get("hotend_temperature", 0.0),
                "target": snapshot.get("hotend_target", 0.0),
            },
            "heater_bed": {
                "temperature": snapshot.get("bed_temperature", 0.0),
                "target": snapshot.get("bed_target", 0.0),
            },
        }
        return PrinterState.from_status(status)

    def _record_llm_exchanges(
        self, node: Any, *, stage: str, layer: int
    ) -> None:
        client = getattr(node, "client", None)
        if client is None or not hasattr(client, "pop_exchanges"):
            return
        model_name = getattr(node, "model", None)
        for exchange in client.pop_exchanges():
            self.audit.write(
                stage=stage,
                event="llm_exchange",
                payload=exchange,
                layer=layer,
                model=model_name,
            )

    def _analyse_vision(self, bundle: CaptureBundle, layer: int) -> VisionResult:
        try:
            return self.vision.analyse(bundle, None)
        except (LLMError, ContractError) as exc:
            return VisionResult(
                layer=layer,
                report={"assessable": False},
                parse_ok=False,
                parse_error=f"{type(exc).__name__}: {exc}",
                model=getattr(self.vision, "model", "unknown"),
                prompt_hash="sha256:error",
                latency_ms=0,
                images_ref=f"state.captures[{layer}]",
                failure_reason="vision_http_error",
                source=getattr(self.vision, "source", "remote"),
                status="vision_failed",
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._record_llm_exchanges(self.vision, stage="vision", layer=layer)

    def _capture(self, layer: int, attempt: int) -> CaptureBundle:
        bundle = self.capture.capture(layer, attempt)
        self.state["captures"][layer] = bundle
        self.audit.write(
            stage="capture",
            event="layer_captured",
            payload=bundle.to_dict(),
            layer=layer,
        )
        return bundle

    def _record_vision(self, vision: VisionResult) -> None:
        self.state["vision"][vision.layer] = vision
        self.audit.write(
            stage="vision",
            event="vision_result",
            payload=vision.to_dict(),
            layer=vision.layer,
            model=vision.model,
            inputs_ref=vision.images_ref,
        )

    def _record_decision(self, decision: Decision, layer: int) -> None:
        self.state["decisions"].append(decision)
        self.audit.write(
            stage="supervisor",
            event="supervisor_decision",
            payload=decision.to_dict(),
            layer=layer,
            model=decision.model,
        )

    def _handle_capture_failure(
        self, layer: int, exc: FrameMissing, *, attempt: int = 1
    ) -> dict[str, Any]:
        watchdog_resumed = False
        try:
            self._resume(layer, reason=f"camera watchdog resume: {exc}")
            watchdog_resumed = not self._shutdown_handled
        except MoonrakerError as mr_exc:
            self._handle_shutdown(layer, str(mr_exc))

        if self._shutdown_handled:
            return {
                "layer": layer,
                "capture_failed": True,
                "error": str(exc),
                "watchdog_resumed": False,
                "klipper_shutdown": True,
            }

        safe_state = self._safe_state_dict()
        frame_source = getattr(self.capture, "frame_source", None)
        source_kind = (
            frame_source.describe() if frame_source is not None else "unknown"
        )
        failed_bundle = CaptureBundle(
            run_id=self.run_id,
            layer=layer,
            captured_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            mode=self.config.mode,
            images={
                "top": {
                    "path": None,
                    "sha256": None,
                    "bytes": 0,
                    "status": "failed",
                    "source": source_kind,
                    "error": str(exc),
                },
                "front": {
                    "path": None,
                    "sha256": None,
                    "bytes": 0,
                    "status": "not_configured",
                },
            },
            state=safe_state,
            capture_attempt=attempt,
            head_parked_ack=None,
            settle_ms=int(getattr(self.capture, "settle_ms", 0)),
            top_bytes=b"",
        )
        self.state["captures"][layer] = failed_bundle
        self.audit.write(
            stage="capture",
            event="layer_captured",
            payload=failed_bundle.to_dict(),
            layer=layer,
        )
        self.state["capture_failures"].append(
            {
                "layer": layer,
                "error": str(exc),
                "kind": type(exc).__name__,
                "watchdog_resumed": watchdog_resumed,
            }
        )
        flag = HumanFlag(
            layer=layer,
            images=(),
            vision_observation=f"capture failed: {exc}",
            reason="uncertain",
            printer_state=safe_state,
        )
        self.state["human_flags"].append(flag)
        self.audit.write(
            stage="supervisor",
            event="human_flagged",
            payload=flag.to_dict(),
            layer=layer,
        )
        return {
            "layer": layer,
            "capture_failed": True,
            "error": str(exc),
            "watchdog_resumed": watchdog_resumed,
        }

    def _safe_state_dict(self) -> dict[str, Any]:
        try:
            return self.client.state().to_dict()
        except MoonrakerError as exc:
            return {"state": "shutdown", "error": str(exc)}

    def _handle_shutdown(self, layer: int | None, reason: str) -> None:
        if self._shutdown_handled:
            return
        self._shutdown_handled = True
        self.state["klipper_shutdown"] = True
        self.state["halted_reason"] = reason
        flag_name = (
            f"klipper_shutdown_at_layer_{layer}"
            if layer is not None
            else "klipper_shutdown"
        )
        self.state["safety_flags"].append(flag_name)
        self.audit.write(
            stage="supervisor",
            event="print_stopped",
            payload={"reason": reason, "klipper_shutdown": True},
            layer=layer,
        )
        bundle = self.state["captures"].get(layer) if layer is not None else None
        images: tuple[str, ...] = ()
        if bundle is not None:
            top = bundle.images.get("top", {})
            if top.get("path"):
                images = (str(top["path"]),)
        vision = self.state["vision"].get(layer) if layer is not None else None
        flag = HumanFlag(
            layer=layer if layer is not None else 0,
            images=images,
            vision_observation=(
                f"klipper shutdown: {reason}"
                if not (vision and vision.summary)
                else f"{vision.summary} (klipper shutdown: {reason})"
            ),
            reason="uncertain",
            printer_state=self._safe_state_dict(),
        )
        self.state["human_flags"].append(flag)
        self.audit.write(
            stage="supervisor",
            event="human_flagged",
            payload=flag.to_dict(),
            layer=layer,
        )

    def _update_active_adjustments(self, result: ExecutionResult) -> None:
        if result.withheld or not result.all_ok:
            return
        readback = result.readback
        if not isinstance(readback, dict):
            return
        adj = dict(self.state.get("active_adjustments", {}))
        if "extrude_factor" in readback and readback["extrude_factor"] is not None:
            adj["extrude_factor"] = float(readback["extrude_factor"])
        if "speed_factor" in readback and readback["speed_factor"] is not None:
            adj["speed_factor"] = float(readback["speed_factor"])
        if "z_offset_mm" in readback and readback["z_offset_mm"] is not None:
            adj["z_offset_mm"] = float(readback["z_offset_mm"])
        self.state["active_adjustments"] = adj

    def _resume(self, layer: int, *, reason: str) -> None:
        if layer in self._resumed_layers:
            return
        if self.config.mode == "dryrun":
            sent = self.executor.resume()
            self._resumed_layers.add(layer)
            self.audit.write(
                stage="supervisor",
                event="print_resumed",
                payload={"reason": reason, "sent": sent},
                layer=layer,
            )
            return

        try:
            pre_state = self.client.state()
            if self.config.mode == "live" and not pre_state.is_paused:
                self._resumed_layers.add(layer)
                return
            if pre_state.is_paused:
                target_ef = pre_state.extrude_factor
                target_sf = pre_state.speed_factor
                target_z = pre_state.z_offset_mm
                self.state["active_adjustments"] = {
                    "extrude_factor": target_ef,
                    "speed_factor": target_sf,
                    "z_offset_mm": target_z,
                }
            else:
                adj = self.state.get("active_adjustments") or {}
                target_ef = float(adj.get("extrude_factor", pre_state.extrude_factor))
                target_sf = float(adj.get("speed_factor", pre_state.speed_factor))
                target_z = float(adj.get("z_offset_mm", pre_state.z_offset_mm))
            sent = self.executor.resume()
        except MoonrakerError as exc:
            is_sd, sd_msg = self.client.is_shutdown()
            self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
            return

        self._resumed_layers.add(layer)
        self.audit.write(
            stage="supervisor",
            event="print_resumed",
            payload={"reason": reason, "sent": sent},
            layer=layer,
        )

        if not sent:
            return

        try:
            post_state = self.client.state()
        except MoonrakerError as exc:
            is_sd, sd_msg = self.client.is_shutdown()
            self._handle_shutdown(layer, sd_msg or str(exc) if is_sd else str(exc))
            return

        candidates: list[str] = []
        z_excess = False
        if abs(post_state.extrude_factor - target_ef) > 1e-4:
            candidates.append(f"M221 S{int(round(target_ef * 100))}")
        if abs(post_state.speed_factor - target_sf) > 1e-4:
            candidates.append(f"M220 S{int(round(target_sf * 100))}")
        if abs(post_state.z_offset_mm - target_z) > 1e-4:
            z_delta = target_z - post_state.z_offset_mm
            if abs(z_delta) <= self.envelope.z_per_step_mm + 1e-9:
                z_val = round(target_z, 4)
                if z_val == 0:
                    z_val = 0.0
                candidates.append(f"SET_GCODE_OFFSET Z={z_val:g}")
            else:
                z_excess = True

        max_cmds = self.envelope.max_commands_per_cycle
        excess_commands = len(candidates) > max_cmds
        commands = tuple(candidates[:max_cmds])

        if commands:
            restore_plan = FixPlan(
                plan_id=f"restore_{layer:04d}",
                layer=layer,
                decision="plan",
                diagnosis="preserve active adjustment across Klipper RESUME",
                commands=commands,
                rationale=(
                    "re-apply validator-approved adjustment overwritten by "
                    "PAUSE_STATE restore"
                ),
                needs_human=False,
                expected_effect="restore pre-resume printer factors",
                fix_layer=layer,
                model="code",
            )
            verdict = validate_plan(
                restore_plan,
                ValidatorState(
                    hotend_target_c=post_state.hotend_target,
                    z_offset_total_mm=post_state.z_offset_mm,
                    extrude_factor=post_state.extrude_factor,
                    speed_factor=post_state.speed_factor,
                ),
                self.envelope,
                replans_used=0,
                forbidden_commands=(),
            )
            self.state["validations"].append(verdict)
            self.audit.write(
                stage="validator",
                event="command_validated" if verdict.allowed else "command_rejected",
                payload=verdict.to_dict(),
                layer=layer,
                inputs_ref=restore_plan.plan_id,
            )
            res: ExecutionResult | None = None
            if verdict.allowed:
                res = self.executor.execute(verdict, layer)
                self.state["executions"].append(res)
                for event in res.audit_events:
                    self.audit.write(
                        stage="executor",
                        event=event["event"],
                        payload=event,
                        layer=layer,
                        inputs_ref=verdict.plan_id,
                    )
                if res.all_ok:
                    self._update_active_adjustments(res)
            if not verdict.allowed or res is None or not res.all_ok:
                if res is not None and not res.all_ok:
                    is_sd, sd_msg = self.client.is_shutdown()
                    if is_sd:
                        self._handle_shutdown(
                            layer, sd_msg or res.error or "klipper shutdown"
                        )
                        return
                fail_reason = (
                    verdict.failed_reason
                    if not verdict.allowed
                    else (res.error if res is not None else "restore failed")
                )
                self.state["safety_flags"].append(
                    f"resume_restore_failed_at_layer_{layer}"
                )
                self._flag_human(
                    layer,
                    Decision(
                        next="human",
                        reason_code="safety_flag",
                        reason=f"post-resume adjustment restore failed: {fail_reason}",
                    ),
                    self.state["vision"].get(layer),
                    self.state["captures"].get(layer),
                )

        if excess_commands or z_excess:
            self.state["safety_flags"].append(
                f"resume_restore_incomplete_at_layer_{layer}"
            )
            self._flag_human(
                layer,
                Decision(
                    next="human",
                    reason_code="safety_flag",
                    reason=(
                        "post-resume adjustment restore exceeded single-cycle "
                        "envelope bounds"
                    ),
                ),
                self.state["vision"].get(layer),
                self.state["captures"].get(layer),
            )

    def _flag_human(
        self,
        layer: int,
        decision: Decision,
        vision: VisionResult | None,
        bundle: CaptureBundle | None,
    ) -> None:
        bundle = bundle or self.state["captures"].get(layer)
        images: tuple[str, ...] = ()
        if bundle is not None:
            top = bundle.images.get("top", {})
            if top.get("path"):
                images = (str(top["path"]),)
        flag = HumanFlag(
            layer=layer,
            images=images,
            vision_observation=vision.summary if vision else "",
            reason=_HUMAN_REASON.get(decision.reason_code, "uncertain"),
            printer_state=self._safe_state_dict(),
        )
        self.state["human_flags"].append(flag)
        self.audit.write(
            stage="supervisor",
            event="human_flagged",
            payload=flag.to_dict(),
            layer=layer,
        )

    def summary(self) -> dict[str, Any]:
        frames_recorded = any(
            bundle.images.get("top", {}).get("status") == "present"
            for bundle in self.state["captures"].values()
        )
        return {
            "run_id": self.run_id,
            "mode": self.config.mode,
            "software_loop": self.config.mode == "software_loop" and bool(self.config.software_loop),
            "no_printer": self.config.mode in ("mock", "software_loop"),
            "transport": "mock" if self.config.mode in ("mock", "software_loop") else "http",
            "vision_source": getattr(self.vision, "source", None),
            "vision_model": getattr(self.vision, "model", None),
            "planner_source": getattr(
                self.planner,
                "source",
                "scripted" if isinstance(self.planner, CannedPlanner) else None,
            ),
            "planner_model": getattr(
                self.planner,
                "model",
                "canned" if isinstance(self.planner, CannedPlanner) else None,
            ),
            "frames_recorded": frames_recorded,
            "layers_inspected": sorted(self.state["captures"]),
            "plans_proposed": len(self.state["validations"]),
            "plans_allowed": sum(1 for v in self.state["validations"] if v.allowed),
            "plans_refused": sum(1 for v in self.state["validations"] if not v.allowed),
            "guard_blocks": sum(
                1 for g in self.state["guards"].values() if not g.allowed
            ),
            "commands_sent": sum(len(e.sent) for e in self.state["executions"]),
            "verifies": [v.verdict for v in self.state["verifies"]],
            "human_flags": len(self.state["human_flags"]),
            "safety_flags": list(self.state["safety_flags"]),
            "capture_failures": list(self.state.get("capture_failures", [])),
            "klipper_shutdown": bool(self.state.get("klipper_shutdown")),
            "halted_reason": self.state.get("halted_reason"),
            "audit_path": str(self.audit.path),
        }

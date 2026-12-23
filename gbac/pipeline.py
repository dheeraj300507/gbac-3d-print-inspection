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

from contextlib import contextmanager
import logging
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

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
from .gate import ROUTE_ESCALATE, GateVerdict, evaluate
from .ground_truth import generate_ground_truth_for_run
from .guard import MeasurementGuard, ScriptedGuard
from .history import RepairHistoryStore
from .info import build_context
from .llm import LLMError
from .moonraker import HttpTransport, MoonrakerClient, MoonrakerError, PrinterState
from .mock_transport import MockTransport
from .planner import CannedPlanner, FixPlan, HttpPlanner
from .printer_client import PrinterClient
from .print_job import PrintJob
from .safety import safe_heaters_off
from .serial_transport import SerialPrinterClient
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
    "printer_unreachable": "uncertain",
    "printer_auth_error": "uncertain",
    "printer_http_error": "uncertain",
    "readback_failed": "fix_failed_twice",
}


def _classify_moonraker_error(
    exc: MoonrakerError, *, readback: bool = False
) -> str:
    kind = getattr(exc, "kind", None)
    if readback or kind == "readback_failed":
        return "readback_failed"
    status_code = getattr(exc, "status_code", None)
    if kind == "auth_error" or status_code in (401, 403):
        return "printer_auth_error"
    msg = str(exc)
    if "returned 401" in msg or "returned 403" in msg:
        return "printer_auth_error"
    if kind == "unreachable":
        return "printer_unreachable"
    return "printer_http_error"

logger = logging.getLogger(__name__)


def new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"run_{stamp}_{secrets.token_hex(3)}"


class Pipeline:
    def __init__(
        self,
        config: RunConfig,
        *,
        client: PrinterClient,
        capture: CaptureNode,
        vision: Any,
        planner: Any,
        verifier: Any,
        audit: AuditLog,
        envelope: Envelope,
        run_id: str,
        history: RepairHistoryStore | None = None,
        guard: Any = None,
        print_job: PrintJob | None = None,
        correction_window: Callable[[], Any] | None = None,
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
        self.print_job = print_job
        self._correction_window = correction_window
        self.history = history or RepairHistoryStore(
            config.history_path or (Path(config.runs_dir) / "repair_history.db")
        )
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
            "pending_rollback": None,
            "safety_flags": [],
            "counters": {
                "retries": {"vision": 0, "capture": 0, "planner": 0, "validator": 0},
                "attempts": {},
                "replans_used": 0,
            },
        }
        self._resumed_episodes: dict[int, int] = {}
        self._flagged_transport_errors: set[int] = set()
        self._serial_heaters_handled = False

    def preflight(self) -> None:
        """Run printer preflight checks and emit human_flagged on transport failure."""
        if self.config.mode in ("mock", "software_loop"):
            return
        try:
            if hasattr(self.client, "assert_ready") and hasattr(
                self.client, "assert_objects"
            ):
                self.client.assert_ready()
                self.client.assert_objects()
            else:
                if hasattr(self.client, "open"):
                    self.client.open()
                if hasattr(self.client, "keepalive"):
                    self.client.keepalive()
                else:
                    self.client.info()
        except MoonrakerError as exc:
            self._flag_transport_failure(exc, layer=0, stage="capture")
            raise

    def _flag_transport_failure(
        self,
        exc: MoonrakerError,
        *,
        layer: int,
        stage: str,
        readback: bool = False,
    ) -> None:
        del stage
        exc_id = id(exc)
        if exc_id in self._flagged_transport_errors:
            return
        self._flagged_transport_errors.add(exc_id)
        reason_code = _classify_moonraker_error(exc, readback=readback)
        self.state["safety_flags"].append(f"{reason_code}_at_layer_{layer}")
        decision = Decision(
            next="human",
            reason_code=reason_code,
            reason=f"printer transport failed ({reason_code}): {exc}",
        )
        self._record_decision(decision, layer)
        self._flag_human(layer, decision, self.state["vision"].get(layer), None)

    # -- wiring -------------------------------------------------------------

    @classmethod
    def build(cls, config: RunConfig, *, run_id: str | None = None) -> "Pipeline":
        run_id = run_id or new_run_id()
        if config.mode == "software_loop" and not config.software_loop:
            raise ConfigError(
                "software_loop mode requires explicit software_loop=True (--software-loop)"
            )
        printer_backend = config.resolved_printer
        client: PrinterClient
        print_job: PrintJob | None = None
        if printer_backend == "mock":
            client = MoonrakerClient(MockTransport())
        elif printer_backend == "serial":
            if not config.serial_port:
                raise ConfigError(
                    "serial printer backend requires GBAC_SERIAL_PORT (serial_port)"
                )
            client = SerialPrinterClient(
                port=config.serial_port,
                baudrate=config.serial_baud,
                timeout_s=config.endpoint.timeout_s,
                boot_drain_s=config.serial_boot_drain_s,
                park_x=config.park_x,
                park_y=config.park_y,
                park_z=config.park_z,
                park_retract_mm=config.park_retract_mm,
                park_standby_c=config.park_standby_c,
            )
            print_job = PrintJob(client, config)
        else:
            client = MoonrakerClient(
                HttpTransport(config.endpoint.url, config.endpoint.timeout_s)
            )
        if config.camera.top_url:
            frame_source: Any = HttpFrameSource(config.camera.top_url)
        elif config.gcode_path is not None:
            raster = RasterFrameSource(config.gcode_path, client=client)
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
            planner: Any = CannedPlanner(
                fixtures / "canned_plan.json", source="canned"
            )
            logger.warning(
                "MOCK MODE: planner is CANNED (CannedPlanner reading %s) and "
                "vision is scripted; NOT real models (source='canned').",
                fixtures / "canned_plan.json",
            )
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
            elif config.mode in ("dryrun", "live"):
                raise ConfigError(
                    f"{config.mode} mode requires PLANNER_BASE_URL (or LLM_BASE_URL); "
                    "refusing to fall back to CannedPlanner"
                )
            else:
                planner = CannedPlanner(fixtures / "canned_plan.json")
                logger.warning(
                    "SOFTWARE LOOP: PLANNER_BASE_URL is unset, using CannedPlanner (%s).",
                    fixtures / "canned_plan.json",
                )
        if config.is_provisional_tolerance:
            logger.warning(
                "VERIFY_TOLERANCE is using the provisional 3-step mapping; "
                "re-calibrate before trusting real camera frames with noise or "
                "after changing SUPERSAMPLE_FACTOR, px_per_mm, or bbox rules."
            )
        if config.is_provisional_guard_threshold:
            logger.warning(
                "GUARD_THRESHOLD=%s is provisional: tested on renders only, not "
                "camera frames, and the rasterizer draws at 10 px/mm, so it "
                "says nothing at all about a real camera.",
                config.guard_threshold,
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
        envelope = Envelope.load(config.envelope_path, backend=printer_backend)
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
            print_job=print_job,
        )

    # -- one cycle ----------------------------------------------------------

    def inspect(self, layer: int) -> dict[str, Any]:
        try:
            return self._inspect_impl(layer)
        except MoonrakerError as exc:
            self._flag_transport_failure(
                exc,
                layer=layer,
                stage="supervisor",
                readback=getattr(exc, "kind", None) == "readback_failed",
            )
            raise

    @contextmanager
    def _correction_ctx(self, layer: int, *, reason: str) -> Iterator[dict[str, bool]]:
        ctl = {"resume": True}
        if self._correction_window is not None:
            with self._correction_window():
                yield ctl
            return
        if self.config.mode == "dryrun":
            yield ctl
            return
        self._pause(layer, reason=reason)
        yield ctl
        if ctl["resume"]:
            self._resume(layer, reason="fix queued")

    def _no_frame_vision(self, layer: int) -> VisionResult:
        return VisionResult(
            layer=layer,
            report={"assessable": False},
            parse_ok=False,
            parse_error="capture_abandoned: no frame recorded",
            model=getattr(self.vision, "model", "unknown"),
            prompt_hash="sha256:no_frame",
            latency_ms=0,
            images_ref=f"state.captures[{layer}]",
            failure_reason="vision_no_frame",
            source=getattr(self.vision, "source", "none"),
            status="vision_failed",
            error="capture_abandoned",
        )

    def _escalate_retake_while_printing(
        self, layer: int, gate: GateVerdict
    ) -> GateVerdict:
        orig_reason = gate.reason
        if orig_reason == "low_confidence_retake":
            new_reason = "low_confidence_escalate"
            defect_cls = gate.defect_class
        elif orig_reason == "unassessable_retake":
            new_reason = "unassessable_escalate"
            defect_cls = None
        else:
            new_reason = "parse_failed"
            defect_cls = None
        self.audit.write(
            stage="gate",
            event="retake_skipped",
            payload={
                "layer": layer,
                "original_route": gate.route,
                "original_reason": orig_reason,
                "escalated_reason": new_reason,
                "note": "retake is not possible while printing",
            },
            layer=layer,
            inputs_ref=gate.vision_ref,
        )
        return GateVerdict(
            layer=gate.layer,
            route=ROUTE_ESCALATE,
            defect_class=defect_cls,
            severity=gate.severity,
            confidence=gate.confidence,
            region=gate.region,
            fixable=False,
            tests=dict(gate.tests),
            reason=new_reason,
            vision_ref=gate.vision_ref,
        )

    def _analyse_after_capture(
        self,
        layer: int,
        bundle: CaptureBundle | None,
        *,
        allow_retake: bool,
    ) -> dict[str, Any]:
        if bundle is None:
            vision = self._no_frame_vision(layer)
        else:
            vision = self._analyse_vision(bundle, layer)
        self._record_vision(vision)

        gate = evaluate(
            vision,
            envelope=self.envelope,
            retake_count=0,
            pending_rollback=self.state["pending_rollback"] is not None,
        )
        if gate.route == "retake":
            if allow_retake:
                self.state["counters"]["retries"]["capture"] += 1
                self._pause(layer, reason="vision_retake")
                bundle = self._capture(layer, attempt=2)
                self._resume(layer, reason="inspection frame captured")
                if bundle is None:
                    vision = self._no_frame_vision(layer)
                else:
                    vision = self._analyse_vision(bundle, layer)
                self._record_vision(vision)
                gate = evaluate(
                    vision,
                    envelope=self.envelope,
                    retake_count=1,
                    pending_rollback=self.state["pending_rollback"] is not None,
                )
            else:
                gate = self._escalate_retake_while_printing(layer, gate)

        self.state["gates"][layer] = gate
        self.audit.write(
            stage="gate",
            event="gate_verdict",
            payload=gate.to_dict(),
            layer=layer,
            inputs_ref=gate.vision_ref,
        )

        if (
            bundle is not None
            and gate.reason == "clean_resume"
            and self.state["reference_capture"] is None
        ):
            self.state["reference_capture"] = bundle

        if bundle is None:
            self.audit.write(
                stage="verifier",
                event="verify_skipped",
                payload={"layer": layer, "reason": "no_frame"},
                layer=layer,
            )
        else:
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
            return {"layer": layer, "gate": gate.to_dict()}
        if decision.next == "planner":
            self._plan_and_apply(layer, gate)
        else:
            self._flag_human(layer, decision, vision, bundle)
        return {"layer": layer, "gate": gate.to_dict()}

    def _inspect_impl(self, layer: int) -> dict[str, Any]:
        bundle = self._capture(layer, attempt=1)
        # The frame is in hand, so the pause is over. Model calls run while the
        # next layer prints.
        self._resume(layer, reason="inspection frame captured")
        return self._analyse_after_capture(layer, bundle, allow_retake=True)

    def run(self, max_layer: int | None = None) -> dict[str, Any]:
        self._serial_heaters_handled = False
        try:
            if self.config.resolved_printer == "serial":
                return self._run_serial(max_layer=max_layer)
            total = self.config.job.total_layers
            last = max_layer if max_layer is not None else total
            layer = self.config.inspect_every_layers
            while layer <= last:
                self.inspect(layer)
                layer += self.config.inspect_every_layers
            summary = self.summary()
            self.audit.write(stage="supervisor", event="run_finished", payload=summary)
            self._maybe_generate_ground_truth()
            return summary
        except BaseException as exc:  # noqa: BLE001
            if not self._serial_heaters_handled:
                safe_heaters_off(
                    self.client,
                    self.config.mode,
                    f"pipeline_abort:{type(exc).__name__}",
                    self.audit,
                )
            raise

    def _maybe_generate_ground_truth(self) -> None:
        if self.config.gcode_path is None:
            return
        gcode_path = Path(self.config.gcode_path)
        if not gcode_path.is_file() or not self.audit.path.is_file():
            return
        try:
            generate_ground_truth_for_run(self.audit.path.parent, gcode_path)
        except ValueError as exc:
            logger.debug("Skipping ground_truth.json generation: %s", exc)

    def _run_serial(self, *, max_layer: int | None = None) -> dict[str, Any]:
        if self.config.gcode_path is None:
            raise ConfigError("serial backend requires GCODE_FILE (config.gcode_path)")
        runner = self.print_job or PrintJob(self.client, self.config, audit=self.audit)
        if runner.audit is None:
            runner.audit = self.audit

        def _capture_only(layer: int) -> CaptureBundle | None:
            try:
                return self._capture(layer, attempt=1)
            except MoonrakerError as exc:
                self._flag_transport_failure(
                    exc,
                    layer=layer,
                    stage="capture",
                    readback=getattr(exc, "kind", None) == "readback_failed",
                )
                raise

        def _analyze_off_thread(
            layer: int, bundle: CaptureBundle | None
        ) -> dict[str, Any]:
            before_execs = len(self.state["executions"])
            try:
                inspect_result = self._analyse_after_capture(
                    layer, bundle, allow_retake=False
                )
            except MoonrakerError as exc:
                self._flag_transport_failure(
                    exc,
                    layer=layer,
                    stage="supervisor",
                    readback=getattr(exc, "kind", None) == "readback_failed",
                )
                raise
            new_execs = self.state["executions"][before_execs:]
            dispatched = any(
                not getattr(ex, "withheld", True) and getattr(ex, "all_ok", False)
                for ex in new_execs
            )
            latest_decision = (
                self.state["decisions"][-1] if self.state["decisions"] else None
            )
            decision_is_human = (
                latest_decision is not None and latest_decision.next == "human"
            )
            has_safety_or_rollback = bool(self.state["safety_flags"]) or (
                self.state["pending_rollback"] is not None
            )
            return {
                "inspect": inspect_result,
                "correction_dispatched": dispatched,
                "decision": (
                    latest_decision.to_dict() if latest_decision is not None else None
                ),
                "safety_flags": list(self.state["safety_flags"]),
                "pending_rollback": self.state["pending_rollback"] is not None,
                "stop_streaming": decision_is_human and has_safety_or_rollback,
            }

        prev_cw = self._correction_window
        self._correction_window = runner.correction_window
        try:
            stream_result = runner.run(
                self.config.gcode_path,
                capture_callback=_capture_only,
                analyze_callback=_analyze_off_thread,
                max_layer=max_layer,
            )
        except BaseException:
            self._serial_heaters_handled = True
            raise
        finally:
            self._correction_window = prev_cw

        if stream_result.stopped:
            self._serial_heaters_handled = True

        self.state["stream"] = stream_result.to_dict()
        summary = self.summary()
        summary["stream"] = stream_result.to_dict()
        self.audit.write(stage="supervisor", event="run_finished", payload=summary)
        self._maybe_generate_ground_truth()
        return summary

    # -- planning -----------------------------------------------------------

    def _plan_and_apply(self, layer: int, gate: GateVerdict) -> None:
        context = build_context(
            run_id=self.run_id,
            layer=layer,
            gate=gate,
            state=self.client.state(),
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
        verdict = self._validate(plan, forbidden_commands=forbidden)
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
            verdict = self._validate(plan, forbidden_commands=forbidden)
            decision = decide_after_validation(
                verdict, replans_used=self.state["counters"]["replans_used"]
            )

        if decision.next != "executor":
            self._record_decision(decision, layer)
            self._flag_human(layer, decision, self.state["vision"].get(layer), None)
            return

        try:
            with self._correction_ctx(layer, reason="applying fix") as resume_state:
                before = self.client.state()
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
                    resume_state["resume"] = False
        except MoonrakerError as exc:
            partial = getattr(exc, "execution_result", None)
            if partial is not None:
                self.state["executions"].append(partial)
                for event in partial.audit_events:
                    self.audit.write(
                        stage="executor",
                        event=event["event"],
                        payload=event,
                        layer=layer,
                        inputs_ref=verdict.plan_id,
                    )
            self._flag_transport_failure(
                exc,
                layer=layer,
                stage="executor",
                readback=getattr(exc, "kind", None) == "readback_failed",
            )
            raise
        if not result.all_ok:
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
            after_layer=layer,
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
            return "resumed"

        # worse, no_change or inconclusive: put the lever back before anything else
        command = inverse_command(
            str(fix["commands"][0]), self._state_from(fix["before_state"])
        )
        if command is not None:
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
                    hotend_target_c=self.client.state().hotend_target,
                    z_offset_total_mm=self.client.state().z_offset_mm,
                ),
                self.envelope,
                replans_used=0,
            )
            self.state["validations"].append(rollback_verdict)
            if rollback_verdict.allowed:
                with self._correction_ctx(layer, reason="rollback_fix"):
                    result: ExecutionResult = self.executor.execute(
                        rollback_verdict, layer
                    )
                self.state["executions"].append(result)
                verdict = verdict.with_rollback(command, None)
                self.audit.write(
                    stage="verifier",
                    event="fix_rolled_back",
                    payload={"plan_id": fix["plan_id"], "command": command},
                    layer=layer,
                    inputs_ref=fix["plan_id"],
                )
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
                "homing_origin": [
                    0.0,
                    0.0,
                    snapshot["z_offset_mm"]
                    if snapshot.get("z_offset_mm") is not None
                    else 0.0,
                ],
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
            if not exchange.get("call_id"):
                cid = exchange.get("response_id") or f"call_{secrets.token_hex(8)}"
                exchange["response_id"] = cid
                exchange["call_id"] = cid
            self.audit.write(
                stage=stage,
                event="llm_exchange",
                payload=exchange,
                layer=layer,
                model=model_name,
            )

    def _extract_last_call_id(self, node: Any) -> str | None:
        client = getattr(node, "client", None)
        exchanges = getattr(client, "exchanges", None)
        if isinstance(exchanges, list) and exchanges:
            last_ex = exchanges[-1]
            if isinstance(last_ex, dict):
                raw_id = last_ex.get("call_id") or last_ex.get("response_id")
                if raw_id:
                    return str(raw_id)
        if getattr(node, "source", None) == "remote":
            return f"call_{secrets.token_hex(8)}"
        return None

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
                call_id=self._extract_last_call_id(self.vision),
            )
        finally:
            self._record_llm_exchanges(self.vision, stage="vision", layer=layer)

    def _capture(self, layer: int, attempt: int) -> CaptureBundle | None:
        retries = max(0, int(self.config.capture_retries))
        base_delay = max(0.0, float(self.config.capture_retry_delay_s))
        total_tries = 1 + retries
        source_kind = (
            self.capture.frame_source.describe()
            if hasattr(self.capture, "frame_source")
            else "unknown"
        )
        last_exc: Exception | None = None

        for try_idx in range(total_tries):
            try:
                bundle = self.capture.capture(layer, attempt)
            except MoonrakerError as exc:
                self._flag_transport_failure(exc, layer=layer, stage="capture")
                raise
            except (FrameMissing, OSError) as exc:
                last_exc = exc
                self.audit.write(
                    stage="capture",
                    event="capture_failed",
                    payload={
                        "layer": layer,
                        "attempt": try_idx + 1,
                        "source": source_kind,
                        "error": str(exc),
                    },
                    layer=layer,
                )
                if try_idx < retries and base_delay > 0.0:
                    time.sleep(base_delay * (2**try_idx))
            else:
                self.state["captures"][layer] = bundle
                self.audit.write(
                    stage="capture",
                    event="layer_captured",
                    payload=bundle.to_dict(),
                    layer=layer,
                )
                return bundle

        self.audit.write(
            stage="capture",
            event="capture_abandoned",
            payload={
                "layer": layer,
                "attempts": total_tries,
                "source": source_kind,
                "error": str(last_exc) if last_exc is not None else "unknown",
            },
            layer=layer,
        )
        try:
            printer_state = self.client.state().to_dict()
        except MoonrakerError as exc:
            self._flag_transport_failure(exc, layer=layer, stage="capture")
            raise
        missing_bundle = CaptureBundle(
            run_id=self.run_id,
            layer=layer,
            captured_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            mode=self.config.mode,
            images={
                "top": {
                    "path": None,
                    "sha256": None,
                    "bytes": 0,
                    "status": "missing",
                    "source": source_kind,
                },
                "front": {
                    "path": None,
                    "sha256": None,
                    "bytes": 0,
                    "status": "not_configured",
                },
            },
            state=printer_state,
            capture_attempt=attempt,
            head_parked_ack=None,
            settle_ms=self.config.camera.settle_ms,
            top_bytes=b"",
        )
        self.state["captures"][layer] = missing_bundle
        return None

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

    def _pause(self, layer: int, *, reason: str) -> bool:
        if self.config.mode == "dryrun":
            sent = False
        elif hasattr(self.client, "pause"):
            self.client.pause()
            sent = True
        else:
            sent = False
        self.audit.write(
            stage="supervisor",
            event="print_paused",
            payload={"reason": reason, "sent": sent},
            layer=layer,
        )
        return sent

    def _resume(self, layer: int, *, reason: str) -> None:
        sent = self.executor.resume()
        episode = self._resumed_episodes.get(layer, 0) + 1
        self._resumed_episodes[layer] = episode
        self.audit.write(
            stage="supervisor",
            event="print_resumed",
            payload={"reason": reason, "sent": sent, "episode": episode},
            layer=layer,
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
        try:
            printer_state = self.client.state().to_dict()
        except MoonrakerError as state_exc:
            latest = bundle
            if latest is None and self.state["captures"]:
                latest = self.state["captures"][max(self.state["captures"])]
            printer_state = (
                dict(latest.state)
                if latest is not None and latest.state
                else {"error": str(state_exc)}
            )
        flag = HumanFlag(
            layer=layer,
            images=images,
            vision_observation=vision.summary if vision else "",
            reason=_HUMAN_REASON.get(decision.reason_code, "uncertain"),
            reason_code=decision.reason_code,
            printer_state=printer_state,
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
        planner_url_set = bool(
            self.config.planner.base_url or self.config.llm_base_url
        )
        run_source = (
            "canned"
            if self.config.mode == "mock"
            else (
                "remote"
                if (
                    getattr(self.vision, "source", None) == "remote"
                    and getattr(self.planner, "source", None) == "remote"
                )
                else self.config.mode
            )
        )
        return {
            "run_id": self.run_id,
            "mode": self.config.mode,
            "run_source": run_source,
            "software_loop": self.config.mode == "software_loop" and bool(self.config.software_loop),
            "no_printer": self.config.mode in ("mock", "software_loop"),
            "transport": (
                "serial"
                if self.config.resolved_printer == "serial"
                else (
                    "mock"
                    if self.config.mode in ("mock", "software_loop")
                    else "http"
                )
            ),
            "vision_source": getattr(self.vision, "source", None),
            "vision_model": getattr(self.vision, "model", None),
            "planner_source": getattr(
                self.planner,
                "source",
                (
                    ("canned" if self.config.mode == "mock" else "scripted")
                    if isinstance(self.planner, CannedPlanner)
                    else None
                ),
            ),
            "planner_model": getattr(
                self.planner,
                "model",
                "canned" if isinstance(self.planner, CannedPlanner) else None,
            ),
            "planner_url_configured": planner_url_set,
            "guard_threshold": self.config.guard_threshold,
            "guard_source": (
                "scripted_mock_guard"
                if isinstance(self.guard, ScriptedGuard)
                else "measurement_guard"
            ),
            "envelope_version": self.envelope.version,
            "verifier_tolerance_provisional": self.config.is_provisional_tolerance,
            "frames_recorded": frames_recorded,
            "layers_inspected": sorted(self.state["captures"]),
            "plans_proposed": len(self.state["validations"]),
            "plans_allowed": sum(1 for v in self.state["validations"] if v.allowed),
            "plans_refused": sum(1 for v in self.state["validations"] if not v.allowed),
            "guard_blocks": sum(
                1 for g in self.state["guards"].values() if not g.allowed
            ),
            "commands_sent": sum(
                1 for e in self.state["executions"] for item in e.sent if item.get("ok")
            ),
            "verifies": [v.verdict for v in self.state["verifies"]],
            "human_flags": len(self.state["human_flags"]),
            "safety_flags": list(self.state["safety_flags"]),
            "audit_path": str(self.audit.path),
        }

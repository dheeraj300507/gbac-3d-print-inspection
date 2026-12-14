"""Acceptance and regression tests for Milestone 3 (Issue 3): mid-run Klipper shutdown handling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gbac import cli
from gbac.audit import AuditLog
from gbac.capture import CaptureNode, NoFrameSource
from gbac.config import Job, RunConfig
from gbac.envelope import Envelope
from gbac.executor import Executor
from gbac.guard import ScriptedGuard
from gbac.mock_transport import MockTransport, _default_status
from gbac.moonraker import MoonrakerClient, MoonrakerError
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.validator import ValidatorState, validate_commands
from gbac.verifier import ScriptedVerifier
from gbac.vision import ScriptedVision

ROOT = Path(__file__).resolve().parents[1]


class ShutdownTransport(MockTransport):
    """MockTransport with configurable Klipper info/query/post shutdown injection."""

    def __init__(self) -> None:
        super().__init__(_default_status())
        self.info_payload: dict[str, Any] = {"state": "ready", "state_message": "Printer is ready"}
        self.info_error: str | None = None
        self.query_error: str | None = None
        self.gcode_error: str | None = None
        self.resume_error: str | None = None
        self.pause_error: str | None = None
        self.on_query = None
        self.on_post = None

    def trigger_shutdown(self, msg: str = "MCU 'mcu' shutdown: Timer too close") -> None:
        self.info_payload = {"state": "shutdown", "state_message": msg}
        self.status["print_stats"]["state"] = "shutdown"

    def get(self, path: str) -> dict[str, Any]:
        if path.startswith("/printer/info"):
            if self.info_error is not None:
                raise MoonrakerError(self.info_error)
            return dict(self.info_payload)
        if path.startswith("/printer/objects/query"):
            if self.on_query is not None:
                self.on_query(self)
            if self.query_error is not None:
                raise MoonrakerError(self.query_error)
        return super().get(path)

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.on_post is not None:
            self.on_post(path, body, self)
        if path.startswith("/printer/gcode/script") and self.gcode_error is not None:
            raise MoonrakerError(self.gcode_error)
        if path.startswith("/printer/print/resume") and self.resume_error is not None:
            raise MoonrakerError(self.resume_error)
        if path.startswith("/printer/print/pause") and self.pause_error is not None:
            raise MoonrakerError(self.pause_error)
        return super().post(path, body)


def _make_pipeline(
    tmp_path: Path,
    *,
    mode: str,
    transport: ShutdownTransport,
    run_id: str,
    verifier: Any = None,
    sleep_fn=None,
) -> Pipeline:
    cfg = RunConfig(
        mode=mode,
        job=Job.load(ROOT / "configs" / "job.example.json"),
        frames_dir=tmp_path / "frames",
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
        poll_interval_s=0.01,
    )
    client = MoonrakerClient(transport)
    capture = CaptureNode(
        client,
        NoFrameSource(),
        runs_dir=cfg.runs_dir,
        run_id=run_id,
        mode=cfg.mode,
        settle_ms=0,
        part_bounds_mm=cfg.job.part_bounds_mm,
        sleep_fn=lambda _: None,
    )
    audit = AuditLog(cfg.runs_dir / run_id / "audit.jsonl", run_id, cfg.mode)
    fixtures = ROOT / "fixtures"
    return Pipeline(
        cfg,
        client=client,
        capture=capture,
        vision=ScriptedVision(fixtures / "canned_vision.json"),
        planner=CannedPlanner(fixtures / "canned_plan.json"),
        verifier=verifier or ScriptedVerifier("better"),
        guard=ScriptedGuard(),
        audit=audit,
        envelope=Envelope.load(cfg.envelope_path),
        run_id=run_id,
        sleep_fn=sleep_fn or (lambda _: None),
    )


# -- 1. MoonrakerClient.is_shutdown() ---------------------------------------


def test_moonraker_client_is_shutdown_cases() -> None:
    t = ShutdownTransport()
    client = MoonrakerClient(t)

    assert client.is_shutdown() == (False, None)

    t.info_payload = {"state": "shutdown", "state_message": "MCU 'mcu' shutdown: Timer too close"}
    is_sd, msg = client.is_shutdown()
    assert is_sd is True
    assert "Timer too close" in str(msg)

    t.info_payload = {"state": "error", "state_message": "Klipper error state"}
    is_sd, msg = client.is_shutdown()
    assert is_sd is True
    assert "Klipper error state" in str(msg)

    t.info_error = "GET /printer/info failed: connection refused"
    is_sd, msg = client.is_shutdown()
    assert is_sd is True
    assert "connection refused" in str(msg)


# -- 2. Executor.execute() readback guard -----------------------------------


@pytest.mark.parametrize("mode", ["dryrun", "live", "mock"])
def test_executor_execute_readback_guard_never_raises_on_moonraker_error(
    tmp_path: Path, envelope: Envelope, mode: str
) -> None:
    verdict = validate_commands(
        plan_id="plan_0015",
        layer=15,
        commands=["M221 S105"],
        state=ValidatorState(hotend_target_c=205.0, z_offset_total_mm=0.0),
        envelope=envelope,
    )
    assert verdict.allowed is True

    t = ShutdownTransport()
    # In dryrun, gcode_script is not called; readback state() fails with MoonrakerError.
    # In live/mock, gcode_script succeeds and readback state() fails with MoonrakerError.
    t.query_error = "502 Bad Gateway: klippy shutdown"
    executor = Executor(MoonrakerClient(t), mode=mode, runs_dir=tmp_path / "runs", run_id=f"run_{mode}")

    result = executor.execute(verdict, layer=15)
    assert result.all_ok is False
    assert result.readback == {"error": "502 Bad Gateway: klippy shutdown"}
    assert result.error == "502 Bad Gateway: klippy shutdown"


def test_executor_execute_preserves_gcode_error_when_readback_also_fails(
    tmp_path: Path, envelope: Envelope
) -> None:
    verdict = validate_commands(
        plan_id="plan_0015",
        layer=15,
        commands=["M221 S105"],
        state=ValidatorState(hotend_target_c=205.0, z_offset_total_mm=0.0),
        envelope=envelope,
    )
    t = ShutdownTransport()
    t.gcode_error = "gcode failed: MCU shutdown"
    t.query_error = "readback failed: MCU shutdown"
    executor = Executor(MoonrakerClient(t), mode="live", runs_dir=tmp_path / "runs", run_id="run_both_err")

    result = executor.execute(verdict, layer=15)
    assert result.all_ok is False
    assert result.error == "gcode failed: MCU shutdown"
    assert result.readback == {"error": "readback failed: MCU shutdown"}


# -- 3. Polling loop shutdowns (Step A & Step B) ----------------------------


@pytest.mark.parametrize("trigger_mode", ["state_shutdown", "query_error", "standby_with_info_shutdown"])
def test_pipeline_run_step_a_and_step_b_handle_shutdown_cleanly(
    tmp_path: Path, trigger_mode: str
) -> None:
    # Step A shutdown
    t_a = ShutdownTransport()
    if trigger_mode == "state_shutdown":
        t_a.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
    elif trigger_mode == "query_error":
        t_a.query_error = "GET /printer/objects/query failed"
        t_a.info_payload = {"state": "shutdown", "state_message": "Timer too close"}
    else:
        t_a.status["print_stats"]["state"] = "standby"
        t_a.info_payload = {"state": "shutdown", "state_message": "Timer too close"}

    p_a = _make_pipeline(tmp_path, mode="live", transport=t_a, run_id=f"run_step_a_{trigger_mode}")
    sum_a = p_a.run(max_layer=15)
    assert sum_a["klipper_shutdown"] is True
    assert sum_a["halted_reason"]
    assert "klipper_shutdown" in sum_a["safety_flags"]
    assert sum_a["human_flags"] == 1
    records_a = p_a.audit.records()
    assert sum(1 for r in records_a if r["event"] == "print_stopped") == 1
    assert sum(1 for r in records_a if r["event"] == "human_flagged") == 1
    assert records_a[-1]["event"] == "run_finished"

    # Step B shutdown after layer 5 inspected
    t_b = ShutdownTransport()
    t_b.status["print_stats"]["state"] = "printing"
    t_b.status["print_stats"]["info"]["current_layer"] = 5

    def sleep_step_b(_dt: float) -> None:
        if trigger_mode == "state_shutdown":
            t_b.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
        elif trigger_mode == "query_error":
            t_b.query_error = "GET /printer/objects/query failed"
            t_b.info_payload = {"state": "shutdown", "state_message": "Timer too close"}
        else:
            t_b.status["print_stats"]["state"] = "standby"
            t_b.info_payload = {"state": "shutdown", "state_message": "Timer too close"}

    p_b = _make_pipeline(
        tmp_path, mode="live", transport=t_b, run_id=f"run_step_b_{trigger_mode}", sleep_fn=sleep_step_b
    )
    sum_b = p_b.run(max_layer=15)
    assert sum_b["layers_inspected"] == [5]
    assert sum_b["klipper_shutdown"] is True
    assert sum_b["halted_reason"]
    assert sum_b["safety_flags"] == ["klipper_shutdown_at_layer_10"]
    records_b = p_b.audit.records()
    assert sum(1 for r in records_b if r["event"] == "print_stopped") == 1
    assert sum(1 for r in records_b if r["event"] == "human_flagged") == 1
    assert records_b[-1]["event"] == "run_finished"


# -- 4. Inspect / _resume() shutdown and idempotency ------------------------


def test_pipeline_inspect_resume_shutdown_is_idempotent_and_writes_run_finished(
    tmp_path: Path,
) -> None:
    t = ShutdownTransport()
    t.status["print_stats"]["state"] = "printing"
    t.status["print_stats"]["info"]["current_layer"] = 5

    def on_post(path: str, _body: Any, tr: ShutdownTransport) -> None:
        if path.startswith("/printer/print/resume"):
            tr.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
            raise MoonrakerError("POST /printer/print/resume failed: shutdown")

    t.on_post = on_post

    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_resume_sd")
    summary = p.run(max_layer=15)

    # Even if _resume() and finally/run() all see the shutdown, _handle_shutdown must run only once.
    assert summary["layers_inspected"] == [5]
    assert summary["klipper_shutdown"] is True
    assert "Timer too close" in str(summary["halted_reason"])
    assert summary["safety_flags"] == ["klipper_shutdown_at_layer_5"]
    shutdown_flags = [
        f for f in p.state["human_flags"] if "klipper shutdown" in f.vision_observation
    ]
    assert len(shutdown_flags) == 1
    records = p.audit.records()
    assert sum(1 for r in records if r["event"] == "print_stopped") == 1
    assert (
        sum(
            1
            for r in records
            if r["event"] == "human_flagged"
            and "klipper shutdown" in r["payload"].get("vision_observation", "")
        )
        == 1
    )
    assert records[-1]["event"] == "run_finished"

    # Calling _handle_shutdown directly again remains a no-op.
    prev_human_count = len(p.state["human_flags"])
    p._handle_shutdown(5, "duplicate call")
    assert len(p.state["safety_flags"]) == 1
    assert len(p.state["human_flags"]) == prev_human_count


# -- 5. _plan_and_apply() shutdown on final target layer --------------------


@pytest.mark.parametrize("mode", ["dryrun", "live"])
def test_plan_and_apply_shutdown_on_final_layer_sets_klipper_shutdown_and_finishes(
    tmp_path: Path, mode: str
) -> None:
    t = ShutdownTransport()
    t.status["print_stats"]["state"] = "printing"
    t.status["print_stats"]["info"]["current_layer"] = 5
    inspected: list[int] = []

    def advance_sleep(_dt: float) -> None:
        if inspected == [5]:
            t.status["print_stats"]["info"]["current_layer"] = 10
        elif inspected == [5, 10]:
            t.status["print_stats"]["info"]["current_layer"] = 15

    # Inject shutdown right when Executor.execute() runs at layer 15 (the final layer!).
    # CannedPlanner proposes M221 S105 at layer 15.
    proposed_path = tmp_path / "runs" / f"run_plan_sd_{mode}" / "proposed.jsonl"
    seen_layer_15 = {"active": False}

    def on_post(path: str, _body: Any, tr: ShutdownTransport) -> None:
        if mode == "live" and path.startswith("/printer/gcode/script"):
            tr.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
            tr.query_error = "readback failed: Timer too close"
            raise MoonrakerError("Timer too close")

    t.on_post = on_post

    p = _make_pipeline(
        tmp_path,
        mode=mode,
        transport=t,
        run_id=f"run_plan_sd_{mode}",
        sleep_fn=advance_sleep,
    )
    orig_inspect = p.inspect

    def wrapped_inspect(layer: int) -> dict[str, Any]:
        inspected.append(layer)
        if layer == 15:
            seen_layer_15["active"] = True
        return orig_inspect(layer)

    p.inspect = wrapped_inspect  # type: ignore[method-assign]

    if mode == "dryrun":
        orig_execute = p.executor.execute

        def dryrun_shutdown_execute(verdict, layer: int):
            if layer == 15:
                t.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
                t.query_error = "readback failed: Timer too close"
            return orig_execute(verdict, layer)

        p.executor.execute = dryrun_shutdown_execute  # type: ignore[method-assign]

    summary = p.run(max_layer=15)
    assert seen_layer_15["active"] is True
    assert summary["layers_inspected"] == [5, 10, 15]
    assert summary["klipper_shutdown"] is True
    assert "klipper_shutdown_at_layer_15" in summary["safety_flags"]
    assert "Timer too close" in str(summary["halted_reason"])
    assert summary["human_flags"] == 1
    records = p.audit.records()
    assert sum(1 for r in records if r["event"] == "print_stopped") == 1
    assert records[-1]["event"] == "run_finished"
    if mode == "dryrun":
        assert proposed_path.exists()


# -- 6. _verify_if_due() rollback failure under shutdown --------------------


def test_verify_if_due_rollback_failure_under_shutdown_does_not_audit_fix_rolled_back(
    tmp_path: Path,
) -> None:
    t = ShutdownTransport()
    t.status["print_stats"]["state"] = "printing"
    t.status["print_stats"]["info"]["current_layer"] = 5
    inspected: list[int] = []

    def advance_sleep(_dt: float) -> None:
        if inspected == [5]:
            t.status["print_stats"]["info"]["current_layer"] = 10
        elif inspected == [5, 10]:
            t.status["print_stats"]["info"]["current_layer"] = 15
        elif inspected == [5, 10, 15]:
            t.status["print_stats"]["info"]["current_layer"] = 20

    def on_post(path: str, body: dict[str, Any] | None, tr: ShutdownTransport) -> None:
        # Let layer 15 fix (M221 S105) succeed, then fail rollback (M221 S100) at layer 20 under shutdown.
        if path.startswith("/printer/gcode/script") and body and body.get("script") == "M221 S100":
            tr.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
            tr.query_error = "readback failed: Timer too close"
            raise MoonrakerError("Timer too close")

    t.on_post = on_post

    p = _make_pipeline(
        tmp_path,
        mode="live",
        transport=t,
        run_id="run_rb_sd",
        verifier=ScriptedVerifier({(15, 20): "worse"}),
        sleep_fn=advance_sleep,
    )
    orig_inspect = p.inspect

    def wrapped_inspect(layer: int) -> dict[str, Any]:
        inspected.append(layer)
        return orig_inspect(layer)

    p.inspect = wrapped_inspect  # type: ignore[method-assign]
    summary = p.run(max_layer=20)

    assert summary["layers_inspected"] == [5, 10, 15, 20]
    assert summary["klipper_shutdown"] is True
    assert "klipper_shutdown_at_layer_20" in summary["safety_flags"]
    assert p.state["pending_rollback"] is not None
    assert p.state["active_fix"] is None
    records = p.audit.records()
    assert not any(r["event"] == "fix_rolled_back" for r in records)
    assert sum(1 for r in records if r["event"] == "print_stopped") == 1
    assert records[-1]["event"] == "run_finished"


# -- 7. cli.main() startup assert_ready() still refuses shutdown ------------


def test_cli_main_startup_assert_ready_still_refuses_preexisting_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t = ShutdownTransport()
    t.trigger_shutdown("MCU 'mcu' shutdown: pre-existing fault")
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_startup_sd")
    run_called = {"flag": False}

    def fail_if_called(_max_layer):
        run_called["flag"] = True
        return {}

    p.run = fail_if_called  # type: ignore[method-assign]
    monkeypatch.setattr(Pipeline, "build", classmethod(lambda cls, cfg, run_id=None: p))

    rc = cli.main(["--mode", "live", "--runs-dir", str(tmp_path / "runs")])
    assert rc == 1
    assert run_called["flag"] is False
    assert "not ready; refusing to start" in capsys.readouterr().err


def test_inspect_resume_shutdown_with_due_active_fix_halts_before_verify_or_decision(
    tmp_path: Path,
) -> None:
    t = ShutdownTransport()
    t.status["print_stats"]["state"] = "printing"
    t.status["print_stats"]["info"]["current_layer"] = 20

    def on_post(path: str, _body: Any, tr: ShutdownTransport) -> None:
        if path.startswith("/printer/print/resume"):
            tr.trigger_shutdown("MCU 'mcu' shutdown: Timer too close")
            raise MoonrakerError("POST /printer/print/resume failed: shutdown")

    t.on_post = on_post

    p = _make_pipeline(
        tmp_path,
        mode="live",
        transport=t,
        run_id="run_resume_sd_due_fix",
        verifier=ScriptedVerifier("worse"),
    )
    # Seed an active fix due at layer 20 while inspect_every_layers=20 starts at layer 20.
    p.config = p.config.__class__(
        **{
            **{
                f.name: getattr(p.config, f.name)
                for f in p.config.__dataclass_fields__.values()
            },
            "inspect_every_layers": 20,
        }
    )
    p.state["active_fix"] = {
        "plan_id": "plan_0015",
        "defect_class": "under_extrusion",
        "region": "center",
        "before_layer": 15,
        "fix_layer": 20,
        "commands": ["M221 S105"],
        "validated_commands": ["M221 S105"],
        "before_state": p.client.state().to_dict(),
        "withheld": False,
    }

    summary = p.run(max_layer=20)
    assert summary["klipper_shutdown"] is True
    assert summary["safety_flags"] == ["klipper_shutdown_at_layer_20"]

    events = [r["event"] for r in p.audit.records()]
    assert events.count("print_stopped") == 1
    assert events.count("human_flagged") == 1
    assert events.count("run_finished") == 1
    assert events[-1] == "run_finished"

    stop_idx = events.index("print_stopped")
    after_stop = events[stop_idx + 1 :]
    for forbidden in ("fix_verified", "fix_rolled_back", "supervisor_decision"):
        assert forbidden not in events
        assert forbidden not in after_stop

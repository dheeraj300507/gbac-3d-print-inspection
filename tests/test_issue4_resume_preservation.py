"""Acceptance and regression tests for Milestone 4 (Issue 4): preserve adjustments across Klipper RESUME."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gbac.audit import AuditLog
from gbac.capture import CaptureNode, NoFrameSource
from gbac.config import Job, RunConfig
from gbac.envelope import Envelope
from gbac.guard import ScriptedGuard
from gbac.mock_transport import MockTransport, _default_status
from gbac.moonraker import MoonrakerClient, MoonrakerError
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.verifier import ScriptedVerifier
from gbac.vision import ScriptedVision

ROOT = Path(__file__).resolve().parents[1]


class KlipperPauseStateTransport(MockTransport):
    """MockTransport modeling Klipper's SAVE_GCODE_STATE / RESTORE_GCODE_STATE on PAUSE / RESUME."""

    def __init__(self) -> None:
        super().__init__(_default_status())
        self.pause_state: dict[str, float] | None = None
        self.info_payload: dict[str, Any] = {"state": "ready", "state_message": "Printer is ready"}
        self.fail_on_restore_gcode: str | None = None
        self.shutdown_on_restore: bool = False
        self.query_error_after_resume: str | None = None
        self._just_resumed = False

    def get(self, path: str) -> dict[str, Any]:
        if path.startswith("/printer/info"):
            return dict(self.info_payload)
        if path.startswith("/printer/objects/query") and self._just_resumed and self.query_error_after_resume:
            raise MoonrakerError(self.query_error_after_resume)
        return super().get(path)

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if path.startswith("/printer/print/pause"):
            gcode_move = self.status["gcode_move"]
            self.pause_state = {
                "extrude_factor": float(gcode_move["extrude_factor"]),
                "speed_factor": float(gcode_move["speed_factor"]),
                "z_offset_mm": float(gcode_move["homing_origin"][2]),
            }
            return super().post(path, body)

        if path.startswith("/printer/print/resume"):
            res = super().post(path, body)
            if self.pause_state is not None:
                gcode_move = self.status["gcode_move"]
                gcode_move["extrude_factor"] = self.pause_state["extrude_factor"]
                gcode_move["speed_factor"] = self.pause_state["speed_factor"]
                gcode_move["homing_origin"][2] = self.pause_state["z_offset_mm"]
            self._just_resumed = True
            return res

        if path.startswith("/printer/gcode/script"):
            script = str((body or {}).get("script", ""))
            if (
                self._just_resumed
                and self.fail_on_restore_gcode
                and self.fail_on_restore_gcode in script
            ):
                if self.shutdown_on_restore:
                    self.info_payload = {
                        "state": "shutdown",
                        "state_message": "MCU 'mcu' shutdown: Timer too close",
                    }
                    self.status["print_stats"]["state"] = "shutdown"
                raise MoonrakerError(f"POST /printer/gcode/script failed for {script}")

        return super().post(path, body)


def _make_pipeline(
    tmp_path: Path,
    *,
    mode: str,
    transport: MockTransport,
    run_id: str,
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
        verifier=ScriptedVerifier("better"),
        guard=ScriptedGuard(),
        audit=audit,
        envelope=Envelope.load(cfg.envelope_path),
        run_id=run_id,
        sleep_fn=lambda _: None,
    )


# -- 1. Flow & speed preservation across RESUME + subsequent PAUSE/RESUME ---


def test_flow_and_speed_adjustments_applied_while_paused_survive_resume_and_next_cycles(
    tmp_path: Path,
) -> None:
    t = KlipperPauseStateTransport()
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_flow_speed_resume")

    # Cycle 1 (layer 5): PAUSE -> apply M221 S105 and M220 S90 while paused -> _resume().
    assert p.executor.pause() is True
    t.post("/printer/gcode/script", {"script": "M221 S105\nM220 S90"})
    assert t.status["gcode_move"]["extrude_factor"] == pytest.approx(1.05)
    assert t.status["gcode_move"]["speed_factor"] == pytest.approx(0.90)

    p._resume(5, reason="fix queued")

    # After Klipper RESUME wiped PAUSE_STATE back to 1.0/1.0, Pipeline._resume() restored via validator+executor.
    st1 = p.client.state()
    assert st1.is_paused is False
    assert st1.extrude_factor == pytest.approx(1.05)
    assert st1.speed_factor == pytest.approx(0.90)
    assert p.state["active_adjustments"]["extrude_factor"] == pytest.approx(1.05)
    assert p.state["active_adjustments"]["speed_factor"] == pytest.approx(0.90)

    restore_verdicts = [v for v in p.state["validations"] if v.plan_id == "restore_0005"]
    assert len(restore_verdicts) == 1
    assert restore_verdicts[0].allowed is True
    assert restore_verdicts[0].approved_commands == ("M221 S105", "M220 S90")
    records = p.audit.records()
    assert any(r["event"] == "command_validated" and r.get("inputs_ref") == "restore_0005" for r in records)
    assert any(r["event"] == "command_sent" and r.get("inputs_ref") == "restore_0005" for r in records)
    assert p.state["safety_flags"] == []

    # Cycle 2 (layer 10): subsequent PAUSE -> RESUME must keep 1.05 and 0.90 intact without extra restore commands.
    assert p.executor.pause() is True
    assert t.pause_state == {"extrude_factor": 1.05, "speed_factor": 0.90, "z_offset_mm": 0.0}
    p._resume(10, reason="inspection frame captured")
    st2 = p.client.state()
    assert st2.extrude_factor == pytest.approx(1.05)
    assert st2.speed_factor == pytest.approx(0.90)
    assert not any(v.plan_id == "restore_0010" for v in p.state["validations"])


# -- 2. Z-offset preservation & incremental 0.05 -> 0.10 across cycles ------


def test_z_offset_applied_while_paused_survives_resume_and_increments_across_cycles(
    tmp_path: Path,
) -> None:
    t = KlipperPauseStateTransport()
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_z_resume")

    # Cycle 1: Z=0.05 while paused -> RESUME wipes to 0.0 -> restored to 0.05.
    p.executor.pause()
    t.post("/printer/gcode/script", {"script": "SET_GCODE_OFFSET Z=0.05"})
    p._resume(5, reason="fix queued")
    assert p.client.state().z_offset_mm == pytest.approx(0.05)
    assert p.state["validations"][-1].plan_id == "restore_0005"
    assert p.state["validations"][-1].approved_commands == ("SET_GCODE_OFFSET Z=0.05",)

    # Cycle 2: Z=0.10 while paused -> RESUME wipes to 0.05 -> delta=0.05 <= z_per_step_mm -> restored to 0.10.
    p.executor.pause()
    t.post("/printer/gcode/script", {"script": "SET_GCODE_OFFSET Z=0.10"})
    p._resume(10, reason="fix queued")
    assert p.client.state().z_offset_mm == pytest.approx(0.10)
    assert p.state["validations"][-1].plan_id == "restore_0010"
    assert p.state["validations"][-1].approved_commands == ("SET_GCODE_OFFSET Z=0.1",)

    # Cycle 3: PAUSE -> RESUME preserves 0.10 with zero extra commands.
    p.executor.pause()
    p._resume(15, reason="inspection frame captured")
    assert p.client.state().z_offset_mm == pytest.approx(0.10)
    assert not any(v.plan_id == "restore_0015" for v in p.state["validations"])


# -- 3. pre_state precedence vs active_adjustments fallback -----------------


def test_pre_state_is_authoritative_when_paused_and_active_adjustments_used_when_unpaused(
    tmp_path: Path,
) -> None:
    # Case A: pre_state.is_paused == True overrides stale active_adjustments.
    t_paused = KlipperPauseStateTransport()
    p_paused = _make_pipeline(tmp_path, mode="live", transport=t_paused, run_id="run_prec_paused")
    p_paused.state["active_adjustments"] = {
        "extrude_factor": 1.02,
        "speed_factor": 1.0,
        "z_offset_mm": 0.0,
    }
    p_paused.executor.pause()
    t_paused.post("/printer/gcode/script", {"script": "M221 S108"})
    p_paused._resume(5, reason="authoritative pre_state")

    assert p_paused.client.state().extrude_factor == pytest.approx(1.08)
    assert p_paused.state["active_adjustments"]["extrude_factor"] == pytest.approx(1.08)

    # Case B: not pre_state.is_paused (mock mode) falls back to active_adjustments when RESUME wipes factors.
    t_unpaused = KlipperPauseStateTransport()
    t_unpaused.pause_state = {"extrude_factor": 1.0, "speed_factor": 1.0, "z_offset_mm": 0.0}
    p_mock = _make_pipeline(tmp_path, mode="mock", transport=t_unpaused, run_id="run_prec_unpaused")
    p_mock.state["active_adjustments"] = {
        "extrude_factor": 1.06,
        "speed_factor": 0.95,
        "z_offset_mm": 0.0,
    }
    p_mock._resume(5, reason="fallback to active_adjustments")

    assert p_mock.client.state().extrude_factor == pytest.approx(1.06)
    assert p_mock.client.state().speed_factor == pytest.approx(0.95)
    assert p_mock.state["validations"][-1].plan_id == "restore_0005"


# -- 4. Envelope Hard Invariant #2 enforcement (>2 cmds or >0.05mm Z) -------


def test_resume_enforces_max_commands_per_cycle_and_flags_incomplete(tmp_path: Path) -> None:
    t = KlipperPauseStateTransport()
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_inv2_max_cmds")
    p.executor.pause()
    # 3 distinct adjustments changed while paused; envelope max_commands_per_cycle == 2.
    t.post("/printer/gcode/script", {"script": "M221 S105\nM220 S90\nSET_GCODE_OFFSET Z=0.05"})
    p._resume(5, reason="3 changes while paused")

    restore_plans = [v for v in p.state["validations"] if v.plan_id.startswith("restore_")]
    assert len(restore_plans) == 1
    assert len(restore_plans[0].approved_commands) == 2
    assert restore_plans[0].approved_commands == ("M221 S105", "M220 S90")
    assert "resume_restore_incomplete_at_layer_5" in p.state["safety_flags"]
    assert len(p.state["human_flags"]) == 1
    # Flow & speed restored; Z was not sent in a second batch.
    st = p.client.state()
    assert st.extrude_factor == pytest.approx(1.05)
    assert st.speed_factor == pytest.approx(0.90)
    assert st.z_offset_mm == pytest.approx(0.0)


def test_resume_enforces_z_per_step_mm_and_never_chunks_excess_z_delta(tmp_path: Path) -> None:
    t = KlipperPauseStateTransport()
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_inv2_z_step")
    p.executor.pause()
    # External Z drift of 0.12 mm (> 0.05 mm z_per_step_mm).
    t.post("/printer/gcode/script", {"script": "SET_GCODE_OFFSET Z=0.12"})
    p._resume(5, reason="excess Z delta")

    assert not any(v.plan_id.startswith("restore_") for v in p.state["validations"])
    assert p.client.state().z_offset_mm == pytest.approx(0.0)
    assert "resume_restore_incomplete_at_layer_5" in p.state["safety_flags"]
    assert len(p.state["human_flags"]) == 1


# -- 5. Restore validation failure, execution failure, and shutdown ---------


def test_resume_flags_failure_when_validator_rejects_out_of_envelope_target(
    tmp_path: Path,
) -> None:
    t = KlipperPauseStateTransport()
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_restore_rejected")
    p.executor.pause()
    # Out-of-envelope flow (125% > 110% ceiling) set externally while paused.
    t.status["gcode_move"]["extrude_factor"] = 1.25
    p._resume(5, reason="out of envelope target")

    restore_verdicts = [v for v in p.state["validations"] if v.plan_id == "restore_0005"]
    assert len(restore_verdicts) == 1
    assert restore_verdicts[0].allowed is False
    # Validator is never bypassed: Executor.execute() must not send M221 S125.
    assert "M221 S125" not in t.scripts
    assert "resume_restore_failed_at_layer_5" in p.state["safety_flags"]
    assert len(p.state["human_flags"]) == 1
    assert any(r["event"] == "command_rejected" and r.get("inputs_ref") == "restore_0005" for r in p.audit.records())


def test_resume_flags_failure_when_executor_fails_without_shutdown(tmp_path: Path) -> None:
    t = KlipperPauseStateTransport()
    t.fail_on_restore_gcode = "M221 S105"
    t.shutdown_on_restore = False
    p = _make_pipeline(tmp_path, mode="live", transport=t, run_id="run_restore_exec_fail")
    p.executor.pause()
    t.post("/printer/gcode/script", {"script": "M221 S105"})
    p._resume(5, reason="exec fail")

    assert "resume_restore_failed_at_layer_5" in p.state["safety_flags"]
    assert len(p.state["human_flags"]) == 1
    assert p.state["klipper_shutdown"] is False


def test_resume_handles_shutdown_during_restore_or_post_state_readback(tmp_path: Path) -> None:
    # Case A: Klipper shuts down when Executor sends restore command.
    t_exec = KlipperPauseStateTransport()
    t_exec.fail_on_restore_gcode = "M221 S105"
    t_exec.shutdown_on_restore = True
    p_exec = _make_pipeline(tmp_path, mode="live", transport=t_exec, run_id="run_restore_sd_exec")
    p_exec.executor.pause()
    t_exec.post("/printer/gcode/script", {"script": "M221 S105"})
    p_exec._resume(5, reason="shutdown on restore gcode")

    assert p_exec.state["klipper_shutdown"] is True
    assert "klipper_shutdown_at_layer_5" in p_exec.state["safety_flags"]

    # Case B: post_state = client.state() raises MoonrakerError after RESUME.
    t_post = KlipperPauseStateTransport()
    t_post.query_error_after_resume = "GET /printer/objects/query failed: shutdown"
    t_post.info_payload = {"state": "shutdown", "state_message": "Timer too close"}
    p_post = _make_pipeline(tmp_path, mode="live", transport=t_post, run_id="run_restore_sd_post")
    p_post.executor.pause()
    p_post._resume(5, reason="shutdown on post_state")

    assert p_post.state["klipper_shutdown"] is True
    assert "klipper_shutdown_at_layer_5" in p_post.state["safety_flags"]


# -- 6. Default MockTransport mock mode emits zero extra restore commands ---


def test_default_mock_mode_emits_zero_extra_restore_commands(tmp_path: Path) -> None:
    t = MockTransport()
    p = _make_pipeline(tmp_path, mode="mock", transport=t, run_id="run_mock_compat")
    summary = p.run(max_layer=20)

    assert summary["commands_sent"] == 1
    assert t.scripts == ["M221 S105"]
    assert not any(v.plan_id.startswith("restore_") for v in p.state["validations"])
    assert p.state["active_adjustments"]["extrude_factor"] == pytest.approx(1.05)

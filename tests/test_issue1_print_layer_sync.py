"""Acceptance and regression tests for Milestone 1 (Issue 1): print & layer synchronization."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from gbac.audit import AuditLog
from gbac.capture import CaptureNode, NoFrameSource
from gbac.config import ConfigError, Job, RunConfig, from_env
from gbac.envelope import Envelope
from gbac.executor import Executor
from gbac.guard import ScriptedGuard
from gbac.mock_transport import MockTransport, _default_status
from gbac.moonraker import MoonrakerClient
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.verifier import ScriptedVerifier
from gbac.vision import CannedVision, ScriptedVision

ROOT = Path(__file__).resolve().parents[1]


class ScriptedPollTransport(MockTransport):
    """MockTransport that steps through scripted printer states on query polls."""

    def __init__(self, states: list[tuple[str, int | None, bool]] | None = None) -> None:
        super().__init__(_default_status())
        self._scripted = list(states or [])
        self._query_index = 0
        self.pause_calls = 0
        self.resume_calls = 0
        self.cancel_calls = 0

    def apply_snapshot(self, state: str, current_layer: int | None, is_paused: bool = False) -> None:
        self.status["print_stats"]["state"] = state
        self.status["print_stats"]["info"]["current_layer"] = current_layer
        self.status["pause_resume"]["is_paused"] = is_paused

    def get(self, path: str) -> dict[str, Any]:
        if path.startswith("/printer/objects/query") and self._scripted:
            idx = min(self._query_index, len(self._scripted) - 1)
            state, layer, is_paused = self._scripted[idx]
            self._query_index += 1
            self.apply_snapshot(state, layer, is_paused)
        return super().get(path)

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if path.startswith("/printer/print/pause"):
            self.pause_calls += 1
        elif path.startswith("/printer/print/resume"):
            self.resume_calls += 1
        elif path.startswith("/printer/print/cancel"):
            self.cancel_calls += 1
        return super().post(path, body)


class CallbackPollTransport(MockTransport):
    """MockTransport whose /printer/objects/query polls invoke a callback."""

    def __init__(self, on_query=None) -> None:
        super().__init__(_default_status())
        self._on_query = on_query
        self.query_count = 0
        self.pause_calls = 0
        self.resume_calls = 0

    def apply_snapshot(
        self, state: str, current_layer: int | None, is_paused: bool = False
    ) -> None:
        self.status["print_stats"]["state"] = state
        self.status["print_stats"]["info"]["current_layer"] = current_layer
        self.status["pause_resume"]["is_paused"] = is_paused

    def get(self, path: str) -> dict[str, Any]:
        if path.startswith("/printer/objects/query"):
            self.query_count += 1
            if self._on_query is not None:
                self._on_query(self.query_count, self)
        return super().get(path)

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if path.startswith("/printer/print/pause"):
            self.pause_calls += 1
        elif path.startswith("/printer/print/resume"):
            self.resume_calls += 1
        return super().post(path, body)


def _make_pipeline(
    tmp_path: Path,
    *,
    mode: str,
    transport: MockTransport,
    run_id: str = "run_sync",
    inspect_every_layers: int = 5,
    poll_interval_s: float = 0.05,
    sync_timeout_s: float | None = None,
    sleep_fn=None,
    clock_fn=None,
    vision=None,
    software_loop: bool = False,
) -> Pipeline:
    cfg = RunConfig(
        mode=mode,
        software_loop=software_loop,
        job=Job.load(ROOT / "configs" / "job.example.json"),
        frames_dir=ROOT / "fixtures" / "frames",
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
        inspect_every_layers=inspect_every_layers,
        fix_delay_layers=5,
        poll_interval_s=poll_interval_s,
        sync_timeout_s=sync_timeout_s,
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
    )
    audit = AuditLog(cfg.runs_dir / run_id / "audit.jsonl", run_id, cfg.mode)
    fixtures = ROOT / "fixtures"
    kwargs: dict[str, Any] = {}
    if sleep_fn is not None:
        kwargs["sleep_fn"] = sleep_fn
    if clock_fn is not None:
        kwargs["clock_fn"] = clock_fn
    return Pipeline(
        cfg,
        client=client,
        capture=capture,
        vision=vision or ScriptedVision(fixtures / "canned_vision.json"),
        planner=CannedPlanner(fixtures / "canned_plan.json"),
        verifier=ScriptedVerifier("better"),
        guard=ScriptedGuard(),
        audit=audit,
        envelope=Envelope.load(cfg.envelope_path),
        run_id=run_id,
        **kwargs,
    )


# -- 1. RunConfig validation and from_env -----------------------------------


def test_run_config_poll_interval_and_sync_timeout_validation() -> None:
    default_cfg = RunConfig()
    assert default_cfg.poll_interval_s == pytest.approx(0.25)
    assert default_cfg.sync_timeout_s is None

    valid_cfg = RunConfig(poll_interval_s=0.1, sync_timeout_s=30.0)
    assert valid_cfg.poll_interval_s == pytest.approx(0.1)
    assert valid_cfg.sync_timeout_s == pytest.approx(30.0)

    for bad_poll in (0.0, -0.01, -5.0):
        with pytest.raises(ConfigError, match="poll_interval_s"):
            RunConfig(poll_interval_s=bad_poll)

    for bad_timeout in (0.0, -0.1, -10.0):
        with pytest.raises(ConfigError, match="sync_timeout_s"):
            RunConfig(sync_timeout_s=bad_timeout)


def test_from_env_loads_and_validates_sync_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GBAC_POLL_INTERVAL_S", raising=False)
    monkeypatch.delenv("GBAC_SYNC_TIMEOUT_S", raising=False)

    base_cfg = from_env(None)
    assert base_cfg.poll_interval_s == pytest.approx(0.25)
    assert base_cfg.sync_timeout_s is None

    env_file = tmp_path / ".env"
    env_file.write_text(
        "GBAC_POLL_INTERVAL_S=0.5\nGBAC_SYNC_TIMEOUT_S=12.5\n",
        encoding="utf-8",
    )
    loaded = from_env(env_file)
    assert loaded.poll_interval_s == pytest.approx(0.5)
    assert loaded.sync_timeout_s == pytest.approx(12.5)

    none_env = tmp_path / ".env.none"
    none_env.write_text(
        "GBAC_POLL_INTERVAL_S=0.2\nGBAC_SYNC_TIMEOUT_S=none\n",
        encoding="utf-8",
    )
    loaded_none = from_env(none_env)
    assert loaded_none.poll_interval_s == pytest.approx(0.2)
    assert loaded_none.sync_timeout_s is None

    monkeypatch.setenv("GBAC_SYNC_TIMEOUT_S", "0")
    with pytest.raises(ConfigError, match="sync_timeout_s"):
        from_env(None)


# -- 2. Executor & Moonraker helper -----------------------------------------


def test_dryrun_executor_pause_resume_cancel_withheld_and_never_touch_moonraker(
    tmp_path: Path,
) -> None:
    transport = ScriptedPollTransport()
    client = MoonrakerClient(transport)
    executor = Executor(client, mode="dryrun", runs_dir=tmp_path, run_id="run_dry")

    assert executor.pause() is False
    assert executor.resume() is False
    assert executor.cancel() is False
    assert transport.pause_calls == 0
    assert transport.resume_calls == 0
    assert transport.cancel_calls == 0
    assert transport.calls == []


def test_live_and_mock_executor_pause_and_resume_send_post_and_return_true(
    tmp_path: Path,
) -> None:
    for mode in ("live", "mock"):
        transport = ScriptedPollTransport()
        executor = Executor(
            MoonrakerClient(transport), mode=mode, runs_dir=tmp_path, run_id=f"run_{mode}"
        )
        assert executor.pause() is True
        assert transport.pause_calls == 1
        assert transport.status["pause_resume"]["is_paused"] is True

        assert executor.resume() is True
        assert transport.resume_calls == 1
        assert transport.status["pause_resume"]["is_paused"] is False


def test_moonraker_klippy_state_helper() -> None:
    class _InfoTransport(MockTransport):
        def __init__(self, reply: dict[str, Any]) -> None:
            super().__init__()
            self._reply = reply

        def get(self, path: str) -> dict[str, Any]:
            if path.startswith("/printer/info"):
                return dict(self._reply)
            return super().get(path)

    assert MoonrakerClient(_InfoTransport({"state": "ready"})).klippy_state() == "ready"
    assert MoonrakerClient(_InfoTransport({"state": "shutdown"})).klippy_state() == "shutdown"
    assert MoonrakerClient(_InfoTransport({})).klippy_state() == "unknown"


# -- 3. Dryrun & Live polling from standby -> printing -> layers ------------


@pytest.mark.parametrize("mode", ["dryrun", "live"])
def test_pipeline_polls_while_standby_then_waits_for_each_target_layer(
    tmp_path: Path, mode: str
) -> None:
    # Step A: 3 standby polls -> printing with current_layer=None (start gcode) -> layer 4 -> layer 5 -> layer 10.
    transport = CallbackPollTransport()
    transport.apply_snapshot("standby", None, False)

    inspected_snapshots: list[tuple[int, str, int | None]] = []
    sleeps: list[float] = []
    clock_val = [0.0]

    def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        clock_val[0] += dt
        n = len(sleeps)
        if n == 1 or n == 2:
            transport.apply_snapshot("standby", None, False)
        elif n == 3:
            transport.apply_snapshot("printing", None, False)
        elif n == 4:
            transport.apply_snapshot("printing", 4, False)
        elif n == 5:
            transport.apply_snapshot("printing", 5, False)
        elif n >= 6:
            transport.apply_snapshot("printing", 10, False)

    pipeline = _make_pipeline(
        tmp_path,
        mode=mode,
        transport=transport,
        run_id=f"run_poll_{mode}",
        poll_interval_s=0.1,
        sleep_fn=fake_sleep,
        clock_fn=lambda: clock_val[0],
    )
    orig_inspect = pipeline.inspect

    def recording_inspect(layer: int) -> dict[str, Any]:
        st = pipeline.client.state()
        inspected_snapshots.append((layer, st.state, st.current_layer))
        return orig_inspect(layer)

    pipeline.inspect = recording_inspect  # type: ignore[method-assign]
    summary = pipeline.run(max_layer=10)

    assert summary["layers_inspected"] == [5, 10]
    assert [item[0] for item in inspected_snapshots] == [5, 10]
    # Must never inspect while printer was in standby or before current_layer reached target.
    assert all(st == "printing" and cl is not None and cl >= tgt for tgt, st, cl in inspected_snapshots)
    assert len(sleeps) >= 5
    assert all(s == pytest.approx(0.1) for s in sleeps)

    events = [r["event"] for r in pipeline.audit.records()]
    assert events[-1] == "run_finished"
    if mode == "dryrun":
        assert transport.pause_calls == 0
        assert transport.resume_calls == 0
        assert not any(r["event"] == "print_paused" for r in pipeline.audit.records())
        resumed = [r for r in pipeline.audit.records() if r["event"] == "print_resumed"]
        assert resumed and all(r["payload"]["sent"] is False for r in resumed)
    else:
        assert transport.pause_calls == 2
        assert transport.resume_calls == 2
        paused = [r for r in pipeline.audit.records() if r["event"] == "print_paused"]
        assert len(paused) == 2 and all(r["payload"]["sent"] is True for r in paused)
        resumed = [r for r in pipeline.audit.records() if r["event"] == "print_resumed"]
        assert len(resumed) == 2 and all(r["payload"]["sent"] is True for r in resumed)


# -- 4. Live conditional pause() and _resume() never unconditional ----------


def test_live_inspect_pauses_only_when_printing_and_not_paused_and_resume_guards_is_paused(
    tmp_path: Path,
) -> None:
    # Case 1: standby + not is_paused -> inspect() must NOT pause and _resume() must NOT POST /printer/print/resume.
    t_standby = CallbackPollTransport()
    t_standby.apply_snapshot("standby", None, False)
    p_standby = _make_pipeline(tmp_path, mode="live", transport=t_standby, run_id="run_live_standby")
    p_standby.inspect(5)
    assert t_standby.pause_calls == 0
    assert t_standby.resume_calls == 0
    assert not any(r["event"] in ("print_paused", "print_resumed") for r in p_standby.audit.records())

    # Case 2: already paused (printing + is_paused=True) -> inspect() must NOT call pause(),
    # but _resume() DOES resume because is_paused=True (once, not twice when decision.next=="resume").
    t_paused = CallbackPollTransport()
    t_paused.apply_snapshot("printing", 5, True)
    p_paused = _make_pipeline(tmp_path, mode="live", transport=t_paused, run_id="run_live_already_paused")
    p_paused.inspect(5)
    assert t_paused.pause_calls == 0
    assert t_paused.resume_calls == 1
    assert not any(r["event"] == "print_paused" for r in p_paused.audit.records())
    assert sum(1 for r in p_paused.audit.records() if r["event"] == "print_resumed") == 1

    # Case 3: direct _resume() in live when not is_paused -> never sends POST /printer/print/resume.
    t_unpaused = CallbackPollTransport()
    t_unpaused.apply_snapshot("printing", 5, False)
    p_unpaused = _make_pipeline(tmp_path, mode="live", transport=t_unpaused, run_id="run_live_unpaused")
    p_unpaused._resume(5, reason="should_not_send")
    assert t_unpaused.resume_calls == 0
    assert 5 in p_unpaused._resumed_layers

    # Case 4: normal printing + not is_paused -> pauses once and resumes once (not twice).
    t_normal = CallbackPollTransport()
    t_normal.apply_snapshot("printing", 5, False)
    p_normal = _make_pipeline(tmp_path, mode="live", transport=t_normal, run_id="run_live_normal")
    p_normal.inspect(5)
    assert t_normal.pause_calls == 1
    assert t_normal.resume_calls == 1


# -- 5. Stale intermediate layer skipping -----------------------------------


def test_pipeline_skips_stale_intermediate_layers_when_current_layer_jumps(
    tmp_path: Path,
) -> None:
    transport = CallbackPollTransport()
    # Initially printing before layer 5.
    transport.apply_snapshot("printing", 2, False)

    inspected: list[int] = []
    sleeps = [0]

    def fake_sleep(_dt: float) -> None:
        sleeps[0] += 1
        assert sleeps[0] <= 20, "mock layer sync exceeded max polls"
        if not inspected:
            # Printer jumps past layers 5, 10, 15 directly to layer 17 before inspect(5).
            transport.apply_snapshot("printing", 17, False)
        elif inspected == [5]:
            transport.apply_snapshot("printing", 20, False)
        elif inspected == [5, 20]:
            transport.apply_snapshot("printing", 25, False)

    pipeline = _make_pipeline(
        tmp_path,
        mode="dryrun",
        transport=transport,
        run_id="run_skip_stale",
        inspect_every_layers=5,
        sleep_fn=fake_sleep,
    )
    orig_inspect = pipeline.inspect

    def _wrapped(layer: int) -> dict[str, Any]:
        inspected.append(layer)
        return orig_inspect(layer)

    pipeline.inspect = _wrapped  # type: ignore[method-assign]
    summary = pipeline.run(max_layer=25)

    # Checkpoints 10 and 15 were already passed when current_layer was 17,
    # so next target must be 20 (smallest scheduled checkpoint > 17), then 25.
    assert inspected == [5, 20, 25]
    assert summary["layers_inspected"] == [5, 20, 25]


# -- 6. Clean termination states and timeouts -------------------------------


@pytest.mark.parametrize("terminal_state", ["complete", "cancelled"])
def test_pipeline_terminates_cleanly_on_complete_or_cancelled_in_step_a(
    tmp_path: Path, terminal_state: str
) -> None:
    transport = ScriptedPollTransport(
        [
            ("standby", None, False),
            (terminal_state, None, False),
        ]
    )
    pipeline = _make_pipeline(
        tmp_path,
        mode="dryrun",
        transport=transport,
        run_id=f"run_step_a_{terminal_state}",
        sleep_fn=lambda _: None,
    )
    summary = pipeline.run(max_layer=20)

    assert summary["layers_inspected"] == []
    assert summary["safety_flags"] == []
    events = [r["event"] for r in pipeline.audit.records()]
    assert events[-1] == "run_finished"
    if terminal_state == "cancelled":
        assert summary["halted_reason"] == "print_cancelled"
        assert any(
            r["event"] == "print_stopped" and r["payload"].get("reason") == "print_cancelled"
            for r in pipeline.audit.records()
        )
    else:
        assert summary["halted_reason"] is None


@pytest.mark.parametrize("terminal_state", ["complete", "cancelled", "standby"])
def test_pipeline_terminates_cleanly_mid_print_in_step_b(
    tmp_path: Path, terminal_state: str
) -> None:
    transport = CallbackPollTransport()
    transport.apply_snapshot("printing", 5, False)

    def fake_sleep(_dt: float) -> None:
        # While waiting for layer 10, printer transitions to terminal_state.
        transport.apply_snapshot(terminal_state, 5, False)

    pipeline = _make_pipeline(
        tmp_path,
        mode="live",
        transport=transport,
        run_id=f"run_step_b_{terminal_state}",
        sleep_fn=fake_sleep,
    )
    summary = pipeline.run(max_layer=20)

    assert summary["layers_inspected"] == [5]
    records = pipeline.audit.records()
    assert records[-1]["event"] == "run_finished"
    if terminal_state == "complete":
        assert summary["halted_reason"] is None
    elif terminal_state == "cancelled":
        assert summary["halted_reason"] == "print_cancelled"
        assert any(
            r["event"] == "print_stopped" and r["payload"].get("reason") == "print_cancelled"
            for r in records
        )
    else:
        assert summary["halted_reason"] == "print_returned_to_standby"
        assert any(
            r["event"] == "print_stopped"
            and r["payload"].get("reason") == "print_returned_to_standby"
            and r["layer"] == 10
            for r in records
        )


def test_sync_timeout_expiry_in_step_a_writes_print_stopped_and_run_finished(
    tmp_path: Path,
) -> None:
    transport = CallbackPollTransport()
    transport.apply_snapshot("standby", None, False)
    now = [0.0]

    def fake_sleep(dt: float) -> None:
        now[0] += dt

    pipeline = _make_pipeline(
        tmp_path,
        mode="dryrun",
        transport=transport,
        run_id="run_timeout_a",
        poll_interval_s=0.5,
        sync_timeout_s=1.5,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
    )
    summary = pipeline.run(max_layer=20)

    assert summary["layers_inspected"] == []
    assert summary["halted_reason"] == "sync_timeout_waiting_for_print"
    assert "sync_timeout_waiting_for_print" in summary["safety_flags"]
    records = pipeline.audit.records()
    assert any(
        r["event"] == "print_stopped"
        and r["payload"].get("reason") == "sync_timeout_waiting_for_print"
        for r in records
    )
    assert records[-1]["event"] == "run_finished"


def test_sync_timeout_expiry_in_step_b_writes_print_stopped_and_run_finished(
    tmp_path: Path,
) -> None:
    transport = CallbackPollTransport()
    transport.apply_snapshot("printing", 5, False)
    now = [0.0]

    def fake_sleep(dt: float) -> None:
        now[0] += dt
        # Layer 6 is still below next target layer 10.
        transport.apply_snapshot("printing", 6, False)

    pipeline = _make_pipeline(
        tmp_path,
        mode="live",
        transport=transport,
        run_id="run_timeout_b",
        poll_interval_s=0.5,
        sync_timeout_s=1.0,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
    )
    summary = pipeline.run(max_layer=20)

    assert summary["layers_inspected"] == [5]
    assert summary["halted_reason"] == "sync_timeout_at_layer_10"
    assert "sync_timeout_at_layer_10" in summary["safety_flags"]
    records = pipeline.audit.records()
    assert any(
        r["event"] == "print_stopped"
        and r["payload"].get("reason") == "sync_timeout_at_layer_10"
        and r["layer"] == 10
        for r in records
    )
    assert records[-1]["event"] == "run_finished"


# -- 7. mock & software_loop synchronous behavior preserved -----------------


@pytest.mark.parametrize(
    "mode,software_loop",
    [("mock", False), ("software_loop", True)],
)
def test_mock_and_software_loop_remain_synchronous_without_polling_or_pausing(
    tmp_path: Path, mode: str, software_loop: bool
) -> None:
    transport = CallbackPollTransport()
    # Deliberately set standby + current_layer=None to prove mock/software_loop
    # do not enter Step A/Step B polling or call pause().
    transport.apply_snapshot("standby", None, False)
    sleeps: list[float] = []

    pipeline = _make_pipeline(
        tmp_path,
        mode=mode,
        software_loop=software_loop,
        transport=transport,
        run_id=f"run_sync_{mode}",
        sleep_fn=sleeps.append,
    )
    summary = pipeline.run(max_layer=15)

    assert summary["layers_inspected"] == [5, 10, 15]
    assert sleeps == []
    assert transport.pause_calls == 0
    assert pipeline.audit.records()[-1]["event"] == "run_finished"

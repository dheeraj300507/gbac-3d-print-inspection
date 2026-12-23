"""The loop, end to end, with canned JSON instead of a model.

These are the tests that would have caught the bugs the design got wrong twice:
a fix that never lands, a refused plan that gets sent anyway, and a resume after
a failed fix.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from gbac.audit import AuditLog
from gbac.capture import CaptureNode, DirectoryFrameSource
from gbac.config import ConfigError, Job, ModelConfig, RunConfig
from gbac.envelope import Envelope
from gbac.executor import Executor
from gbac.guard import ScriptedGuard
from gbac.moonraker import MoonrakerClient
from gbac.mock_transport import MockTransport
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner, HttpPlanner
from gbac.validator import ValidatorState, validate_commands
from gbac.verifier import DifferenceVerifier, ScriptedVerifier
from gbac.vision import CannedVision

ROOT = Path(__file__).resolve().parents[1]


def make_config(tmp_path: Path, frames_dir: Path, repo_root: Path, **over) -> RunConfig:
    config = RunConfig(
        mode="mock",
        job=Job.load(repo_root / "configs" / "job.example.json"),
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    return replace(config, **over)


def manual_pipeline(
    config: RunConfig,
    *,
    run_id: str = "run_test",
    verifier=None,
    planner=None,
    vision=None,
    guard=None,
) -> Pipeline:
    """Build a pipeline over the mock transport, for modes that would need a printer."""
    transport = MockTransport()
    client = MoonrakerClient(transport)
    capture = CaptureNode(
        client,
        DirectoryFrameSource(config.frames_dir),
        runs_dir=config.runs_dir,
        run_id=run_id,
        mode=config.mode,
        settle_ms=config.camera.settle_ms,
        part_bounds_mm=config.job.part_bounds_mm,
    )
    fixtures = ROOT / "fixtures"
    audit = AuditLog(
        Path(config.runs_dir) / run_id / "audit.jsonl", run_id, config.mode
    )
    return Pipeline(
        config,
        client=client,
        capture=capture,
        vision=vision or CannedVision(fixtures / "canned_vision.json"),
        planner=planner or CannedPlanner(fixtures / "canned_plan.json"),
        verifier=verifier or ScriptedVerifier("better"),
        guard=guard or ScriptedGuard(),
        audit=audit,
        envelope=Envelope.load(config.envelope_path),
        run_id=run_id,
    )


def test_the_loop_runs_end_to_end(tmp_path: Path, frames_dir: Path, repo_root: Path) -> None:
    config = make_config(tmp_path, frames_dir, repo_root)
    pipeline = manual_pipeline(config)
    summary = pipeline.run(max_layer=30)

    assert summary["layers_inspected"] == [5, 10, 15, 20, 25, 30]
    assert summary["plans_proposed"] == 1
    assert summary["plans_allowed"] == 1
    assert summary["commands_sent"] == 1
    assert summary["verifies"] == ["better"]
    assert summary["human_flags"] == 0
    assert pipeline.client.transport.scripts == ["M221 S105"]

    events = [record["event"] for record in pipeline.audit.records()]
    for expected in (
        "layer_captured",
        "vision_result",
        "gate_verdict",
        "plan_proposed",
        "command_validated",
        "command_sent",
        "fix_verified",
        "print_resumed",
        "run_finished",
    ):
        assert expected in events, expected


def test_the_readback_shows_the_fix_landed(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    config = make_config(tmp_path, frames_dir, repo_root)
    pipeline = manual_pipeline(config)
    pipeline.run(max_layer=20)
    readback = pipeline.state["executions"][0].readback
    assert readback["extrude_factor"] == pytest.approx(1.05)


def test_an_out_of_envelope_plan_is_refused_and_a_human_is_flagged(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    bad_fixture = tmp_path / "bad_plan.json"
    bad_fixture.write_text(
        json.dumps(
            {
                "default": {
                    "decision": "wait",
                    "diagnosis": "nothing to do",
                    "commands": [],
                    "rationale": "clean",
                    "needs_human": False,
                    "expected_effect": "none",
                },
                "by_layer": {
                    "15": {
                        "decision": "plan",
                        "diagnosis": "hotter",
                        "commands": ["M104 S300"],
                        "rationale": "raise the hotend a long way",
                        "needs_human": False,
                        "expected_effect": "more flow",
                    }
                },
                "replan": {
                    "decision": "plan",
                    "diagnosis": "hotter again",
                    "commands": ["M104 S300"],
                    "rationale": "same mistake twice",
                    "needs_human": False,
                    "expected_effect": "more flow",
                },
            }
        ),
        encoding="utf-8",
    )
    config = make_config(tmp_path, frames_dir, repo_root)
    pipeline = manual_pipeline(config, planner=CannedPlanner(bad_fixture))
    summary = pipeline.run(max_layer=15)

    assert summary["commands_sent"] == 0
    assert summary["plans_refused"] == 2  # the plan and its one replan
    assert summary["human_flags"] == 1
    assert pipeline.client.transport.scripts == []
    assert any(
        decision.reason_code == "plan_rejected_escalate"
        for decision in pipeline.state["decisions"]
    )


def test_a_worse_fix_is_rolled_back_and_flagged(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    config = make_config(tmp_path, frames_dir, repo_root)
    pipeline = manual_pipeline(
        config, verifier=ScriptedVerifier({(15, 20): "worse"})
    )
    summary = pipeline.run(max_layer=20)

    assert summary["human_flags"] == 1
    # the fix, then the inverse of the fix
    assert pipeline.client.transport.scripts == ["M221 S105", "M221 S100"]
    assert pipeline.state["pending_rollback"] is not None
    assert any(
        decision.reason_code == "fix_failed_rollback"
        for decision in pipeline.state["decisions"]
    )
    events = [record["event"] for record in pipeline.audit.records()]
    assert "fix_rolled_back" in events


def test_a_second_failure_escalates_instead_of_retrying_again(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    config = make_config(tmp_path, frames_dir, repo_root)
    pipeline = manual_pipeline(
        config,
        verifier=ScriptedVerifier({(15, 20): "no_change", (20, 25): "no_change"}),
    )
    summary = pipeline.run(max_layer=25)
    assert summary["verifies"] == ["no_change"]
    assert any(
        decision.reason_code in ("retry_cap", "fix_failed_rollback")
        for decision in pipeline.state["decisions"]
    )


def test_dryrun_sends_nothing_and_writes_the_proposal(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    config = make_config(tmp_path, frames_dir, repo_root, mode="dryrun")
    pipeline = manual_pipeline(config, run_id="run_dry")
    summary = pipeline.run(max_layer=20)

    assert summary["commands_sent"] == 0
    assert pipeline.client.transport.scripts == []
    proposals = (tmp_path / "runs" / "run_dry" / "proposed.jsonl").read_text(
        encoding="utf-8"
    )
    assert "M221 S105" in proposals
    assert pipeline.state["executions"][0].withheld is True


def test_the_executor_refuses_a_refused_verdict(
    tmp_path: Path, frames_dir: Path, repo_root: Path, envelope: Envelope
) -> None:
    verdict = validate_commands(
        plan_id="plan_x",
        layer=20,
        commands=["M104 S300"],
        state=ValidatorState(hotend_target_c=205.0, z_offset_total_mm=0.0),
        envelope=envelope,
    )
    assert verdict.allowed is False
    executor = Executor(
        MoonrakerClient(MockTransport()),
        mode="mock",
        runs_dir=tmp_path,
        run_id="run_test",
    )
    with pytest.raises(ValueError):
        executor.execute(verdict, 20)


def test_a_missing_frame_stops_with_a_usable_message(
    tmp_path: Path, repo_root: Path
) -> None:
    """Missing frame retries capture, logs capture_abandoned, flags vision_no_frame, and resumes."""
    from dataclasses import replace

    empty = tmp_path / "empty_frames"
    empty.mkdir()
    config = replace(
        make_config(tmp_path, empty, repo_root, mode="dryrun"),
        capture_retries=2,
        capture_retry_delay_s=0.0,
    )
    pipeline = manual_pipeline(config)
    summary = pipeline.run(max_layer=5)

    assert summary["layers_inspected"] == [5]
    assert summary["human_flags"] == 1
    assert summary["frames_recorded"] is False
    events = [r["event"] for r in pipeline.audit.records()]
    assert events.count("capture_failed") == 3
    assert events.count("capture_abandoned") == 1
    assert "verify_skipped" in events
    gate_ev = next(r for r in pipeline.audit.records() if r["event"] == "gate_verdict")
    assert gate_ev["payload"]["route"] == "escalate"
    assert gate_ev["payload"]["reason"] == "vision_no_frame"
    assert pipeline.state["captures"][5].images["top"]["status"] == "missing"
    assert pipeline.state["captures"][5].top_bytes == b""


@pytest.mark.parametrize("mode", ["dryrun", "live"])
def test_non_mock_build_with_no_tolerance_never_returns_better(
    tmp_path: Path, frames_dir: Path, repo_root: Path, mode: str
) -> None:
    config = make_config(
        tmp_path,
        frames_dir,
        repo_root,
        mode=mode,
        verify_tolerance=None,
        planner=ModelConfig(base_url="http://127.0.0.1:9", model="stub"),
    )
    pipeline = Pipeline.build(config, run_id=f"run_{mode}_notol")
    assert isinstance(pipeline.verifier, DifferenceVerifier)
    verdict = pipeline.verifier.verify(
        plan_id="plan_0020_1",
        before=None,
        after=None,
        fix={"before_layer": 20, "fix_layer": 25},
        defect_class="under_extrusion",
        region="center",
    )
    assert verdict.verdict != "better"
    assert verdict.verdict == "inconclusive"


def test_pipeline_planner_context_offers_valid_hotend_bounds_for_job_target(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    captured_contexts: list[dict] = []
    inner_planner = CannedPlanner(repo_root / "fixtures" / "canned_plan.json")

    class RecordingPlanner:
        def plan(self, context: dict, attempt: int = 1):
            captured_contexts.append(context)
            return inner_planner.plan(context, attempt=attempt)

    config = make_config(tmp_path, frames_dir, repo_root)
    pipeline = manual_pipeline(config, planner=RecordingPlanner())
    pipeline.inspect(20)

    assert len(captured_contexts) == 1
    hotend = next(
        a for a in captured_contexts[0]["allowed_actions"] if a["id"] == "hotend"
    )
    assert hotend["bounds"] == {"min": 190.0, "max": 220.0}


def test_verify_tolerance_defaults_to_provisional_and_reads_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gbac.config import PROVISIONAL_VERIFY_TOLERANCE, from_env

    monkeypatch.delenv("VERIFY_TOLERANCE", raising=False)
    default_cfg = from_env(None)
    assert default_cfg.verify_tolerance == PROVISIONAL_VERIFY_TOLERANCE
    assert default_cfg.is_provisional_tolerance is True

    none_env = tmp_path / ".env.none"
    none_env.write_text("VERIFY_TOLERANCE=none\n", encoding="utf-8")
    assert from_env(none_env).verify_tolerance is None

    env_file = tmp_path / ".env"
    env_file.write_text("VERIFY_TOLERANCE=0.015\n", encoding="utf-8")
    configured = from_env(env_file)
    assert configured.verify_tolerance == pytest.approx(0.015)
    assert configured.is_provisional_tolerance is False

    map_env = tmp_path / ".env.map"
    map_env.write_text(
        'VERIFY_TOLERANCE={"center": 0.023, "top_left": 0.009, "bottom_right": null}\n',
        encoding="utf-8",
    )
    mapped = from_env(map_env)
    assert mapped.verify_tolerance == {
        "center": 0.023,
        "top_left": 0.009,
        "bottom_right": None,
    }


@pytest.mark.parametrize(
    "truth_class,expected_verdict",
    [
        ("improved", "better"),
        ("unchanged", "inconclusive"),
        ("worse", "worse"),
    ],
)
def test_configured_tolerance_runs_through_real_verifier_path(
    tmp_path: Path,
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    truth_class: str,
    expected_verdict: str,
) -> None:
    from gbac.calibrate import make_synthetic_frame, make_synthetic_pair
    from gbac.config import from_env

    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("VERIFY_TOLERANCE", "0.015")
    monkeypatch.setenv("PLANNER_BASE_URL", "http://127.0.0.1:9")
    cfg = from_env(None)

    frames = tmp_path / "frames"
    frames.mkdir()
    before_img, after_img = make_synthetic_pair(truth_class, region="full", seed=77)
    for layer in (5, 10, 25, 30):
        make_synthetic_frame(defect_level=0.0, rng=None).save(
            frames / f"layer_{layer:04d}.jpg"
        )
    before_img.save(frames / "layer_0015.jpg")
    after_img.save(frames / "layer_0020.jpg")

    cfg = replace(
        cfg,
        job=Job.load(repo_root / "configs" / "job.example.json"),
        frames_dir=frames,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
    )
    built = Pipeline.build(cfg, run_id=f"run_real_verifier_{truth_class}")
    assert isinstance(built.verifier, DifferenceVerifier)
    assert built.verifier.tolerance == pytest.approx(0.015)

    pipeline = manual_pipeline(
        cfg,
        run_id=f"run_real_verifier_{truth_class}",
        verifier=built.verifier,
    )
    summary = pipeline.run(max_layer=25)
    assert summary["verifies"] == [expected_verdict]


def test_unset_tolerance_through_real_verifier_path_returns_tolerance_unset(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gbac.calibrate import make_synthetic_frame, make_synthetic_pair
    from gbac.config import from_env

    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("VERIFY_TOLERANCE", "none")
    monkeypatch.setenv("PLANNER_BASE_URL", "http://127.0.0.1:9")
    cfg = from_env(None)
    assert cfg.verify_tolerance is None

    frames = tmp_path / "frames"
    frames.mkdir()
    before_img, after_img = make_synthetic_pair("improved", region="full", seed=77)
    for layer in (5, 10, 25):
        make_synthetic_frame(defect_level=0.0).save(frames / f"layer_{layer:04d}.jpg")
    before_img.save(frames / "layer_0015.jpg")
    after_img.save(frames / "layer_0020.jpg")

    cfg = replace(
        cfg,
        job=Job.load(repo_root / "configs" / "job.example.json"),
        frames_dir=frames,
        runs_dir=tmp_path / "runs",
        envelope_path=repo_root / "configs" / "envelope.json",
    )
    built = Pipeline.build(cfg, run_id="run_unset_tol")
    assert isinstance(built.verifier, DifferenceVerifier)
    assert built.verifier.tolerance is None

    pipeline = manual_pipeline(cfg, run_id="run_unset_tol", verifier=built.verifier)
    summary = pipeline.run(max_layer=25)
    assert summary["verifies"] == ["inconclusive"]
    assert pipeline.state["verifies"][0].reason == "tolerance_unset"


def test_mock_mode_logs_canned_warning_and_tags_source_canned(
    tmp_path: Path, frames_dir: Path, repo_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = make_config(tmp_path, frames_dir, repo_root, mode="mock")
    with caplog.at_level("WARNING", logger="gbac.pipeline"):
        pipe = Pipeline.build(cfg, run_id="run_mock_canned_tag")
    assert isinstance(pipe.planner, CannedPlanner)
    assert any("CANNED" in rec.getMessage() or "canned" in rec.getMessage() for rec in caplog.records)

    summary = pipe.run(max_layer=20)
    assert summary["planner_source"] == "canned"
    assert summary["run_source"] == "canned"
    assert summary["mode"] == "mock"
    proposed = next(r for r in pipe.audit.records() if r["event"] == "plan_proposed")
    assert proposed["payload"]["source"] == "canned"


@pytest.mark.parametrize("mode", ["dryrun", "live"])
def test_dryrun_and_live_without_planner_url_fail_closed(
    tmp_path: Path, frames_dir: Path, repo_root: Path, mode: str
) -> None:
    cfg = make_config(
        tmp_path,
        frames_dir,
        repo_root,
        mode=mode,
        llm_base_url=None,
        planner=ModelConfig(base_url=None, model=""),
    )
    with pytest.raises(ConfigError, match="PLANNER_BASE_URL"):
        Pipeline.build(cfg, run_id=f"run_{mode}_no_planner")


def test_dryrun_with_planner_url_uses_real_planner(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    cfg = make_config(
        tmp_path,
        frames_dir,
        repo_root,
        mode="dryrun",
        planner=ModelConfig(base_url="http://127.0.0.1:9/v1", model="real-planner-model"),
    )
    pipe = Pipeline.build(cfg, run_id="run_dryrun_real_planner")
    assert isinstance(pipe.planner, HttpPlanner)
    assert pipe.planner.source == "remote"
    assert pipe.summary()["planner_url_configured"] is True
    assert pipe.summary()["planner_source"] == "remote"

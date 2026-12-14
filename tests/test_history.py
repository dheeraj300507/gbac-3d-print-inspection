"""Tests for Phase 4 SQLite repair history, bounded info context, and repeat guard."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from gbac.calibrate import make_synthetic_frame, make_synthetic_pair
from gbac.config import PROVISIONAL_VERIFY_TOLERANCE, Job, RunConfig
from gbac.envelope import Envelope
from gbac.gate import GateVerdict
from gbac.history import SCHEMA_VERSION, RepairHistoryStore
from gbac.info import (
    DEFAULT_RECENT_ATTEMPTS_LIMIT,
    MAX_RECENT_ATTEMPTS_LIMIT,
    build_context,
    load_recent_attempts,
)
from gbac.moonraker import PrinterState
from gbac.pipeline import Pipeline
from gbac.planner import FixPlan
from gbac.verifier import DifferenceVerifier
from gbac.vision import VisionResult
from tests.test_pipeline import make_config, manual_pipeline

ROOT = Path(__file__).resolve().parents[1]


def test_provisional_tolerance_logs_startup_warning_and_non_provisional_does_not(
    tmp_path: Path,
    frames_dir: Path,
    repo_root: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = make_config(tmp_path, frames_dir, repo_root)
    assert cfg.verify_tolerance == PROVISIONAL_VERIFY_TOLERANCE
    with caplog.at_level(logging.WARNING, logger="gbac.pipeline"):
        Pipeline.build(cfg, run_id="run_prov_warn")
    assert any("provisional" in rec.message.lower() for rec in caplog.records)

    caplog.clear()
    override = replace(cfg, verify_tolerance={"center": 0.03})
    with caplog.at_level(logging.WARNING, logger="gbac.pipeline"):
        Pipeline.build(override, run_id="run_custom_tol")
    assert not any("provisional" in rec.message.lower() for rec in caplog.records)


def test_repair_attempt_round_trips_intact_and_schema_is_versioned(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "history.db"
    store = RepairHistoryStore(db_path)
    assert store.schema_version() == SCHEMA_VERSION

    with sqlite3.connect(db_path) as conn:
        user_ver = conn.execute("PRAGMA user_version").fetchone()[0]
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(repair_attempts)").fetchall()
        }
    assert user_ver == SCHEMA_VERSION
    assert {
        "job_id",
        "layer",
        "defect_class",
        "region",
        "proposed_action",
        "validated_action",
        "verifier_score",
        "classification",
        "tolerance_used",
        "created_at",
    } <= cols
    assert "diagnosis" not in cols
    assert "rationale" not in cols
    assert "summary" not in cols

    recorded = store.record_attempt(
        job_id="job_1",
        layer=20,
        defect_class="under_extrusion",
        region="center",
        proposed_action=("M221 S105",),
        validated_action=("M221 S105",),
        verifier_score=-0.0412,
        classification="better",
        tolerance_used=0.023405,
        created_at="2026-12-11T09:20:00+05:30",
    )

    reloaded = RepairHistoryStore(db_path).recent_attempts(
        "under_extrusion", limit=5
    )
    assert len(reloaded) == 1
    assert reloaded[0] == recorded
    assert reloaded[0].job_id == "job_1"
    assert reloaded[0].layer == 20
    assert reloaded[0].defect_class == "under_extrusion"
    assert reloaded[0].region == "center"
    assert reloaded[0].proposed_action == ("M221 S105",)
    assert reloaded[0].validated_action == ("M221 S105",)
    assert reloaded[0].verifier_score == pytest.approx(-0.0412)
    assert reloaded[0].classification == "better"
    assert reloaded[0].tolerance_used == pytest.approx(0.023405)
    assert reloaded[0].created_at == "2026-12-11T09:20:00+05:30"


def test_info_agent_returns_only_capped_set_for_defect_class(
    tmp_path: Path, envelope: Envelope, job: Job
) -> None:
    store = RepairHistoryStore(tmp_path / "history.db")
    for idx in range(15):
        store.record_attempt(
            job_id=f"job_{idx}",
            layer=10 + idx,
            defect_class="under_extrusion",
            region="center",
            proposed_action=(f"M221 S{95 + (idx % 10)}",),
            validated_action=(f"M221 S{95 + (idx % 10)}",),
            verifier_score=-0.01 * idx,
            classification="better",
            tolerance_used=0.023405,
        )
    store.record_attempt(
        job_id="job_other",
        layer=5,
        defect_class="over_extrusion",
        region="top_left",
        proposed_action=("M221 S95",),
        validated_action=("M221 S95",),
        verifier_score=0.02,
        classification="worse",
        tolerance_used=0.008932,
    )

    default_set = load_recent_attempts(store, defect_class="under_extrusion")
    assert len(default_set) == DEFAULT_RECENT_ATTEMPTS_LIMIT
    assert all(row["defect_class"] == "under_extrusion" for row in default_set)
    assert [row["layer"] for row in default_set] == [20, 21, 22, 23, 24]

    capped_set = load_recent_attempts(
        store, defect_class="under_extrusion", limit=500
    )
    assert len(capped_set) == MAX_RECENT_ATTEMPTS_LIMIT
    assert [row["layer"] for row in capped_set] == list(range(15, 25))

    gate = GateVerdict(
        layer=30,
        route="plan",
        defect_class="under_extrusion",
        severity="minor",
        confidence="high",
        region="center",
        fixable=True,
        tests={"parse_ok": True},
        reason="defect_fixable",
        vision_ref="state.vision[30]",
    )
    ctx = build_context(
        run_id="job_20",
        layer=30,
        gate=gate,
        state=PrinterState.from_status({}),
        job=job,
        envelope=envelope,
        history=store,
        history_limit=500,
    )
    assert len(ctx["recent_attempts"]) == MAX_RECENT_ATTEMPTS_LIMIT


def test_same_failed_action_twice_in_one_job_is_rejected_with_repeated_fix(
    tmp_path: Path, frames_dir: Path, repo_root: Path
) -> None:
    class FixedVision:
        model = "test"

        def analyse(self, bundle, job=None):
            return VisionResult(
                layer=bundle.layer,
                report={
                    "assessable": True,
                    "primary_class": "under_extrusion",
                    "also_visible": [],
                    "severity": "minor",
                    "confidence": "high",
                    "region": "center",
                    "location": "center",
                    "evidence": ["gaps"],
                    "hypotheses": [],
                    "temporal": "persistent",
                    "image_limits": [],
                    "summary": "Under-extrusion in center.",
                },
                parse_ok=True,
                parse_error=None,
                model="test",
                prompt_hash="sha256:test",
                latency_ms=1,
                images_ref=f"state.captures[{bundle.layer}]",
            )

    class StubbornPlanner:
        def plan(self, context, attempt=1):
            layer = int(context["layer"])
            return FixPlan(
                plan_id=f"plan_{layer:04d}_{attempt}",
                layer=layer,
                decision="plan",
                diagnosis="try flow 105 again",
                commands=("M221 S105",),
                rationale="stubborn",
                needs_human=False,
                expected_effect="none",
                fix_layer=layer + 5,
                model="test",
            )

    history = RepairHistoryStore(tmp_path / "runs" / "repair_history.db")
    history.record_attempt(
        job_id="run_repeat_job",
        layer=15,
        defect_class="under_extrusion",
        region="center",
        proposed_action=("M221 S105",),
        validated_action=("M221 S105",),
        verifier_score=0.04,
        classification="worse",
        tolerance_used=0.023405,
    )

    import io
    from PIL import Image

    valid_frames = tmp_path / "valid_frames"
    valid_frames.mkdir()
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(120, 120, 120)).save(buf, format="JPEG")
    (valid_frames / "layer_0020.jpg").write_bytes(buf.getvalue())

    cfg = make_config(tmp_path, valid_frames, repo_root, mode="dryrun")
    pipeline = manual_pipeline(
        cfg,
        run_id="run_repeat_job",
        vision=FixedVision(),
        planner=StubbornPlanner(),
    )
    pipeline.history = history
    pipeline.inspect(20)

    assert len(pipeline.state["validations"]) == 2
    assert all(v.allowed is False for v in pipeline.state["validations"])
    assert all(v.failed_rule == "repeated_fix" for v in pipeline.state["validations"])
    assert pipeline.client.transport.scripts == []
    assert len(pipeline.state["human_flags"]) == 1


@pytest.mark.parametrize(
    "truth_class,expected_classification",
    [
        ("improved", "better"),
        ("unchanged", "inconclusive"),
        ("worse", "worse"),
    ],
)
def test_better_worse_and_inconclusive_persist_correctly_in_history(
    tmp_path: Path,
    repo_root: Path,
    truth_class: str,
    expected_classification: str,
) -> None:
    frames = tmp_path / "frames"
    frames.mkdir()
    before_img, after_img = make_synthetic_pair(truth_class, region="full", seed=77)
    for layer in (5, 10, 25):
        make_synthetic_frame(defect_level=0.0).save(frames / f"layer_{layer:04d}.jpg")
    before_img.save(frames / "layer_0015.jpg")
    after_img.save(frames / "layer_0020.jpg")

    cfg = make_config(
        tmp_path,
        frames,
        repo_root,
        mode="dryrun",
        verify_tolerance=PROVISIONAL_VERIFY_TOLERANCE,
    )
    pipeline = manual_pipeline(
        cfg,
        run_id=f"run_persist_{truth_class}",
        verifier=DifferenceVerifier(tolerance=PROVISIONAL_VERIFY_TOLERANCE),
    )
    summary = pipeline.run(max_layer=20)
    assert summary["verifies"] == [expected_classification]

    rows = pipeline.history.recent_attempts("under_extrusion", limit=5)
    assert len(rows) == 1
    row = rows[0]
    assert row.job_id == f"run_persist_{truth_class}"
    assert row.layer == 15
    assert row.defect_class == "under_extrusion"
    assert row.region == "full"
    assert row.proposed_action == ("M221 S105",)
    assert row.validated_action == ("M221 S105",)
    assert row.classification == expected_classification
    assert row.verifier_score is not None
    assert row.tolerance_used == pytest.approx(PROVISIONAL_VERIFY_TOLERANCE["full"])

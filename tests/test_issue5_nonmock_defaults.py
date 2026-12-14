"""Acceptance and regression tests for Milestone 5 (Issue 5): non-mock configuration defaults."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from gbac.capture import (
    DirectoryFrameSource,
    HttpFrameSource,
    NoFrameSource,
    RasterFrameSource,
)
from gbac.config import DEFAULT_SIMULATOR_CAMERA_URL, RunConfig, from_env
from gbac.mock_transport import MockTransport
from gbac.moonraker import MoonrakerClient
from gbac.pipeline import Pipeline

ROOT = Path(__file__).resolve().parents[1]
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"


@pytest.mark.parametrize("mode", ["dryrun", "live"])
def test_nonmock_without_gcode_or_camera_url_resolves_no_frame_source_and_never_raises_frame_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("GBAC_MODE", mode)
    monkeypatch.delenv("GCODE_FILE", raising=False)
    monkeypatch.delenv("CAMERA_TOP_URL", raising=False)
    monkeypatch.setenv("FRAMES_DIR", str(ROOT / "fixtures" / "frames"))
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("ENVELOPE_FILE", str(ROOT / "configs" / "envelope.json"))
    monkeypatch.setenv("JOB_FILE", str(ROOT / "configs" / "job.example.json"))

    cfg = from_env(None)
    assert cfg.mode == mode
    assert cfg.gcode_path is None
    assert cfg.camera.top_url is None

    pipeline = Pipeline.build(cfg, run_id=f"run_default_{mode}")
    assert isinstance(pipeline.capture.frame_source, NoFrameSource)

    # Swap transport to in-memory MockTransport to verify capture() yields status="not_recorded", source="none".
    pipeline.capture.client = MoonrakerClient(MockTransport())
    pipeline.capture._sleep = lambda _: None
    bundle = pipeline.capture.capture(layer=5, attempt=1)
    assert bundle.images["top"]["status"] == "not_recorded"
    assert bundle.images["top"]["source"] == "none"


def test_nonexistent_frames_dir_in_nonmock_resolves_no_frame_source(tmp_path: Path) -> None:
    cfg = RunConfig(
        mode="dryrun",
        frames_dir=tmp_path / "does_not_exist",
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    pipeline = Pipeline.build(cfg, run_id="run_missing_dir")
    assert isinstance(pipeline.capture.frame_source, NoFrameSource)


def test_camera_top_url_takes_precedence_and_resolves_http_frame_source(
    tmp_path: Path,
) -> None:
    frames = tmp_path / "frames"
    frames.mkdir()
    Image.new("RGB", (8, 8)).save(frames / "layer_0005.png")

    cfg = RunConfig(
        mode="live",
        camera=RunConfig().camera.__class__(top_url=DEFAULT_SIMULATOR_CAMERA_URL),
        gcode_path=DETECT_GCODE,
        frames_dir=frames,
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    pipeline = Pipeline.build(cfg, run_id="run_http_src")
    assert isinstance(pipeline.capture.frame_source, HttpFrameSource)
    assert pipeline.capture.frame_source.url == DEFAULT_SIMULATOR_CAMERA_URL


def test_gcode_path_without_camera_url_resolves_raster_frame_source(
    tmp_path: Path,
) -> None:
    cfg = RunConfig(
        mode="dryrun",
        gcode_path=DETECT_GCODE,
        frames_dir=ROOT / "fixtures" / "frames",
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    pipeline = Pipeline.build(cfg, run_id="run_raster_src")
    assert isinstance(pipeline.capture.frame_source, RasterFrameSource)
    assert pipeline.capture.frame_source.has_path_data is True

    empty_gcode = tmp_path / "empty.gcode"
    empty_gcode.write_text("; comment only, no extrusion moves\nG28\n", encoding="utf-8")
    cfg_empty = RunConfig(
        mode="dryrun",
        gcode_path=empty_gcode,
        frames_dir=ROOT / "fixtures" / "frames",
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    pipeline_empty = Pipeline.build(cfg_empty, run_id="run_empty_gcode")
    assert isinstance(pipeline_empty.capture.frame_source, NoFrameSource)


@pytest.mark.parametrize("ext", ["png", "jpg"])
def test_frames_dir_with_images_resolves_directory_frame_source(
    tmp_path: Path, ext: str
) -> None:
    frames = tmp_path / "replay_frames"
    frames.mkdir()
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="PNG" if ext == "png" else "JPEG")
    (frames / f"layer_0005.{ext}").write_bytes(buf.getvalue())

    cfg = RunConfig(
        mode="dryrun",
        frames_dir=frames,
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    pipeline = Pipeline.build(cfg, run_id=f"run_dir_{ext}")
    assert isinstance(pipeline.capture.frame_source, DirectoryFrameSource)
    assert Path(pipeline.capture.frame_source.directory) == frames


def test_default_simulator_camera_url_constant_and_mock_gcode_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert DEFAULT_SIMULATOR_CAMERA_URL == "http://127.0.0.1:8110/?action=snapshot"

    monkeypatch.delenv("GCODE_FILE", raising=False)
    monkeypatch.delenv("CAMERA_TOP_URL", raising=False)
    monkeypatch.setenv("GBAC_MODE", "mock")
    mock_cfg = from_env(None)
    assert mock_cfg.camera.top_url is None
    assert mock_cfg.gcode_path == DETECT_GCODE

    for non_mock in ("dryrun", "live"):
        monkeypatch.setenv("GBAC_MODE", non_mock)
        cfg = from_env(None)
        assert cfg.camera.top_url is None
        assert cfg.gcode_path is None

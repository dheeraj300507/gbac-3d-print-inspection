"""Acceptance and regression tests for Milestone 2 (Issue 2): camera watchdog, settle time, and corrupt frames."""

from __future__ import annotations

import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import requests
from PIL import Image

from gbac import cli
from gbac.audit import AuditLog
from gbac.capture import (
    CaptureNode,
    CorruptFrameError,
    DirectoryFrameSource,
    FrameMissing,
    HttpFrameSource,
    NoFrameSource,
    PlaceholderFrameSource,
    RasterFrameSource,
    _normalize_to_png_bytes,
)
from gbac.config import Job, RunConfig
from gbac.envelope import Envelope
from gbac.guard import ScriptedGuard
from gbac.mock_transport import MockTransport, _default_status
from gbac.moonraker import MoonrakerClient, MoonrakerError
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.verifier import ScriptedVerifier
from gbac.vision import ScriptedVision, VisionResult

ROOT = Path(__file__).resolve().parents[1]


def _valid_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(64, 128, 192)).save(buf, format="PNG")
    return buf.getvalue()


def _valid_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(192, 128, 64)).save(buf, format="JPEG")
    return buf.getvalue()


class _TrackingTransport(MockTransport):
    def __init__(self) -> None:
        super().__init__(_default_status())
        self.pause_calls = 0
        self.resume_calls = 0

    def set_layer(self, state: str, current_layer: int | None, is_paused: bool = False) -> None:
        self.status["print_stats"]["state"] = state
        self.status["print_stats"]["info"]["current_layer"] = current_layer
        self.status["pause_resume"]["is_paused"] = is_paused

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if path.startswith("/printer/print/pause"):
            self.pause_calls += 1
        elif path.startswith("/printer/print/resume"):
            self.resume_calls += 1
        return super().post(path, body)


class _FakeSnapshotServer:
    def __init__(self, responses: list[tuple[int, bytes]]) -> None:
        self.responses = list(responses)
        self.calls = 0
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                idx = min(outer.calls, len(outer.responses) - 1)
                outer.calls += 1
                status, body = outer.responses[idx]
                self.send_response(status)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/?action=snapshot"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class _StubSource:
    def __init__(self, kind: str, fn) -> None:
        self._kind = kind
        self._fn = fn

    def describe(self) -> str:
        return self._kind

    def frame(self, layer: int, attempt: int) -> bytes:
        return self._fn(layer, attempt)


def _make_live_pipeline(
    tmp_path: Path,
    *,
    transport: _TrackingTransport,
    frame_source: Any,
    run_id: str = "run_watchdog",
    vision: Any = None,
    sleep_fn=None,
) -> Pipeline:
    cfg = RunConfig(
        mode="live",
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
        frame_source,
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
        vision=vision or ScriptedVision(fixtures / "canned_vision.json"),
        planner=CannedPlanner(fixtures / "canned_plan.json"),
        verifier=ScriptedVerifier("better"),
        guard=ScriptedGuard(),
        audit=audit,
        envelope=Envelope.load(cfg.envelope_path),
        run_id=run_id,
        sleep_fn=sleep_fn or (lambda _: None),
    )


# -- 1. CaptureNode settle_ms -----------------------------------------------


@pytest.mark.parametrize(
    "mode,expect_sleep",
    [("dryrun", True), ("live", True), ("mock", False), ("software_loop", False)],
)
def test_capture_node_settle_ms_sleeps_only_for_real_modes(
    tmp_path: Path, mode: str, expect_sleep: bool
) -> None:
    sleeps: list[float] = []
    client = MoonrakerClient(MockTransport())
    node = CaptureNode(
        client,
        NoFrameSource(),
        runs_dir=tmp_path / "runs",
        run_id="run_settle",
        mode=mode,
        settle_ms=500,
        sleep_fn=sleeps.append,
    )
    bundle = node.capture(layer=5, attempt=1)
    assert bundle.settle_ms == 500
    if expect_sleep:
        assert sleeps == [pytest.approx(0.5)]
    else:
        assert sleeps == []


# -- 2. HttpFrameSource retries and exhaustion ------------------------------


def test_http_frame_source_retries_on_http_error_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jpg = _valid_jpeg_bytes()
    server = _FakeSnapshotServer([(503, b"busy"), (502, b""), (200, jpg)])
    sleeps: list[float] = []
    try:
        src = HttpFrameSource(
            server.url, timeout_s=2.0, retries=2, retry_delay_s=0.15, sleep_fn=sleeps.append
        )
        blob = src.frame(layer=5, attempt=1)
        assert blob == jpg
        assert server.calls == 3
        assert sleeps == [pytest.approx(0.15), pytest.approx(0.15)]
    finally:
        server.close()


def test_http_frame_source_retries_on_timeout_and_empty_body_then_raises_frame_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = {"count": 0}

    class _Resp:
        def __init__(self, status_code: int, content: bytes) -> None:
            self.status_code = status_code
            self.content = content

    def fake_get(url: str, timeout: float):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise requests.Timeout("timed out after 2s")
        if attempts["count"] == 2:
            return _Resp(200, b"")
        return _Resp(500, b"server error")

    monkeypatch.setattr(requests, "get", fake_get)
    sleeps: list[float] = []
    src = HttpFrameSource(
        "http://127.0.0.1:8110/?action=snapshot",
        timeout_s=2.0,
        retries=2,
        retry_delay_s=0.1,
        sleep_fn=sleeps.append,
    )
    with pytest.raises(FrameMissing) as caught:
        src.frame(layer=5, attempt=1)

    assert attempts["count"] == 3
    assert sleeps == [pytest.approx(0.1), pytest.approx(0.1)]
    assert "after 3 attempt(s)" in str(caught.value)
    assert "HTTP 500" in str(caught.value)


# -- 3. Corrupt / truncated / non-image bytes detection ---------------------


@pytest.mark.parametrize(
    "bad_blob",
    [
        b"\x89PNG\r\n\x1a\ntruncated-png-payload",
        b"\xff\xd8\xff\xe0truncated-jpeg",
        b"<html><body>502 Bad Gateway</body></html>",
    ],
)
def test_corrupt_bytes_raise_corrupt_frame_error_not_not_recorded(
    tmp_path: Path, bad_blob: bytes
) -> None:
    assert issubclass(CorruptFrameError, FrameMissing)
    assert _normalize_to_png_bytes(bad_blob) is None

    client = MoonrakerClient(MockTransport())
    # source_kind == "http" rejects corrupt bytes even in mock mode.
    http_like = CaptureNode(
        client,
        _StubSource("http", lambda _l, _a: bad_blob),
        runs_dir=tmp_path / "runs",
        run_id="run_corrupt_http",
        mode="mock",
        settle_ms=0,
    )
    with pytest.raises(CorruptFrameError):
        http_like.capture(layer=5, attempt=1)

    # DirectoryFrameSource in dryrun/live also rejects corrupt bytes.
    bad_dir = tmp_path / "bad_frames"
    bad_dir.mkdir(exist_ok=True)
    (bad_dir / "layer_0005.png").write_bytes(bad_blob)
    for mode in ("dryrun", "live"):
        node = CaptureNode(
            client,
            DirectoryFrameSource(bad_dir),
            runs_dir=tmp_path / "runs",
            run_id=f"run_corrupt_{mode}",
            mode=mode,
            settle_ms=0,
            sleep_fn=lambda _: None,
        )
        with pytest.raises(CorruptFrameError):
            node.capture(layer=5, attempt=1)


def test_http_empty_blob_raises_corrupt_frame_error_while_none_placeholder_raster_mock_stay_not_recorded(
    tmp_path: Path,
) -> None:
    client = MoonrakerClient(MockTransport())

    empty_http = CaptureNode(
        client,
        _StubSource("http", lambda _l, _a: b""),
        runs_dir=tmp_path / "runs",
        run_id="run_empty_http",
        mode="live",
        settle_ms=0,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(CorruptFrameError):
        empty_http.capture(layer=5, attempt=1)

    # Valid JPEG from http converts cleanly to PNG and is saved.
    valid_http = CaptureNode(
        client,
        _StubSource("http", lambda _l, _a: _valid_jpeg_bytes()),
        runs_dir=tmp_path / "runs",
        run_id="run_valid_http",
        mode="live",
        settle_ms=0,
        sleep_fn=lambda _: None,
    )
    bundle = valid_http.capture(layer=5, attempt=1)
    assert bundle.images["top"]["status"] == "present"
    assert bundle.top_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    # NoFrameSource, PlaceholderFrameSource, empty RasterFrameSource, and mock DirectoryFrameSource stay not_recorded.
    for src_name, src, mode in (
        ("none", NoFrameSource(), "live"),
        ("placeholder", PlaceholderFrameSource(), "live"),
        ("raster_empty", RasterFrameSource(tmp_path / "missing.gcode"), "dryrun"),
    ):
        b = CaptureNode(
            client,
            src,
            runs_dir=tmp_path / "runs",
            run_id=f"run_{src_name}",
            mode=mode,
            settle_ms=0,
            sleep_fn=lambda _: None,
        ).capture(layer=5, attempt=1)
        assert b.images["top"]["status"] == "not_recorded"

    dummy_dir = tmp_path / "dummy_mock"
    dummy_dir.mkdir()
    (dummy_dir / "layer_0005.jpg").write_bytes(b"\xff\xd8\xff\xe0dummy")
    b_mock = CaptureNode(
        client,
        DirectoryFrameSource(dummy_dir),
        runs_dir=tmp_path / "runs",
        run_id="run_mock_dummy",
        mode="mock",
        settle_ms=0,
    ).capture(layer=5, attempt=1)
    assert b_mock.images["top"]["status"] == "not_recorded"


# -- 4. Live watchdog resume & continue remaining layers --------------------


@pytest.mark.parametrize(
    "exc_factory,expected_kind",
    [
        (lambda layer: FrameMissing(f"snapshot timeout at layer {layer}"), "FrameMissing"),
        (
            lambda layer: CorruptFrameError(f"truncated png bytes at layer {layer}"),
            "CorruptFrameError",
        ),
    ],
)
def test_live_pipeline_watchdog_resumes_on_camera_failure_and_continues_remaining_layers(
    tmp_path: Path, exc_factory, expected_kind: str
) -> None:
    png = _valid_png_bytes()
    transport = _TrackingTransport()
    transport.set_layer("printing", 5, False)

    def frame_fn(layer: int, _attempt: int) -> bytes:
        if layer == 10:
            raise exc_factory(layer)
        return png

    inspected: list[int] = []

    def advance_sleep(_dt: float) -> None:
        if inspected == [5]:
            transport.set_layer("printing", 10, False)
        elif inspected == [5, 10]:
            transport.set_layer("printing", 15, False)

    pipeline = _make_live_pipeline(
        tmp_path,
        transport=transport,
        frame_source=_StubSource("http", frame_fn),
        run_id=f"run_wd_{expected_kind}",
        sleep_fn=advance_sleep,
    )
    orig_inspect = pipeline.inspect

    def _wrapped(layer: int) -> dict[str, Any]:
        inspected.append(layer)
        res = orig_inspect(layer)
        # Invariant: printer must NEVER remain paused after inspect() returns.
        assert transport.status["pause_resume"]["is_paused"] is False
        return res

    pipeline.inspect = _wrapped  # type: ignore[method-assign]
    summary = pipeline.run(max_layer=15)

    assert summary["layers_inspected"] == [5, 10, 15]
    assert transport.pause_calls == 3
    assert transport.resume_calls == 3
    assert transport.status["pause_resume"]["is_paused"] is False
    assert summary["safety_flags"] == []
    assert len(summary["capture_failures"]) == 1
    failure = summary["capture_failures"][0]
    assert failure["layer"] == 10
    assert failure["kind"] == expected_kind
    assert failure["watchdog_resumed"] is True
    assert pipeline.state["captures"][10].images["top"]["status"] == "failed"
    assert summary["human_flags"] >= 1
    events = [r["event"] for r in pipeline.audit.records()]
    assert events[-1] == "run_finished"
    assert "human_flagged" in events
    assert "print_resumed" in events


def test_live_pipeline_watchdog_resumes_when_retake_attempt_2_fails(
    tmp_path: Path,
) -> None:
    png = _valid_png_bytes()
    transport = _TrackingTransport()
    transport.set_layer("printing", 5, False)

    class _RetakeVision:
        model = "test"
        source = "test"

        def analyse(self, bundle, job=None):
            return VisionResult(
                layer=bundle.layer,
                report={
                    "assessable": False,
                    "primary_class": "clean",
                    "also_visible": [],
                    "severity": "none",
                    "confidence": "low",
                    "region": "full",
                    "location": "all",
                    "evidence": [],
                    "hypotheses": [],
                    "temporal": "unknown",
                    "image_limits": ["blurry"],
                    "summary": "Blur on attempt 1.",
                },
                parse_ok=True,
                parse_error=None,
                model="test",
                prompt_hash="sha256:test",
                latency_ms=1,
                images_ref=f"state.captures[{bundle.layer}]",
            )

    def frame_fn(layer: int, attempt: int) -> bytes:
        if attempt == 2:
            raise FrameMissing("camera disconnected on retake")
        return png

    pipeline = _make_live_pipeline(
        tmp_path,
        transport=transport,
        frame_source=_StubSource("http", frame_fn),
        run_id="run_retake_wd",
        vision=_RetakeVision(),
    )
    result = pipeline.inspect(5)

    assert result["capture_failed"] is True
    assert result["watchdog_resumed"] is True
    assert transport.pause_calls == 1
    assert transport.resume_calls == 1
    assert transport.status["pause_resume"]["is_paused"] is False
    assert len(pipeline.state["capture_failures"]) == 1


def test_live_pipeline_finally_watchdog_resumes_on_unexpected_exception_after_pause(
    tmp_path: Path,
) -> None:
    png = _valid_png_bytes()
    transport = _TrackingTransport()
    transport.set_layer("printing", 5, False)

    class _CrashVision:
        model = "test"
        source = "test"

        def analyse(self, bundle, job=None):
            raise RuntimeError("unexpected vision crash")

    pipeline = _make_live_pipeline(
        tmp_path,
        transport=transport,
        frame_source=_StubSource("http", lambda _l, _a: png),
        run_id="run_finally_wd",
        vision=_CrashVision(),
    )
    with pytest.raises(RuntimeError, match="unexpected vision crash"):
        pipeline.inspect(5)

    assert transport.pause_calls == 1
    assert transport.resume_calls == 1
    assert transport.status["pause_resume"]["is_paused"] is False


# -- 5. cli.main() best-effort watchdog resume ------------------------------


def test_cli_main_best_effort_resumes_paused_live_printer_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _TrackingTransport()
    transport.set_layer("printing", 5, True)
    pipeline = _make_live_pipeline(
        tmp_path,
        transport=transport,
        frame_source=NoFrameSource(),
        run_id="run_cli_wd",
    )

    def crashing_run(_max_layer):
        raise FrameMissing("fatal camera error in cli test")

    pipeline.run = crashing_run  # type: ignore[method-assign]
    monkeypatch.setattr(Pipeline, "build", classmethod(lambda cls, cfg, run_id=None: pipeline))

    rc = cli.main(["--mode", "live", "--runs-dir", str(tmp_path / "runs")])
    assert rc == 1
    assert transport.resume_calls == 1
    assert transport.status["pause_resume"]["is_paused"] is False


def test_cli_main_swallows_moonraker_error_during_watchdog_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _TrackingTransport()
    pipeline = _make_live_pipeline(
        tmp_path,
        transport=transport,
        frame_source=NoFrameSource(),
        run_id="run_cli_wd_err",
    )
    calls = {"state": 0}
    orig_state = pipeline.client.state

    def flaky_state():
        calls["state"] += 1
        if calls["state"] >= 2:
            raise MoonrakerError("klipper disconnected")
        return orig_state()

    pipeline.client.state = flaky_state  # type: ignore[method-assign]

    def crashing_run(_max_layer):
        raise MoonrakerError("mid-run moonraker failure")

    pipeline.run = crashing_run  # type: ignore[method-assign]
    monkeypatch.setattr(Pipeline, "build", classmethod(lambda cls, cfg, run_id=None: pipeline))

    rc = cli.main(["--mode", "live", "--runs-dir", str(tmp_path / "runs")])
    assert rc == 1


def test_png_with_corrupt_idat_crc_rejected_as_corrupt_frame_error(
    tmp_path: Path,
) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(40, 180, 90)).save(buf, format="PNG")
    valid_png = bytearray(buf.getvalue())

    # Locate the first IDAT chunk: [4-byte big-endian length][b"IDAT"][payload][4-byte CRC].
    idat_tag = valid_png.index(b"IDAT")
    idat_len = int.from_bytes(valid_png[idat_tag - 4 : idat_tag], "big")
    crc_offset = idat_tag + 4 + idat_len
    assert crc_offset + 4 <= len(valid_png)

    corrupted_png = bytearray(valid_png)
    corrupted_png[crc_offset] ^= 0xFF
    corrupt_bytes = bytes(corrupted_png)

    assert _normalize_to_png_bytes(corrupt_bytes) is None

    client = MoonrakerClient(MockTransport())
    node = CaptureNode(
        client,
        _StubSource("http", lambda _l, _a: corrupt_bytes),
        runs_dir=tmp_path / "runs",
        run_id="run_bad_idat_crc",
        mode="live",
        settle_ms=0,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(CorruptFrameError):
        node.capture(layer=5, attempt=1)

"""No-network tests for VisionSource, ScriptedVision, NoVision, RemoteVision, and .env loading."""

from __future__ import annotations

import base64
import io
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from gbac.audit import AuditLog
from gbac.capture import CaptureNode, RasterFrameSource
from gbac.config import Job, ModelConfig, RunConfig, load_env_file
from gbac.envelope import Envelope
from gbac.llm import LLMClient
from gbac.mock_transport import MockTransport
from gbac.moonraker import MoonrakerClient
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.verifier import ScriptedVerifier
from gbac.vision import (
    NoVision,
    RemoteVision,
    ScriptedVision,
    VisionSource,
    prepare_vision_image,
)

ROOT = Path(__file__).resolve().parents[1]

VALID_REPORT = {
    "assessable": True,
    "primary_class": "under_extrusion",
    "also_visible": [],
    "severity": "minor",
    "confidence": "high",
    "region": "center",
    "location": "top skin",
    "evidence": ["gaps between infill lines"],
    "hypotheses": ["flow deficit"],
    "temporal": "new",
    "image_limits": [],
    "summary": "Mild under-extrusion in center zone.",
}


class FakeVisionServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.handler: Any = None
        self.release_timeout = threading.Event()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
                parent.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                status, payload = parent.handler(body, parent)
                out = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else str(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.release_timeout.set()
        self._server.shutdown()
        self._server.server_close()


def _reply(content: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}}]}


def _png_bytes(size: tuple[int, int] = (200, 150)) -> bytes:
    img = Image.new("L", size, color=180)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_scripted_and_no_vision_implement_protocol(tmp_path: Path) -> None:
    scripted: VisionSource = ScriptedVision(ROOT / "fixtures" / "canned_vision.json")
    no_vis: VisionSource = NoVision()

    res_scripted = scripted.inspect(b"", {"layer": 20})
    assert res_scripted.source == "scripted"
    assert res_scripted.status == "ok"
    assert res_scripted.primary_class == "under_extrusion"

    res_none = no_vis.inspect(b"", {"layer": 20})
    assert res_none.source == "not_configured"
    assert res_none.status == "not_configured"
    assert res_none.parse_ok is False
    assert res_none.primary_class is None
    assert res_none.report == {}

    # Non-mock Pipeline.build with no model configured must select NoVision, never ScriptedVision.
    frames_dir = tmp_path / "empty"
    frames_dir.mkdir()
    cfg = RunConfig(
        mode="dryrun",
        frames_dir=frames_dir,
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
        vision=ModelConfig(base_url=None, model=""),
        vision_model="",
        llm_base_url=None,
        planner=ModelConfig(base_url="http://127.0.0.1:9", model="stub"),
    )
    built = Pipeline.build(cfg, run_id="run_novision")
    assert isinstance(built.vision, NoVision)


def test_remote_vision_valid_png_data_url_resize_and_prompt_audit(
    tmp_path: Path,
) -> None:
    srv = FakeVisionServer()
    srv.handler = lambda body, s: (200, _reply(json.dumps(VALID_REPORT)))
    try:
        oversized = _png_bytes((1600, 800))
        prepared = prepare_vision_image(oversized)
        with Image.open(io.BytesIO(prepared)) as check_img:
            assert max(check_img.size) == 1024
            assert check_img.format == "PNG"

        vision = RemoteVision(
            LLMClient(srv.base_url, "test-vl-model", api_key="secret-k", timeout_s=5.0),
            "test-vl-model",
        )
        job = Job.load(ROOT / "configs" / "job.example.json")
        res = vision.inspect(oversized, {"layer": 20, "job": job})

        assert res.source == "remote"
        assert res.status == "ok"
        assert res.model == "test-vl-model"
        assert res.primary_class == "under_extrusion"
        assert res.error is None
        assert res.prompt is not None
        assert "Classify defect class and confidence as JSON only" in res.prompt

        # Verify request payload uses data:image/png;base64,... inside a content array.
        req_body = srv.requests[0]["body"]
        assert srv.requests[0]["headers"]["authorization"] == "Bearer secret-k"
        content = req_body["messages"][1]["content"]
        assert isinstance(content, list)
        img_url = content[1]["image_url"]["url"]
        assert img_url.startswith("data:image/png;base64,")
        decoded = base64.b64decode(img_url.split(",", 1)[1])
        with Image.open(io.BytesIO(decoded)) as sent_img:
            assert max(sent_img.size) == 1024

        # Pipeline audit record stores prompt, model, source, and status.
        empty_frames = tmp_path / "empty_frames"
        empty_frames.mkdir()
        gcode_file = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
        cfg = RunConfig(
            mode="dryrun",
            job=job,
            frames_dir=empty_frames,
            gcode_path=gcode_file,
            runs_dir=tmp_path / "runs",
            envelope_path=ROOT / "configs" / "envelope.json",
        )
        client = MoonrakerClient(MockTransport())
        pipe = Pipeline(
            cfg,
            client=client,
            capture=CaptureNode(
                client,
                RasterFrameSource(gcode_file),
                runs_dir=cfg.runs_dir,
                run_id="run_audit_prompt",
                mode="dryrun",
            ),
            vision=vision,
            planner=CannedPlanner(ROOT / "fixtures" / "canned_plan.json"),
            verifier=ScriptedVerifier("better"),
            audit=AuditLog(cfg.runs_dir / "run_audit_prompt" / "audit.jsonl", "run_audit_prompt", "dryrun"),
            envelope=Envelope.load(cfg.envelope_path),
            run_id="run_audit_prompt",
        )
        pipe.inspect(20)
        vis_events = [r for r in pipe.audit.records() if r["event"] == "vision_result"]
        assert len(vis_events) == 1
        payload = vis_events[0]["payload"]
        assert payload["source"] == "remote"
        assert payload["status"] == "ok"
        assert payload["model"] == "test-vl-model"
        assert payload["prompt"] == res.prompt
    finally:
        srv.close()


def test_remote_vision_strips_markdown_fences_only() -> None:
    srv = FakeVisionServer()
    try:
        fenced = f"```json\n{json.dumps(VALID_REPORT)}\n```"
        srv.handler = lambda body, s: (200, _reply(fenced))

        vision = RemoteVision(LLMClient(srv.base_url, "m", timeout_s=5.0), "m")
        res = vision.inspect(_png_bytes((64, 64)), {"layer": 20})
        assert res.status == "ok"
        assert res.source == "remote"
        assert res.primary_class == "under_extrusion"

        # Prose wrapping JSON must NOT be regex-scraped: must record vision_unparseable.
        prose = f"Here is the answer: {json.dumps(VALID_REPORT)}"
        srv.handler = lambda body, s: (200, _reply(prose))
        res_prose = vision.inspect(_png_bytes((64, 64)), {"layer": 20})
        assert res_prose.status == "vision_unparseable"
        assert res_prose.parse_ok is False
        assert res_prose.primary_class is None
        assert res_prose.report == {}
    finally:
        srv.close()


@pytest.mark.parametrize(
    ("mode", "expected_status"),
    [
        ("malformed", "vision_unparseable"),
        ("http_500", "vision_failed"),
        ("timeout", "vision_failed"),
    ],
)
def test_remote_vision_fail_closed_statuses(mode: str, expected_status: str) -> None:
    srv = FakeVisionServer()

    def handler(body, s):
        if mode == "malformed":
            return 200, _reply("{not valid json")
        if mode == "http_500":
            return 500, {"error": "server exploded"}
        s.release_timeout.wait(timeout=1.5)
        return 200, _reply(json.dumps(VALID_REPORT))

    srv.handler = handler
    try:
        vision = RemoteVision(
            LLMClient(srv.base_url, "m", timeout_s=0.12),
            "m",
        )
        res = vision.inspect(_png_bytes((64, 64)), {"layer": 20})
        assert res.source == "remote"
        assert res.status == expected_status
        assert res.parse_ok is False
        assert res.primary_class is None
        assert res.report == {}
        assert res.error
    finally:
        srv.close()


def test_env_loader_sets_missing_keys_without_overwriting_real_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "VISION_BASE_URL=http://from-file.local/v1",
                "VISION_MODEL=model-from-file",
                "VISION_API_KEY=file-secret",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("VISION_BASE_URL", "http://real-env-wins.local/v1")
    monkeypatch.delenv("VISION_MODEL", raising=False)
    monkeypatch.delenv("VISION_API_KEY", raising=False)

    load_env_file(env_file)
    assert os.environ["VISION_BASE_URL"] == "http://real-env-wins.local/v1"
    assert os.environ["VISION_MODEL"] == "model-from-file"
    assert os.environ["VISION_API_KEY"] == "file-secret"

    # Check repo hygiene: .env in .gitignore and .env.example keeps vision keys empty.
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in [line.strip() for line in gitignore]

    example_lines = dict(
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#") and "=" in line
    )
    assert example_lines["VISION_BASE_URL"] == ""
    assert example_lines["VISION_MODEL"] == ""
    assert example_lines["VISION_API_KEY"] == ""


def test_completions_url_supports_openai_and_google_ai_studio_bases() -> None:
    from gbac.llm import _completions_url

    assert (
        _completions_url("https://generativelanguage.googleapis.com/v1beta/openai/")
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert (
        _completions_url("https://api.openai.com/v1")
        == "https://api.openai.com/v1/chat/completions"
    )
    assert (
        _completions_url("http://127.0.0.1:11434")
        == "http://127.0.0.1:11434/v1/chat/completions"
    )


def test_remote_vision_empty_frame_skips_model_and_escalates() -> None:
    from gbac.gate import evaluate

    srv = FakeVisionServer()
    srv.handler = lambda body, s: (200, _reply(json.dumps(VALID_REPORT)))
    try:
        vision = RemoteVision(LLMClient(srv.base_url, "m", timeout_s=5.0), "m")
        res = vision.inspect(b"", {"layer": 25})
        assert srv.requests == []
        assert res.parse_ok is False
        assert res.failure_reason == "vision_no_frame"
        assert res.primary_class is None
        assert res.report == {}

        verdict = evaluate(res, envelope=Envelope.load(ROOT / "configs" / "envelope.json"))
        assert verdict.route == "escalate"
        assert verdict.reason == "vision_no_frame"
    finally:
        srv.close()

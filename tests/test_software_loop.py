"""Tests for explicit software_loop mode, opt-in guards, and API provenance."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gbac import cli
from gbac.api import get_run_detail, list_runs
from gbac.config import ConfigError, Job, RunConfig, from_env
from gbac.mock_transport import MockTransport
from gbac.pipeline import Pipeline
from gbac.verifier import DifferenceVerifier
from gbac.vision import RemoteVision, render_vision_prompt

ROOT = Path(__file__).resolve().parents[1]
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"


class _FakeVisionHTTP:
    def __init__(self, reply_report: dict) -> None:
        self.reply_report = reply_report
        self.seen_max_tokens: list[int] = []
        self.seen_user_texts: list[str] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                outer.seen_max_tokens.append(int(body.get("max_tokens", 0)))
                for msg in body.get("messages", ()):
                    if msg.get("role") == "user":
                        content = msg.get("content")
                        if isinstance(content, list):
                            texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
                            outer.seen_user_texts.extend(texts)
                        elif isinstance(content, str):
                            outer.seen_user_texts.append(content)
                payload = json.dumps(
                    {
                        "id": "chatcmpl-test",
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(outer.reply_report),
                                },
                                "finish_reason": "stop",
                            }
                        ],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def test_software_loop_cannot_be_entered_by_accident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = RunConfig(
        mode="software_loop",
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    with pytest.raises(ConfigError, match="software_loop"):
        Pipeline.build(cfg, run_id="run_accidental_direct")

    env_file = tmp_path / ".env"
    env_file.write_text("GBAC_MODE=software_loop\n", encoding="utf-8")
    loaded = from_env(env_file)
    assert loaded.mode == "software_loop"
    assert loaded.software_loop is False
    with pytest.raises(ConfigError, match="software_loop"):
        Pipeline.build(loaded, run_id="run_accidental_env")

    monkeypatch.setenv("GBAC_MODE", "software_loop")
    assert cli.main(["--mode", "software_loop", "--runs-dir", str(tmp_path / "runs")]) == 2


def test_software_loop_wires_mock_transport_remote_vision_difference_verifier_and_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeVisionHTTP(
        {
            "assessable": True,
            "primary_class": "under_extrusion",
            "also_visible": [],
            "severity": "moderate",
            "confidence": "high",
            "region": "full",
            "location": "whole part",
            "evidence": ["gaps across all infill lines"],
            "hypotheses": ["low extrusion rate"],
            "temporal": "unknown",
            "image_limits": [],
            "summary": "Uniform under-extrusion across the whole part.",
        }
    )
    try:
        monkeypatch.setenv("VISION_BASE_URL", fake.base_url)
        monkeypatch.setenv("VISION_MODEL", "fake-vision-v1")
        monkeypatch.setenv("VISION_API_KEY", "")
        monkeypatch.setenv("VISION_MAX_TOKENS", "4096")
        monkeypatch.setenv("GUARD_THRESHOLD", "0.02")
        monkeypatch.setenv("PLANNER_BASE_URL", "")

        runs_dir = tmp_path / "runs"
        cfg = RunConfig(
            mode="software_loop",
            software_loop=True,
            gcode_path=DETECT_GCODE,
            runs_dir=runs_dir,
            envelope_path=ROOT / "configs" / "envelope.json",
            vision=from_env(None).vision,
        )
        built = Pipeline.build(cfg, run_id="run_build_check")
        assert isinstance(built.client.transport, MockTransport)
        assert isinstance(built.vision, RemoteVision)
        assert isinstance(built.verifier, DifferenceVerifier)

        rc = cli.main(
            [
                "--software-loop",
                "--gcode",
                str(DETECT_GCODE),
                "--runs-dir",
                str(runs_dir),
                "--run-id",
                "run_sw_loop",
                "--max-layer",
                "20",
            ]
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["mode"] == "software_loop"
        assert out["software_loop"] is True
        assert out["no_printer"] is True
        assert out["transport"] == "mock"
        assert out["vision_source"] == "remote"
        assert out["planner_source"] == "scripted"
        assert 4096 in fake.seen_max_tokens
        assert fake.seen_user_texts
        for sent_text in fake.seen_user_texts:
            for forbidden in (
                "object_description",
                "calibration cube",
                "filament",
                "layer_height_mm",
                "total_layers",
                "hotend_target_c",
                "bed_target_c",
            ):
                assert forbidden not in sent_text
            assert '"job": {}' in sent_text

        runs = list_runs(runs_dir)
        assert len(runs) == 1
        assert runs[0]["software_loop"] is True
        assert runs[0]["planner_source"] == "scripted"

        detail = get_run_detail(runs_dir, "run_sw_loop")
        assert detail["software_loop"] is True
        assert detail["vision_source"] == "remote"
        assert detail["planner_source"] == "scripted"
        vis0 = detail["layers"][0]["vision"]
        assert vis0["job_context"] is False
        assert vis0["call_id"] == "chatcmpl-test"
        assert vis0["prompt_hash"] == "sha256:b057582074c2a76c"
    finally:
        fake.close()


def test_vision_prompt_strips_all_job_metadata_while_planner_keeps_job(
    tmp_path: Path,
) -> None:
    job = Job.load(ROOT / "configs" / "job.example.json")
    user_text, rendered = render_vision_prompt(
        {"layer": 10, "job": job, "object_description": "should not appear"}
    )
    for forbidden in (
        "object_description",
        "calibration cube",
        "filament",
        "PLA",
        "layer_height_mm",
        "total_layers",
        "hotend_target_c",
        "bed_target_c",
        "205.0",
        "60.0",
    ):
        assert forbidden not in user_text
        if forbidden != "PLA":
            assert forbidden not in rendered
    assert '"job": {}' in user_text

    # Planner keeps full job metadata on its own context.
    from gbac.info import build_context
    from gbac.envelope import Envelope
    from gbac.gate import GateVerdict
    from gbac.moonraker import PrinterState

    gate = GateVerdict(
        layer=15,
        route="plan",
        defect_class="under_extrusion",
        severity="moderate",
        confidence="high",
        region="full",
        fixable=True,
        tests={"parse_ok": True, "assessable": True, "confidence_ok": True, "in_fixable_set": True},
        reason="defect_fixable",
        vision_ref="state.vision[15]",
    )
    planner_ctx = build_context(
        run_id="run_ctx_check",
        layer=15,
        gate=gate,
        state=PrinterState.from_status({}),
        job=job,
        envelope=Envelope.load(ROOT / "configs" / "envelope.json"),
        fix_delay_layers=5,
    )
    assert planner_ctx["job"]["object_description"] == "30 mm calibration cube, grey PLA"
    assert planner_ctx["job"]["filament"] == "PLA"
    assert planner_ctx["job"]["hotend_target_c"] == 205.0
    assert planner_ctx["job"]["bed_target_c"] == 60.0

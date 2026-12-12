"""Tests for Phase 15 HttpPlanner audit, malformed repair retry, job boundary, and API metadata."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import pytest

from gbac.api import get_run_detail
from gbac.config import Job, ModelConfig, RunConfig, from_env
from gbac.guard import ScriptedGuard
from gbac.llm import LLMClient, LLMParseError
from gbac.pipeline import Pipeline
from gbac.planner import HttpPlanner
from gbac.vision import RemoteVision

ROOT = Path(__file__).resolve().parents[1]
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"


class _LocalMockServer:
    def __init__(self, handler_fn: Callable[[dict[str, Any], int], tuple[int, dict[str, Any]]]) -> None:
        self.handler_fn = handler_fn
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _H(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                outer.requests.append(body)
                status, resp = outer.handler_fn(body, len(outer.requests))
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.base_url = f"http://127.0.0.1:{self._srv.server_port}/v1"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def _reply(content: str, *, msg_id: str = "chatcmpl-plan-1") -> dict[str, Any]:
    return {
        "id": msg_id,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def test_planner_malformed_reply_retries_once_with_error_then_succeeds() -> None:
    def respond(body: dict[str, Any], idx: int):
        if idx == 1:
            return 200, _reply("{not valid json")
        return 200, _reply(
            json.dumps(
                {
                    "decision": "plan",
                    "diagnosis": "under-extrusion in full zone",
                    "commands": ["M221 S105"],
                    "rationale": "bump flow by 5 percent",
                    "needs_human": False,
                    "expected_effect": "gaps close",
                }
            ),
            msg_id="chatcmpl-plan-repaired",
        )

    srv = _LocalMockServer(respond)
    try:
        planner = HttpPlanner(
            LLMClient(srv.base_url, "test-planner", timeout_s=5.0),
            "test-planner",
            max_tokens=4096,
            repair_attempts=1,
        )
        job = Job.load(ROOT / "configs" / "job.example.json")
        fp = planner.plan(
            {
                "layer": 15,
                "job": job.to_dict(),
                "constraints": {"fix_layer": 20},
                "allowed_actions": [{"command_template": "M221 S<pct>"}],
            }
        )
        assert len(srv.requests) == 2
        repair_msgs = srv.requests[1]["messages"]
        assert any("{not valid json" in str(m.get("content", "")) for m in repair_msgs)
        assert fp.commands == ("M221 S105",)
        assert fp.source == "remote"
        assert fp.model == "test-planner"
        assert fp.call_id == "chatcmpl-plan-repaired"
        assert fp.prompt is not None and fp.prompt_hash is not None
    finally:
        srv.close()


def test_planner_malformed_twice_escalates_and_sends_nothing(tmp_path: Path) -> None:
    srv = _LocalMockServer(lambda body, idx: (200, _reply("broken-json-forever")))
    try:
        cfg = RunConfig(
            mode="software_loop",
            software_loop=True,
            job=Job.load(ROOT / "configs" / "job.example.json"),
            gcode_path=DETECT_GCODE,
            runs_dir=tmp_path / "runs",
            envelope_path=ROOT / "configs" / "envelope.json",
            guard_threshold=0.02,
        )
        pipe = Pipeline.build(cfg, run_id="run_plan_malformed")
        from gbac.vision import ScriptedVision

        pipe.vision = ScriptedVision(ROOT / "fixtures" / "canned_vision.json")
        pipe.planner = HttpPlanner(
            LLMClient(srv.base_url, "test-planner", timeout_s=5.0),
            "test-planner",
            max_tokens=4096,
            repair_attempts=1,
        )
        pipe.guard = ScriptedGuard()
        summary = pipe.run(max_layer=15)
        assert len(srv.requests) == 2
        assert summary["commands_sent"] == 0
        assert summary["human_flags"] == 1
        assert any(
            d.next == "human" and d.reason_code == "uncertain_escalate"
            for d in pipe.state["decisions"]
        )
    finally:
        srv.close()


def test_dual_remote_loop_keeps_job_only_for_planner_and_exposes_provenance(
    tmp_path: Path,
) -> None:
    vision_requests: list[dict[str, Any]] = []
    planner_requests: list[dict[str, Any]] = []

    def respond_vision(body: dict[str, Any], idx: int):
        vision_requests.append(body)
        is_clean = idx <= 2
        return 200, _reply(
            json.dumps(
                {
                    "assessable": True,
                    "primary_class": "clean" if is_clean else "under_extrusion",
                    "also_visible": [],
                    "severity": "none" if is_clean else "moderate",
                    "confidence": "high",
                    "region": "full",
                    "location": "whole part",
                    "evidence": ["clean layer"] if is_clean else ["gaps between lines"],
                    "hypotheses": [] if is_clean else ["low flow"],
                    "temporal": "unknown",
                    "image_limits": [],
                    "summary": "Clean top surface." if is_clean else "Uniform under-extrusion across part.",
                }
            ),
            msg_id=f"vis-{idx}",
        )

    def respond_planner(body: dict[str, Any], idx: int):
        planner_requests.append(body)
        return 200, _reply(
            json.dumps(
                {
                    "decision": "plan",
                    "diagnosis": "under-extrusion on PLA cube",
                    "commands": ["M221 S105"],
                    "rationale": "raise flow 5 percent",
                    "needs_human": False,
                    "expected_effect": "gaps close",
                }
            ),
            msg_id=f"plan-{idx}",
        )

    vis_srv = _LocalMockServer(respond_vision)
    plan_srv = _LocalMockServer(respond_planner)
    try:
        cfg = RunConfig(
            mode="software_loop",
            software_loop=True,
            job=Job.load(ROOT / "configs" / "job.example.json"),
            gcode_path=DETECT_GCODE,
            runs_dir=tmp_path / "runs",
            envelope_path=ROOT / "configs" / "envelope.json",
            guard_threshold=0.02,
        )
        pipe = Pipeline.build(cfg, run_id="run_dual_remote")
        pipe.vision = RemoteVision(
            LLMClient(vis_srv.base_url, "vis-model-test", timeout_s=5.0),
            "vis-model-test",
            max_tokens=4096,
        )
        pipe.planner = HttpPlanner(
            LLMClient(plan_srv.base_url, "plan-model-test", timeout_s=5.0),
            "plan-model-test",
            max_tokens=4096,
        )
        summary = pipe.run(max_layer=15)

        assert summary["vision_source"] == "remote"
        assert summary["vision_model"] == "vis-model-test"
        assert summary["planner_source"] == "remote"
        assert summary["planner_model"] == "plan-model-test"
        assert summary["commands_sent"] == 1
        assert pipe.client.transport.scripts == ["M221 S105"]

        # Vision sees zero job metadata; Planner sees all job fields + allowlist.
        assert vision_requests
        for req in vision_requests:
            user_blocks = [m["content"] for m in req["messages"] if m["role"] == "user"]
            raw_text = json.dumps(user_blocks)
            assert "object_description" not in raw_text
            assert "hotend_target_c" not in raw_text
            assert "bed_target_c" not in raw_text
            assert "layer_height_mm" not in raw_text
            assert "total_layers" not in raw_text

        assert planner_requests
        plan_user_payload = json.loads(
            [m["content"] for m in planner_requests[0]["messages"] if m["role"] == "user"][0]
        )
        assert plan_user_payload["job"]["object_description"] == "30 mm calibration cube, grey PLA"
        assert plan_user_payload["job"]["filament"] == "PLA"
        assert plan_user_payload["job"]["hotend_target_c"] == 205.0
        assert plan_user_payload["job"]["bed_target_c"] == 60.0
        assert plan_user_payload["job"]["layer_height_mm"] == 0.2
        assert plan_user_payload["job"]["total_layers"] == 250
        assert plan_user_payload["allowlist"] == ["M104", "M220", "M221", "SET_GCODE_OFFSET"]

        detail = get_run_detail(tmp_path / "runs", "run_dual_remote")
        assert detail["planner_source"] == "remote"
        assert detail["planner_model"] == "plan-model-test"
        l15_plan = next(item["plan"] for item in detail["layers"] if item["layer"] == 15)
        assert l15_plan["source"] == "remote"
        assert l15_plan["model"] == "plan-model-test"
        assert l15_plan["prompt"] is not None
        assert l15_plan["prompt_hash"].startswith("sha256:")
    finally:
        vis_srv.close()
        plan_srv.close()


def test_planner_max_tokens_parsed_from_env(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("PLANNER_MAX_TOKENS=4096\n", encoding="utf-8")
    assert from_env(env_file).planner.max_tokens == 4096

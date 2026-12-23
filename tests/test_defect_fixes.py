"""Regression tests for the three Phase-next source defect fixes.

1. summary['commands_sent'] counts only ok=True attempts (rejected command -> 0).
2. Every MoonrakerError stopping a run (unreachable, auth_error, http_error,
   readback_failed, including preflight and _capture) emits human_flagged with
   a distinguishing reason_code in audit.jsonl.
3. Every remote vision model call in audit.jsonl carries non-null model,
   prompt_hash, and call_id (both with and without provider JSON 'id', and
   on HTTP errors), matching planner calls.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from gbac import cli
from gbac.config import Job, ModelConfig, RunConfig
from gbac.llm import LLMClient
from gbac.moonraker import MoonrakerError
from gbac.pipeline import Pipeline
from gbac.planner import HttpPlanner
from gbac.vision import RemoteVision, ScriptedVision

from test_moonraker_live_sim import (  # noqa: E402
    FakeMoonrakerServer,
    _build_live_scripted_pipeline,
    fake_moonraker,  # noqa: F401
)

ROOT = Path(__file__).resolve().parents[1]
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"


class _FakeModelServer:
    def __init__(self, handler_fn) -> None:
        self.handler_fn = handler_fn
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _H(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length", "0") or "0")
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


def _flags_from(audit_path: Path) -> list[dict[str, Any]]:
    records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in records if r["event"] == "human_flagged"]


def _decisions_from(audit_path: Path) -> list[dict[str, Any]]:
    records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in records if r["event"] == "supervisor_decision"]


def test_rejected_command_reports_commands_sent_zero_and_zero_audit_events(
    tmp_path: Path, fake_moonraker: FakeMoonrakerServer
) -> None:
    fake_moonraker.route_status["/printer/gcode/script"] = 500
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_rejected_cmd_zero"
    )
    summary = pipe.run(max_layer=15)

    assert len(pipe.state["executions"]) == 1
    assert pipe.state["executions"][0].sent[0]["ok"] is False
    assert summary["commands_sent"] == 0
    assert not any(r["event"] == "command_sent" for r in pipe.audit.records())


def test_transport_failure_printer_unreachable_emits_human_flagged(
    tmp_path: Path,
    fake_moonraker: FakeMoonrakerServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dead_url = fake_moonraker.base_url
    fake_moonraker.close()

    pipe = _build_live_scripted_pipeline(
        tmp_path, dead_url, run_id="run_unreachable_capture"
    )
    with pytest.raises(MoonrakerError):
        pipe.run(max_layer=15)

    flags = _flags_from(pipe.audit.path)
    assert len(flags) == 1
    assert flags[0]["payload"]["reason_code"] == "printer_unreachable"

    # Preflight failure via CLI also records human_flagged on disk.
    monkeypatch.setenv("GBAC_MODE", "live")
    monkeypatch.setenv("MOONRAKER_URL", dead_url)
    monkeypatch.setenv("VISION_BASE_URL", "")
    monkeypatch.setenv("VISION_MODEL", "")
    monkeypatch.setenv("PLANNER_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("PLANNER_MODEL", "stub")
    rc = cli.main(
        [
            "--mode",
            "live",
            "--gcode",
            str(DETECT_GCODE),
            "--runs-dir",
            str(tmp_path / "cli_runs"),
            "--run-id",
            "run_unreachable_cli",
            "--guard-threshold",
            "0.02",
            "--max-layer",
            "15",
        ]
    )
    assert rc == 1
    cli_flags = _flags_from(tmp_path / "cli_runs" / "run_unreachable_cli" / "audit.jsonl")
    assert len(cli_flags) == 1
    assert cli_flags[0]["payload"]["reason_code"] == "printer_unreachable"


def test_transport_failure_printer_auth_error_emits_human_flagged(
    tmp_path: Path,
    fake_moonraker: FakeMoonrakerServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_moonraker.global_status = 401
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_auth_capture"
    )
    with pytest.raises(MoonrakerError):
        pipe.run(max_layer=15)

    flags = _flags_from(pipe.audit.path)
    assert len(flags) == 1
    assert flags[0]["payload"]["reason_code"] == "printer_auth_error"

    monkeypatch.setenv("GBAC_MODE", "live")
    monkeypatch.setenv("MOONRAKER_URL", fake_moonraker.base_url)
    monkeypatch.setenv("VISION_BASE_URL", "")
    monkeypatch.setenv("VISION_MODEL", "")
    monkeypatch.setenv("PLANNER_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("PLANNER_MODEL", "stub")
    rc = cli.main(
        [
            "--mode",
            "live",
            "--gcode",
            str(DETECT_GCODE),
            "--runs-dir",
            str(tmp_path / "cli_runs"),
            "--run-id",
            "run_auth_cli",
            "--guard-threshold",
            "0.02",
            "--max-layer",
            "15",
        ]
    )
    assert rc == 1
    cli_flags = _flags_from(tmp_path / "cli_runs" / "run_auth_cli" / "audit.jsonl")
    assert len(cli_flags) == 1
    assert cli_flags[0]["payload"]["reason_code"] == "printer_auth_error"


def test_transport_failure_printer_http_error_emits_human_flagged(
    tmp_path: Path,
    fake_moonraker: FakeMoonrakerServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_moonraker.global_status = 500
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_http_capture"
    )
    with pytest.raises(MoonrakerError):
        pipe.run(max_layer=15)

    flags = _flags_from(pipe.audit.path)
    assert len(flags) == 1
    assert flags[0]["payload"]["reason_code"] == "printer_http_error"

    monkeypatch.setenv("GBAC_MODE", "live")
    monkeypatch.setenv("MOONRAKER_URL", fake_moonraker.base_url)
    monkeypatch.setenv("VISION_BASE_URL", "")
    monkeypatch.setenv("VISION_MODEL", "")
    monkeypatch.setenv("PLANNER_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("PLANNER_MODEL", "stub")
    rc = cli.main(
        [
            "--mode",
            "live",
            "--gcode",
            str(DETECT_GCODE),
            "--runs-dir",
            str(tmp_path / "cli_runs"),
            "--run-id",
            "run_http_cli",
            "--guard-threshold",
            "0.02",
            "--max-layer",
            "15",
        ]
    )
    assert rc == 1
    cli_flags = _flags_from(tmp_path / "cli_runs" / "run_http_cli" / "audit.jsonl")
    assert len(cli_flags) == 1
    assert cli_flags[0]["payload"]["reason_code"] == "printer_http_error"


def test_transport_failure_readback_failed_emits_human_flagged(
    tmp_path: Path, fake_moonraker: FakeMoonrakerServer
) -> None:
    fake_moonraker.fail_query_after_gcode = 500
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_readback_fail"
    )
    with pytest.raises(MoonrakerError, match="readback"):
        pipe.run(max_layer=25)

    assert fake_moonraker.scripts == ["M221 S105", "M104 S0\nM140 S0"]
    flags = _flags_from(pipe.audit.path)
    assert len(flags) == 1
    assert flags[0]["payload"]["reason_code"] == "readback_failed"
    decisions = _decisions_from(pipe.audit.path)
    assert any(d["payload"]["reason_code"] == "readback_failed" for d in decisions)


def test_vision_and_planner_calls_both_log_model_prompt_hash_and_call_id(
    tmp_path: Path,
) -> None:
    # Intentionally omit top-level 'id' on layer 5 clean reply, return explicit id
    # on layer 15 defect reply, and test planner explicit id too -> every model call
    # in audit.jsonl must carry non-null model, prompt_hash, and call_id.
    def vis_handler(body: dict[str, Any], idx: int):
        is_clean = idx == 1
        report = {
            "assessable": True,
            "primary_class": "clean" if is_clean else "under_extrusion",
            "also_visible": [],
            "severity": "none" if is_clean else "moderate",
            "confidence": "high",
            "region": "full",
            "location": "whole part",
            "evidence": ["clean layer"] if is_clean else ["gaps between infill lines"],
            "hypotheses": [] if is_clean else ["low flow"],
            "temporal": "unknown",
            "image_limits": [],
            "summary": "Clean top layer." if is_clean else "Uniform under-extrusion.",
        }
        payload: dict[str, Any] = {
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": json.dumps(report)},
                    "finish_reason": "stop",
                }
            ]
        }
        if not is_clean:
            payload["id"] = f"vis-explicit-{idx}"
        return 200, payload

    def plan_handler(body: dict[str, Any], idx: int):
        return 200, {
            "id": f"plan-explicit-{idx}",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "decision": "plan",
                                "diagnosis": "under-extrusion",
                                "commands": ["M221 S105"],
                                "rationale": "raise flow 5 percent",
                                "needs_human": False,
                                "expected_effect": "gaps close",
                            }
                        ),
                    },
                    "finish_reason": "stop",
                }
            ],
        }

    vis_srv = _FakeModelServer(vis_handler)
    plan_srv = _FakeModelServer(plan_handler)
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
        pipe = Pipeline.build(cfg, run_id="run_call_ids")
        pipe.vision = RemoteVision(
            LLMClient(vis_srv.base_url, "vis-model", timeout_s=5.0),
            "vis-model",
            max_tokens=4096,
        )
        pipe.planner = HttpPlanner(
            LLMClient(plan_srv.base_url, "plan-model", timeout_s=5.0),
            "plan-model",
            max_tokens=4096,
        )
        pipe.run(max_layer=15)

        records = pipe.audit.records()
        vis_records = [r for r in records if r["event"] == "vision_result"]
        plan_records = [r for r in records if r["event"] == "plan_proposed"]
        assert len(vis_records) == 3
        assert len(plan_records) == 1

        for rec in vis_records:
            p = rec["payload"]
            assert p["model"] == "vis-model"
            assert p["prompt_hash"].startswith("sha256:")
            assert isinstance(p["call_id"], str) and len(p["call_id"]) > 0

        # Fallback client call_id generated for reply omitting JSON 'id', explicit preserved when present.
        assert vis_records[0]["payload"]["call_id"].startswith("call_")
        assert vis_records[1]["payload"]["call_id"] == "vis-explicit-2"
        assert plan_records[0]["payload"]["call_id"] == "plan-explicit-1"
        assert plan_records[0]["payload"]["prompt_hash"].startswith("sha256:")
        assert plan_records[0]["payload"]["model"] == "plan-model"

        exchanges = [r for r in records if r["event"] == "llm_exchange"]
        assert len(exchanges) == 4
        for ex in exchanges:
            assert ex["model"] in ("vis-model", "plan-model")
            assert ex["payload"]["call_id"]
            assert ex["payload"]["response_id"]
    finally:
        vis_srv.close()
        plan_srv.close()


def test_failed_vision_call_still_logs_non_null_call_id(tmp_path: Path) -> None:
    vis_srv = _FakeModelServer(lambda body, idx: (500, {"error": "backend failed"}))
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
        pipe = Pipeline.build(cfg, run_id="run_vis_fail_call_id")
        pipe.vision = RemoteVision(
            LLMClient(vis_srv.base_url, "vis-model", timeout_s=5.0),
            "vis-model",
            max_tokens=4096,
        )
        pipe.run(max_layer=5)

        vis_rec = next(r for r in pipe.audit.records() if r["event"] == "vision_result")
        p = vis_rec["payload"]
        assert p["status"] == "vision_failed"
        assert p["model"] == "vis-model"
        assert p["prompt_hash"].startswith("sha256:")
        assert isinstance(p["call_id"], str) and p["call_id"].startswith("call_")
    finally:
        vis_srv.close()

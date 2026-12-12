"""Tests for the real OpenAI-compatible model layer using a local http.server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from gbac import contracts
from gbac.audit import AuditLog
from gbac.capture import CaptureNode, PlaceholderFrameSource
from gbac.config import Job, RunConfig, from_env
from gbac.envelope import Envelope
from gbac.guard import ScriptedGuard
from gbac.llm import (
    LLMClient,
    LLMError,
    LLMHttpError,
    LLMParseError,
    LLMSchemaError,
    LLMTimeoutError,
)
from gbac.mock_transport import MockTransport
from gbac.moonraker import MoonrakerClient
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner, HttpPlanner
from gbac.verifier import ScriptedVerifier
from gbac.vision import CannedVision, HttpVision

ROOT = Path(__file__).resolve().parents[1]

VALID_VISION = {
    "assessable": True,
    "primary_class": "under_extrusion",
    "also_visible": [],
    "severity": "minor",
    "confidence": "high",
    "region": "center",
    "location": "top skin",
    "evidence": ["gaps between infill lines"],
    "hypotheses": ["flow too low"],
    "temporal": "new",
    "image_limits": [],
    "summary": "Mild under-extrusion at top center.",
}

VALID_PLAN = {
    "decision": "plan",
    "diagnosis": "mild under-extrusion",
    "commands": ["M221 S105"],
    "rationale": "small flow bump",
    "needs_human": False,
    "expected_effect": "gaps close within a few layers",
}


class ScriptedLLMServer:
    """In-process localhost HTTP server pretending to be /v1/chat/completions."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.handler_fn: Any = None
        self.release_hang = threading.Event()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                try:
                    parsed_body = json.loads(raw_body.decode("utf-8"))
                except ValueError:
                    parsed_body = None
                parent.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": parsed_body,
                    }
                )
                status, payload = parent.handler_fn(self.path, parsed_body, parent)
                self.send_response(status)
                if isinstance(payload, (dict, list)):
                    raw_out = json.dumps(payload).encode("utf-8")
                    self.send_header("Content-Type", "application/json")
                else:
                    raw_out = str(payload).encode("utf-8")
                    self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(raw_out)))
                self.end_headers()
                try:
                    self.wfile.write(raw_out)
                except OSError:
                    # Client may have disconnected after timeout.
                    pass

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.release_hang.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@pytest.fixture
def llm_server():
    server = ScriptedLLMServer()
    try:
        yield server
    finally:
        server.close()


def _openai_reply(content: Any) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}}]}


def test_valid_reply_sends_openai_payload_and_validates(llm_server: ScriptedLLMServer) -> None:
    llm_server.handler_fn = lambda path, body, srv: (
        200,
        _openai_reply(json.dumps(VALID_VISION)),
    )
    client = LLMClient(llm_server.base_url, timeout_s=5.0)
    reply = client.chat_json(
        model="qwen3-vl-32b-instruct",
        system_prompt="sys",
        user_text="usr",
        schema=contracts.load_schema(contracts.VISION_REPORT),
        schema_name="VisionReport",
        images=[b"jpegbytes"],
        max_tokens=512,
    )
    assert reply == VALID_VISION
    assert len(llm_server.requests) == 1
    req = llm_server.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert "authorization" not in req["headers"]
    assert req["body"]["model"] == "qwen3-vl-32b-instruct"
    assert req["body"]["temperature"] == 0
    assert req["body"]["max_tokens"] == 512
    assert req["body"]["response_format"]["type"] == "json_schema"
    assert req["body"]["messages"][1]["content"][1]["type"] == "image_url"


def test_json_schema_rejection_falls_back_to_json_object_with_local_check(
    llm_server: ScriptedLLMServer,
) -> None:
    def respond(path, body, srv):
        if body["response_format"]["type"] == "json_schema":
            return 400, {"error": {"message": "json_schema not supported"}}
        return 200, _openai_reply(json.dumps(VALID_PLAN))

    llm_server.handler_fn = respond
    client = LLMClient(llm_server.base_url, timeout_s=5.0)
    schema = contracts.load_schema(contracts.FIX_PLAN)

    first = client.chat_json(
        model="qwen4-35b-a3b",
        system_prompt="sys",
        user_text="usr",
        schema=schema,
        schema_name="FixPlanReply",
    )
    assert first == VALID_PLAN
    assert [r["body"]["response_format"]["type"] for r in llm_server.requests] == [
        "json_schema",
        "json_object",
    ]

    # Subsequent call remembers json_object fallback.
    second = client.chat_json(
        model="qwen4-35b-a3b",
        system_prompt="sys",
        user_text="usr",
        schema=schema,
        schema_name="FixPlanReply",
    )
    assert second == VALID_PLAN
    assert len(llm_server.requests) == 3
    assert llm_server.requests[2]["body"]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "status,payload",
    [
        (200, _openai_reply("not valid json {{")),
        (200, "<html>not json</html>"),
        (200, {"choices": []}),
        (200, _openai_reply(None)),
    ],
)
def test_malformed_reply_raises_parse_error(
    llm_server: ScriptedLLMServer, status: int, payload: Any
) -> None:
    llm_server.handler_fn = lambda path, body, srv: (status, payload)
    client = LLMClient(llm_server.base_url, timeout_s=5.0)
    with pytest.raises(LLMParseError):
        client.chat_json(
            model="m",
            system_prompt="sys",
            user_text="usr",
            schema=contracts.load_schema(contracts.FIX_PLAN),
            schema_name="FixPlanReply",
        )


def test_schema_violating_reply_raises_schema_error(
    llm_server: ScriptedLLMServer,
) -> None:
    bad_plan = {
        "decision": "plan",
        "diagnosis": "bad field",
        "action": "M221 S105",
        "rationale": "no",
        "needs_human": False,
        "expected_effect": "none",
    }
    llm_server.handler_fn = lambda path, body, srv: (
        200,
        _openai_reply(json.dumps(bad_plan)),
    )
    client = LLMClient(llm_server.base_url, timeout_s=5.0)
    with pytest.raises(LLMSchemaError):
        client.chat_json(
            model="m",
            system_prompt="sys",
            user_text="usr",
            schema=contracts.load_schema(contracts.FIX_PLAN),
            schema_name="FixPlanReply",
        )


def test_http_500_raises_http_error_without_retry(
    llm_server: ScriptedLLMServer,
) -> None:
    llm_server.handler_fn = lambda path, body, srv: (
        500,
        {"error": "internal server error"},
    )
    client = LLMClient(llm_server.base_url, timeout_s=5.0)
    with pytest.raises(LLMHttpError) as caught:
        client.chat_json(
            model="m",
            system_prompt="sys",
            user_text="usr",
            schema=contracts.load_schema(contracts.VISION_REPORT),
            schema_name="VisionReport",
        )
    assert caught.value.status_code == 500
    assert len(llm_server.requests) == 1


def test_hang_raises_timeout_error_without_retry(
    llm_server: ScriptedLLMServer,
) -> None:
    def hang(path, body, srv):
        srv.release_hang.wait(timeout=2.0)
        return 200, _openai_reply(json.dumps(VALID_VISION))

    llm_server.handler_fn = hang
    client = LLMClient(llm_server.base_url, timeout_s=0.15)
    with pytest.raises(LLMTimeoutError):
        client.chat_json(
            model="m",
            system_prompt="sys",
            user_text="usr",
            schema=contracts.load_schema(contracts.VISION_REPORT),
            schema_name="VisionReport",
        )
    assert len(llm_server.requests) == 1


def test_from_env_reads_vision_and_planner_settings_and_empty_key_omits_auth(
    tmp_path: Path, llm_server: ScriptedLLMServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in (
        "VISION_BASE_URL",
        "VISION_MODEL",
        "VISION_API_KEY",
        "VISION_TIMEOUT_S",
        "PLANNER_BASE_URL",
        "PLANNER_MODEL",
        "PLANNER_API_KEY",
        "PLANNER_TIMEOUT_S",
        "LLM_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                f"VISION_BASE_URL={llm_server.base_url}",
                "VISION_MODEL=test-vision-model",
                "VISION_API_KEY=",
                "VISION_TIMEOUT_S=12",
                f"PLANNER_BASE_URL={llm_server.base_url}/v1",
                "PLANNER_MODEL=test-planner-model",
                "PLANNER_API_KEY=planner-secret",
                "PLANNER_TIMEOUT_S=15",
            ]
        ),
        encoding="utf-8",
    )

    cfg = from_env(env_file)
    assert cfg.vision.timeout_s == 12.0
    assert cfg.planner.timeout_s == 15.0

    def respond(path, body, srv):
        if body["model"] == "test-vision-model":
            return 200, _openai_reply(json.dumps(VALID_VISION))
        return 200, _openai_reply(json.dumps(VALID_PLAN))

    llm_server.handler_fn = respond
    vision = HttpVision.from_env(env_file)
    planner = HttpPlanner.from_env(env_file)

    class Bundle:
        layer = 20
        top_bytes = b"img"
        front_bytes = b""

    res = vision.analyse(Bundle(), cfg.job)
    assert res.parse_ok is True
    assert res.model == "test-vision-model"
    assert "authorization" not in llm_server.requests[0]["headers"]

    plan = planner.plan(
        {
            "layer": 20,
            "job": cfg.job.to_dict(),
            "constraints": {"fix_layer": 25},
        }
    )
    assert plan.commands == ("M221 S105",)
    assert plan.model == "test-planner-model"
    assert llm_server.requests[1]["headers"]["authorization"] == "Bearer planner-secret"


def test_default_timeouts_are_20s() -> None:
    cfg = RunConfig()
    assert cfg.vision.timeout_s == 20.0
    assert cfg.planner.timeout_s == 20.0


def test_pipeline_turns_vision_failure_into_unassessable_and_escalates(
    tmp_path: Path, llm_server: ScriptedLLMServer
) -> None:
    llm_server.handler_fn = lambda path, body, srv: (
        200,
        _openai_reply(json.dumps({"assessable": True, "primary_class": "bad_enum"})),
    )
    config = RunConfig(
        mode="dryrun",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    client = MoonrakerClient(MockTransport())
    pipeline = Pipeline(
        config,
        client=client,
        capture=CaptureNode(
            client,
            PlaceholderFrameSource(),
            runs_dir=config.runs_dir,
            run_id="run_vis_err",
            mode="dryrun",
        ),
        vision=HttpVision(
            LLMClient(llm_server.base_url, timeout_s=5.0), "vision-test"
        ),
        planner=CannedPlanner(ROOT / "fixtures" / "canned_plan.json"),
        verifier=ScriptedVerifier("better"),
        audit=AuditLog(tmp_path / "runs" / "run_vis_err" / "audit.jsonl", "run_vis_err", "dryrun"),
        envelope=Envelope.load(config.envelope_path),
        run_id="run_vis_err",
    )

    out = pipeline.inspect(20)
    assert out["gate"]["tests"]["assessable"] is False
    assert out["gate"]["route"] == "escalate"
    assert pipeline.state["vision"][20].assessable is False
    assert len(pipeline.state["human_flags"]) == 1
    assert pipeline.client.transport.scripts == []


@pytest.mark.parametrize(
    "server_mode",
    ["malformed", "schema", "http_500", "hang"],
)
def test_pipeline_turns_planner_errors_into_escalation_without_crashing(
    tmp_path: Path, llm_server: ScriptedLLMServer, server_mode: str
) -> None:
    def respond(path, body, srv):
        if server_mode == "malformed":
            return 200, _openai_reply("not json")
        if server_mode == "schema":
            return 200, _openai_reply(json.dumps({"decision": "plan", "action": "M221 S105"}))
        if server_mode == "http_500":
            return 500, {"error": "boom"}
        srv.release_hang.wait(timeout=2.0)
        return 200, _openai_reply(json.dumps(VALID_PLAN))

    llm_server.handler_fn = respond
    config = RunConfig(
        mode="dryrun",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    client = MoonrakerClient(MockTransport())
    pipeline = Pipeline(
        config,
        client=client,
        capture=CaptureNode(
            client,
            PlaceholderFrameSource(),
            runs_dir=config.runs_dir,
            run_id="run_plan_err",
            mode="dryrun",
        ),
        vision=CannedVision(ROOT / "fixtures" / "canned_vision.json"),
        planner=HttpPlanner(
            LLMClient(llm_server.base_url, timeout_s=0.15), "planner-test"
        ),
        verifier=ScriptedVerifier("better"),
        audit=AuditLog(tmp_path / "runs" / "run_plan_err" / "audit.jsonl", "run_plan_err", "dryrun"),
        envelope=Envelope.load(config.envelope_path),
        run_id="run_plan_err",
    )

    pipeline.inspect(20)
    assert len(pipeline.state["human_flags"]) == 1
    assert pipeline.client.transport.scripts == []
    assert any(
        d.next == "human" and d.reason_code == "uncertain_escalate"
        for d in pipeline.state["decisions"]
    )


def test_mock_mode_still_uses_canned_fixtures_even_when_urls_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VISION_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("PLANNER_BASE_URL", "http://127.0.0.1:9")
    cfg = from_env(None)
    cfg = RunConfig(
        mode="mock",
        job=cfg.job,
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
        vision=cfg.vision,
        planner=cfg.planner,
    )
    pipeline = Pipeline.build(cfg, run_id="run_mock_check")
    assert isinstance(pipeline.vision, CannedVision)
    assert isinstance(pipeline.planner, CannedPlanner)
    summary = pipeline.run(max_layer=30)
    assert summary["commands_sent"] == 1
    assert summary["verifies"] == ["better"]


def test_vision_valid_response_and_audit_log_omits_image_bytes(
    tmp_path: Path, llm_server: ScriptedLLMServer
) -> None:
    llm_server.handler_fn = lambda path, body, srv: (
        200,
        _openai_reply(json.dumps(VALID_VISION)),
    )
    config = RunConfig(
        mode="dryrun",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    client = MoonrakerClient(MockTransport())
    pipeline = Pipeline(
        config,
        client=client,
        capture=CaptureNode(
            client,
            PlaceholderFrameSource(),
            runs_dir=config.runs_dir,
            run_id="run_vis_ok",
            mode="dryrun",
        ),
        vision=HttpVision(
            LLMClient(llm_server.base_url, "vision-test", timeout_s=5.0),
            "vision-test",
        ),
        planner=CannedPlanner(ROOT / "fixtures" / "canned_plan.json"),
        verifier=ScriptedVerifier("better"),
        audit=AuditLog(
            tmp_path / "runs" / "run_vis_ok" / "audit.jsonl", "run_vis_ok", "dryrun"
        ),
        envelope=Envelope.load(config.envelope_path),
        run_id="run_vis_ok",
    )

    pipeline.inspect(20)
    assert pipeline.state["vision"][20].parse_ok is True
    assert pipeline.state["vision"][20].assessable is True

    exchanges = [
        rec for rec in pipeline.audit.records() if rec["event"] == "llm_exchange"
    ]
    assert len(exchanges) == 1
    req_msgs = exchanges[0]["payload"]["request"]["messages"]
    image_part = req_msgs[1]["content"][1]
    assert image_part["image_url"]["url"] == "<omitted_image_bytes>"
    assert json.loads(exchanges[0]["payload"]["raw_response"])["choices"][0]["message"]["content"]


def test_vision_malformed_repairs_on_second_try(
    llm_server: ScriptedLLMServer,
) -> None:
    bad_partial = json.dumps({"assessable": True, "primary_class": "under_extrusion"})

    def respond(path, body, srv):
        if len(srv.requests) == 1:
            return 200, _openai_reply(bad_partial)
        return 200, _openai_reply(json.dumps(VALID_VISION))

    llm_server.handler_fn = respond
    vision = HttpVision(
        LLMClient(llm_server.base_url, "vision-test", timeout_s=5.0), "vision-test"
    )

    class Bundle:
        layer = 20
        top_bytes = b"imgbytes"
        front_bytes = b""

    res = vision.analyse(Bundle(), Job.load(ROOT / "configs" / "job.example.json"))
    assert res.parse_ok is True
    assert res.assessable is True
    assert res.failure_reason is None
    assert len(llm_server.requests) == 2

    # Second request must include raw output and validation error.
    repair_messages = llm_server.requests[1]["body"]["messages"]
    assert repair_messages[2]["role"] == "assistant"
    assert bad_partial in repair_messages[2]["content"]
    assert repair_messages[3]["role"] == "user"
    assert bad_partial in repair_messages[3]["content"]
    assert "VisionReport" in repair_messages[3]["content"]


def test_vision_malformed_fails_after_one_repair_and_gate_escalates(
    tmp_path: Path, llm_server: ScriptedLLMServer
) -> None:
    # Partially valid object missing required fields must never be accepted.
    bad_partial = json.dumps({"assessable": True, "primary_class": "clean"})
    llm_server.handler_fn = lambda path, body, srv: (200, _openai_reply(bad_partial))

    config = RunConfig(
        mode="dryrun",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    client = MoonrakerClient(MockTransport())
    pipeline = Pipeline(
        config,
        client=client,
        capture=CaptureNode(
            client,
            PlaceholderFrameSource(),
            runs_dir=config.runs_dir,
            run_id="run_vis_fail",
            mode="dryrun",
        ),
        vision=HttpVision(
            LLMClient(llm_server.base_url, "vision-test", timeout_s=5.0),
            "vision-test",
        ),
        planner=CannedPlanner(ROOT / "fixtures" / "canned_plan.json"),
        verifier=ScriptedVerifier("better"),
        audit=AuditLog(
            tmp_path / "runs" / "run_vis_fail" / "audit.jsonl", "run_vis_fail", "dryrun"
        ),
        envelope=Envelope.load(config.envelope_path),
        run_id="run_vis_fail",
    )

    out = pipeline.inspect(20)
    # Exactly 1 initial + 1 repair attempt (no retake loop).
    assert len(llm_server.requests) == 2
    assert pipeline.state["vision"][20].parse_ok is False
    assert pipeline.state["vision"][20].assessable is False
    assert pipeline.state["vision"][20].failure_reason == "vision_repair_failed"
    assert out["gate"]["route"] == "escalate"
    assert out["gate"]["reason"] == "vision_repair_failed"
    assert len(pipeline.state["human_flags"]) == 1

    exchanges = [
        rec for rec in pipeline.audit.records() if rec["event"] == "llm_exchange"
    ]
    assert len(exchanges) == 2


@pytest.mark.parametrize(
    "bad_commands",
    [
        ["G28"],
        ["M221 S105", "M220 S95"],
    ],
)
def test_planner_rejects_out_of_allowlist_and_multi_action_client_side(
    tmp_path: Path, llm_server: ScriptedLLMServer, bad_commands: list[str]
) -> None:
    bad_reply = {
        "decision": "plan",
        "diagnosis": "fix",
        "commands": bad_commands,
        "rationale": "adjust",
        "needs_human": False,
        "expected_effect": "better",
    }
    llm_server.handler_fn = lambda path, body, srv: (
        200,
        _openai_reply(json.dumps(bad_reply)),
    )
    config = RunConfig(
        mode="dryrun",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
    )
    client = MoonrakerClient(MockTransport())
    pipeline = Pipeline(
        config,
        client=client,
        capture=CaptureNode(
            client,
            PlaceholderFrameSource(),
            runs_dir=config.runs_dir,
            run_id="run_plan_reject",
            mode="dryrun",
        ),
        vision=CannedVision(ROOT / "fixtures" / "canned_vision.json"),
        planner=HttpPlanner(
            LLMClient(llm_server.base_url, "planner-test", timeout_s=5.0),
            "planner-test",
        ),
        verifier=ScriptedVerifier("better"),
        guard=ScriptedGuard(),
        audit=AuditLog(
            tmp_path / "runs" / "run_plan_reject" / "audit.jsonl",
            "run_plan_reject",
            "dryrun",
        ),
        envelope=Envelope.load(config.envelope_path),
        run_id="run_plan_reject",
    )

    pipeline.inspect(20)
    # Must fail client-side in HttpPlanner before ever reaching the validator.
    assert len(pipeline.state["validations"]) == 0
    assert pipeline.client.transport.scripts == []
    assert len(pipeline.state["human_flags"]) == 1

    sent_payload = json.loads(
        llm_server.requests[0]["body"]["messages"][1]["content"]
    )
    assert sent_payload["allowlist"] == ["M104", "M220", "M221", "SET_GCODE_OFFSET"]

    exchanges = [
        rec for rec in pipeline.audit.records() if rec["event"] == "llm_exchange"
    ]
    assert len(exchanges) == 1
    assert exchanges[0]["payload"]["raw_response"]


def test_client_timeout_and_retries_against_local_server(
    tmp_path: Path, llm_server: ScriptedLLMServer
) -> None:
    def hang(path, body, srv):
        srv.release_hang.wait(timeout=2.0)
        return 200, _openai_reply(json.dumps(VALID_VISION))

    llm_server.handler_fn = hang
    client = LLMClient(
        llm_server.base_url, "vision-test", timeout_s=0.1, retries=1
    )
    vision = HttpVision(client, "vision-test")

    class Bundle:
        layer = 20
        top_bytes = b"img"
        front_bytes = b""

    res = vision.analyse(Bundle(), Job.load(ROOT / "configs" / "job.example.json"))
    assert res.parse_ok is False
    assert res.assessable is False
    assert res.failure_reason == "vision_timeout"
    assert len(llm_server.requests) == 2


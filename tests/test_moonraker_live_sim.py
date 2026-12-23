"""End-to-end live-mode simulation tests against a local fake Moonraker server.

Uses Python stdlib ThreadingHTTPServer only (no printer, no real model calls, no
changes to gbac/ source, guard, verifier, envelope, schemas, or existing tests).
"""

from __future__ import annotations

import copy
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from gbac import cli
from gbac.config import Job, ModelConfig, RunConfig
from gbac.guard import MeasurementGuard
from gbac.mock_transport import _default_status
from gbac.moonraker import HttpTransport, MoonrakerError, STATE_OBJECTS
from gbac.pipeline import Pipeline
from gbac.planner import CannedPlanner
from gbac.verifier import DifferenceVerifier
from gbac.vision import ScriptedVision

ROOT = Path(__file__).resolve().parents[1]
DETECT_GCODE = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
_PARAM = re.compile(r"^([A-Za-z])={0,1}([-+]?[0-9]*\.?[0-9]+)$")


class FakeMoonrakerServer:
    """Simulated Moonraker REST endpoint bundle matching Klipper/Moonraker JSON."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.status: dict[str, Any] = copy.deepcopy(_default_status())
        self.status["print_stats"]["filename"] = "calibration_cube.gcode"
        self.status["print_stats"]["info"] = {"current_layer": 5, "total_layer": 250}
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.scripts: list[str] = []
        self.global_status: int | None = None
        self.route_status: dict[str, int] = {}
        self.fail_query_after_gcode: int | None = None
        self._closed = False
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                path_only = self.path.split("?", 1)[0]
                with outer._lock:
                    outer.requests.append(("GET", self.path, None))
                    fault = outer._fault_for("GET", path_only)
                    if fault is not None:
                        self._send_json(
                            fault,
                            {"error": {"code": fault, "message": f"injected {fault}"}},
                        )
                        return
                    if path_only == "/printer/info":
                        self._send_json(
                            200,
                            {
                                "result": {
                                    "state": "ready",
                                    "state_message": "Printer is ready",
                                    "klippy_state": "ready",
                                    "hostname": "neptune4pro-sim",
                                    "software_version": "v0.12.0-sim",
                                }
                            },
                        )
                        return
                    if path_only == "/printer/objects/list":
                        self._send_json(
                            200,
                            {
                                "result": {
                                    "objects": [
                                        "webhooks",
                                        "configfile",
                                        "mcu",
                                        *STATE_OBJECTS,
                                    ]
                                }
                            },
                        )
                        return
                    if path_only == "/printer/objects/query":
                        query = self.path.split("?", 1)[1] if "?" in self.path else ""
                        wanted = [part.split("[", 1)[0] for part in query.split("&") if part]
                        snapshot = {
                            name: copy.deepcopy(outer.status[name])
                            for name in wanted
                            if name in outer.status
                        }
                        self._send_json(
                            200,
                            {
                                "result": {
                                    "eventtime": 1765339204.318,
                                    "status": snapshot,
                                }
                            },
                        )
                        return
                self._send_json(
                    404, {"error": {"code": 404, "message": f"unknown GET {self.path}"}}
                )

            def do_POST(self) -> None:
                path_only = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else ""
                body: dict[str, Any] | None = json.loads(raw_body) if raw_body else None

                with outer._lock:
                    outer.requests.append(("POST", self.path, body))
                    fault = outer._fault_for("POST", path_only)
                    if fault is not None:
                        self._send_json(
                            fault,
                            {"error": {"code": fault, "message": f"injected {fault}"}},
                        )
                        return
                    if path_only == "/printer/gcode/script":
                        script = str((body or {}).get("script", ""))
                        outer.scripts.append(script)
                        for line in script.splitlines():
                            outer._apply_gcode(line)
                        self._send_json(200, {"result": "ok"})
                        return
                    if path_only == "/printer/print/resume":
                        outer.status["pause_resume"]["is_paused"] = False
                        outer.status["print_stats"]["state"] = "printing"
                        self._send_json(200, {"result": "ok"})
                        return
                    if path_only == "/printer/print/pause":
                        outer.status["pause_resume"]["is_paused"] = True
                        outer.status["print_stats"]["state"] = "paused"
                        self._send_json(200, {"result": "ok"})
                        return
                    if path_only == "/printer/print/cancel":
                        outer.status["print_stats"]["state"] = "cancelled"
                        self._send_json(200, {"result": "ok"})
                        return
                self._send_json(
                    404, {"error": {"code": 404, "message": f"unknown POST {self.path}"}}
                )

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _fault_for(self, method: str, path_only: str) -> int | None:
        if self.global_status is not None:
            return self.global_status
        if path_only in self.route_status:
            return self.route_status[path_only]
        if (
            method == "GET"
            and path_only == "/printer/objects/query"
            and self.fail_query_after_gcode is not None
            and len(self.scripts) >= 1
        ):
            return self.fail_query_after_gcode
        return None

    def _apply_gcode(self, line: str) -> None:
        tokens = line.split()
        if not tokens:
            return
        family = tokens[0].upper()
        params: dict[str, float] = {}
        for token in tokens[1:]:
            match = _PARAM.match(token)
            if match:
                params[match.group(1).upper()] = float(match.group(2))
        gcode_move = self.status["gcode_move"]
        if family == "M221" and "S" in params:
            gcode_move["extrude_factor"] = round(params["S"] / 100.0, 4)
        elif family == "M220" and "S" in params:
            gcode_move["speed_factor"] = round(params["S"] / 100.0, 4)
        elif family == "M104" and "S" in params:
            self.status["extruder"]["target"] = params["S"]
        elif family == "SET_GCODE_OFFSET":
            if "Z" in params:
                gcode_move["homing_origin"][2] = params["Z"]
            elif "Z_ADJUST" in params:
                gcode_move["homing_origin"][2] = round(
                    gcode_move["homing_origin"][2] + params["Z_ADJUST"], 4
                )

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._server.shutdown()
            self._server.server_close()


@pytest.fixture()
def fake_moonraker() -> FakeMoonrakerServer:
    srv = FakeMoonrakerServer()
    try:
        yield srv
    finally:
        srv.close()


def _live_config(tmp_path: Path, base_url: str) -> RunConfig:
    from gbac.config import Endpoint

    return RunConfig(
        mode="live",
        endpoint=Endpoint(url=base_url, timeout_s=2.0),
        job=Job.load(ROOT / "configs" / "job.example.json"),
        gcode_path=DETECT_GCODE,
        runs_dir=tmp_path / "runs",
        envelope_path=ROOT / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
        guard_threshold=0.02,
        vision_model="",
        planner_model="stub",
        llm_base_url=None,
        vision=ModelConfig(base_url=None, model=""),
        planner=ModelConfig(base_url="http://127.0.0.1:9", model="stub"),
    )


def _build_live_scripted_pipeline(
    tmp_path: Path, base_url: str, *, run_id: str
) -> Pipeline:
    cfg = _live_config(tmp_path, base_url)
    pipe = Pipeline.build(cfg, run_id=run_id)
    assert isinstance(pipe.client.transport, HttpTransport)
    assert isinstance(pipe.guard, MeasurementGuard)
    assert isinstance(pipe.verifier, DifferenceVerifier)
    pipe.vision = ScriptedVision(ROOT / "fixtures" / "canned_vision.json")
    pipe.planner = CannedPlanner(ROOT / "fixtures" / "canned_plan.json")
    return pipe


def test_live_mode_end_to_end_via_http_transport(
    tmp_path: Path, fake_moonraker: FakeMoonrakerServer
) -> None:
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_live_sim_e2e"
    )
    info = pipe.client.assert_ready()
    assert info["state"] == "ready"
    pipe.client.assert_objects()

    summary = pipe.run(max_layer=15)

    assert summary["mode"] == "live"
    assert summary["transport"] == "http"
    assert summary["guard_blocks"] == 0
    assert summary["plans_proposed"] == 1
    assert summary["plans_allowed"] == 1
    assert summary["commands_sent"] == 1
    assert summary["human_flags"] == 0
    assert summary["safety_flags"] == []

    # Real HTTP endpoints hit and script applied + read back over HttpTransport.
    seen_paths = [path.split("?", 1)[0] for _method, path, _body in fake_moonraker.requests]
    assert "/printer/info" in seen_paths
    assert "/printer/objects/list" in seen_paths
    assert "/printer/objects/query" in seen_paths
    assert "/printer/gcode/script" in seen_paths
    assert "/printer/print/resume" in seen_paths
    assert fake_moonraker.scripts == ["M221 S105"]
    assert fake_moonraker.status["gcode_move"]["extrude_factor"] == pytest.approx(1.05)

    records = pipe.audit.records()
    events = [(r["layer"], r["event"]) for r in records]
    assert (15, "guard_passed") in events
    assert (15, "plan_proposed") in events
    assert (15, "command_validated") in events
    assert (15, "command_sent") in events

    val = next(r for r in records if r["layer"] == 15 and r["event"] == "command_validated")
    assert val["payload"]["allowed"] is True
    assert [c["raw"] for c in val["payload"]["commands"]] == ["M221 S105"]
    assert pipe.state["validations"][0].approved_commands == ("M221 S105",)
    assert pipe.state["executions"][0].readback["extrude_factor"] == pytest.approx(1.05)


def test_live_mode_401_auth_required_escalates_with_zero_commands(
    tmp_path: Path,
    fake_moonraker: FakeMoonrakerServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Command dispatch returns 401 -> Executor fails closed, pipeline escalates via safety_flag.
    fake_moonraker.route_status["/printer/gcode/script"] = 401
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_live_401_dispatch"
    )
    summary = pipe.run(max_layer=20)

    assert len(pipe.state["executions"]) == 1
    assert pipe.state["executions"][0].all_ok is False
    assert all(not item["ok"] for item in pipe.state["executions"][0].sent)
    assert fake_moonraker.scripts == []
    assert summary["human_flags"] >= 1
    assert "send_failed_at_layer_15" in summary["safety_flags"]
    records = pipe.audit.records()
    assert not any(r["event"] == "command_sent" for r in records)
    assert any(r["event"] == "human_flagged" for r in records)
    assert any(
        r["event"] == "supervisor_decision"
        and r["payload"]["next"] == "human"
        and r["payload"]["reason_code"] == "safety_flag"
        for r in records
    )

    # Preflight / global 401 -> CLI stops cleanly before any command is dispatched.
    fake_moonraker.route_status.clear()
    fake_moonraker.requests.clear()
    fake_moonraker.global_status = 401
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
            str(tmp_path / "runs_cli_401"),
            "--guard-threshold",
            "0.02",
            "--max-layer",
            "15",
        ]
    )
    assert rc == 1
    assert fake_moonraker.scripts == []
    assert not any(path == "/printer/gcode/script" for _, path, _ in fake_moonraker.requests)


def test_live_mode_500_server_error_escalates_with_zero_commands(
    tmp_path: Path,
    fake_moonraker: FakeMoonrakerServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_moonraker.route_status["/printer/gcode/script"] = 500
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_live_500_dispatch"
    )
    summary = pipe.run(max_layer=20)

    assert len(pipe.state["executions"]) == 1
    assert pipe.state["executions"][0].all_ok is False
    assert all(not item["ok"] for item in pipe.state["executions"][0].sent)
    assert fake_moonraker.scripts == []
    assert summary["human_flags"] >= 1
    assert "send_failed_at_layer_15" in summary["safety_flags"]
    records = pipe.audit.records()
    assert not any(r["event"] == "command_sent" for r in records)
    assert any(r["event"] == "human_flagged" for r in records)

    fake_moonraker.route_status.clear()
    fake_moonraker.requests.clear()
    fake_moonraker.global_status = 500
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
            str(tmp_path / "runs_cli_500"),
            "--guard-threshold",
            "0.02",
            "--max-layer",
            "15",
        ]
    )
    assert rc == 1
    assert fake_moonraker.scripts == []
    assert not any(path == "/printer/gcode/script" for _, path, _ in fake_moonraker.requests)


def test_live_mode_server_unreachable_stops_with_zero_commands(
    tmp_path: Path,
    fake_moonraker: FakeMoonrakerServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dead_url = fake_moonraker.base_url
    fake_moonraker.close()

    pipe = _build_live_scripted_pipeline(
        tmp_path, dead_url, run_id="run_live_unreachable"
    )
    with pytest.raises(MoonrakerError, match="failed"):
        pipe.run(max_layer=15)
    assert fake_moonraker.scripts == []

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
            str(tmp_path / "runs_cli_unreachable"),
            "--guard-threshold",
            "0.02",
            "--max-layer",
            "15",
        ]
    )
    assert rc == 1
    assert fake_moonraker.scripts == []


def test_live_mode_command_accepted_then_readback_fails_stops_no_second_command(
    tmp_path: Path, fake_moonraker: FakeMoonrakerServer
) -> None:
    fake_moonraker.fail_query_after_gcode = 500
    pipe = _build_live_scripted_pipeline(
        tmp_path, fake_moonraker.base_url, run_id="run_live_readback_fail"
    )

    with pytest.raises(MoonrakerError, match="returned 500"):
        pipe.run(max_layer=25)

    # First command was accepted by Moonraker, readback immediately failed, and no
    # second fix or rollback command was sent; only safe heaters-off ran on abort.
    assert fake_moonraker.scripts == ["M221 S105", "M104 S0\nM140 S0"]
    gcode_posts = [
        body for method, path, body in fake_moonraker.requests
        if method == "POST" and path == "/printer/gcode/script"
    ]
    assert len(gcode_posts) == 2

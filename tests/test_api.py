"""Tests for rasterized frame persistence and the read-only local run API."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

from gbac.api import (
    _runtime_provenance,
    compute_accuracy,
    create_server,
    get_run_detail,
    list_runs,
)
from gbac.config import Job, RunConfig
from gbac.pipeline import Pipeline
from gbac.vision import CannedVision

ROOT = Path(__file__).resolve().parents[1]


def _write_audit(run_dir: Path, events: list[dict]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(event) for event in events]
    (run_dir / "audit.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_png_bytes(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("L", (45, 45), color=180)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    path.write_bytes(data)
    return data


def _http_get_json(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _http_request(url: str, *, method: str) -> tuple[int, bytes, str]:
    req = urllib.request.Request(
        url,
        method=method,
        data=b"{}" if method in {"POST", "PUT", "PATCH"} else None,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get("Content-Type", "")


def _sample_events(run_id: str, *, frames_recorded: bool = False) -> list[dict]:
    return [
        {
            "ts": "2026-12-11T04:51:17Z",
            "run_id": run_id,
            "layer": 20,
            "stage": "capture",
            "event": "layer_captured",
            "mode": "mock",
            "payload": {
                "run_id": run_id,
                "layer": 20,
                "captured_at": "2026-12-11T04:51:17Z",
                "mode": "mock",
                "images": {
                    "top": {
                        "path": f"runs/{run_id}/frames/20.png" if frames_recorded else None,
                        "bytes": 1234 if frames_recorded else 0,
                        "status": "present" if frames_recorded else "not_recorded",
                        "source": "raster" if frames_recorded else "none",
                    }
                },
                "state": {
                    "print_time": 120.5,
                    "hotend_temperature": 205.0,
                    "hotend_target": 205.0,
                    "extrude_factor": 1.0,
                    "speed_factor": 1.0,
                    "z_offset_mm": 0.0,
                },
            },
        },
        {
            "ts": "2026-12-11T04:51:18Z",
            "run_id": run_id,
            "layer": 20,
            "stage": "vision",
            "event": "vision_result",
            "model": "canned",
            "mode": "mock",
            "payload": {
                "layer": 20,
                "model": "canned",
                "parse_ok": True,
                "parse_error": None,
                "failure_reason": None,
                "latency_ms": 140,
                "report": {
                    "assessable": True,
                    "primary_class": "under_extrusion",
                    "region": "center",
                    "severity": "minor",
                    "confidence": "high",
                },
            },
        },
        {
            "ts": "2026-12-11T04:51:18Z",
            "run_id": run_id,
            "layer": 20,
            "stage": "gate",
            "event": "gate_verdict",
            "mode": "mock",
            "payload": {"layer": 20, "route": "plan", "defect_class": "under_extrusion"},
        },
        {
            "ts": "2026-12-11T04:51:19Z",
            "run_id": run_id,
            "layer": 20,
            "stage": "planner",
            "event": "plan_proposed",
            "model": "canned",
            "mode": "mock",
            "payload": {
                "plan_id": "plan_0020_1",
                "layer": 20,
                "decision": "plan",
                "commands": ["M221 S105"],
                "rationale": "Increase flow slightly",
                "fix_layer": 25,
                "model": "canned",
            },
        },
        {
            "ts": "2026-12-11T04:51:19Z",
            "run_id": run_id,
            "layer": 20,
            "stage": "validator",
            "event": "command_validated",
            "mode": "mock",
            "payload": {
                "plan_id": "plan_0020_1",
                "layer": 20,
                "allowed": True,
                "failed_rule": None,
                "failed_reason": None,
            },
        },
        {
            "ts": "2026-12-11T04:51:20Z",
            "run_id": run_id,
            "layer": 20,
            "stage": "executor",
            "event": "command_sent",
            "mode": "mock",
            "payload": {"command": "M221 S105", "ok": True},
        },
        {
            "ts": "2026-12-11T04:51:25Z",
            "run_id": run_id,
            "layer": 25,
            "stage": "capture",
            "event": "layer_captured",
            "mode": "mock",
            "payload": {
                "run_id": run_id,
                "layer": 25,
                "captured_at": "2026-12-11T04:51:25Z",
                "mode": "mock",
                "images": {
                    "top": {
                        "path": None,
                        "bytes": 0,
                        "status": "not_recorded",
                        "source": "none",
                    }
                },
                "state": None,
            },
        },
        {
            "ts": "2026-12-11T04:51:26Z",
            "run_id": run_id,
            "layer": 25,
            "stage": "verifier",
            "event": "fix_verified",
            "mode": "mock",
            "payload": {
                "plan_id": "plan_0020_1",
                "layer": 25,
                "before_layer": 20,
                "after_layer": 25,
                "verdict": "better",
                "score": None,
                "tolerance_used": "scripted",
                "reason": "mocked",
                "defect_class": "under_extrusion",
                "region": "center",
            },
        },
        {
            "ts": "2026-12-11T04:51:30Z",
            "run_id": run_id,
            "layer": None,
            "stage": "supervisor",
            "event": "run_finished",
            "mode": "mock",
            "payload": {
                "run_id": run_id,
                "frames_recorded": frames_recorded,
                "layers_inspected": [20, 25],
                "human_flags": 0,
                "safety_flags": [],
            },
        },
    ]


def test_list_runs_and_run_detail_preserve_missing_fields(tmp_path: Path) -> None:
    run_id = "run_20261211T045117_sample"
    run_dir = tmp_path / run_id
    _write_audit(run_dir, _sample_events(run_id, frames_recorded=False))

    runs = list_runs(tmp_path)
    assert len(runs) == 1
    assert runs[0]["run_id"] == run_id
    assert runs[0]["defect_classes"] == ["under_extrusion"]
    assert runs[0]["final_outcome"] == "completed"
    assert runs[0]["layer_count"] == 2
    assert runs[0]["frames_recorded"] is False
    assert runs[0]["has_ground_truth"] is False

    detail = get_run_detail(tmp_path, run_id)
    assert detail["frames_recorded"] is False
    layer20 = next(item for item in detail["layers"] if item["layer"] == 20)
    assert layer20["frame"]["available"] is False
    assert layer20["frame"]["url"] is None
    assert layer20["frame"]["status"] == "not_recorded"
    assert layer20["vision"]["defect_class"] == "under_extrusion"
    assert layer20["plan"]["commands"] == ["M221 S105"]
    assert layer20["command_sent"] == ["M221 S105"]

    layer25 = next(item for item in detail["layers"] if item["layer"] == 25)
    assert layer25["verifier"]["score"] is None
    assert layer25["printer_state"] is None

    assert len(detail["logs"]) == 9
    assert detail["logs"][0]["tag"] == "CAM"
    assert detail["logs"][1]["tag"] == "VLM"
    assert detail["logs"][5]["tag"] == "CMD"
    assert "M221 S105" in detail["logs"][5]["message"]
    assert detail["logs"][-1]["tag"] == "INFO"


def test_rasterizer_pipeline_writes_byte_identical_png_for_vision_and_api(
    tmp_path: Path,
) -> None:
    gcode_file = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
    empty_frames = tmp_path / "empty_frames"
    empty_frames.mkdir()
    runs_dir = tmp_path / "runs"

    config = RunConfig(
        mode="mock",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        frames_dir=empty_frames,
        gcode_path=gcode_file,
        runs_dir=runs_dir,
        envelope_path=ROOT / "configs" / "envelope.json",
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    run_id = "run_raster_real"
    pipeline = Pipeline.build(config, run_id=run_id)

    vision_seen_bytes: dict[int, bytes] = {}
    base_vision = CannedVision(ROOT / "fixtures" / "canned_vision.json")

    class SpyVision:
        model = "spy-canned"

        def analyse(self, bundle, job=None):
            vision_seen_bytes[bundle.layer] = bundle.top_bytes
            return base_vision.analyse(bundle, job)

    pipeline.vision = SpyVision()
    summary = pipeline.run(max_layer=20)

    assert summary["frames_recorded"] is True
    assert summary["layers_inspected"] == [5, 10, 15, 20]

    server = create_server(runs_dir, port=0)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://{host}:{port}"

    try:
        sizes: set[tuple[int, int]] = set()
        for layer in (5, 10, 15, 20):
            disk_path = runs_dir / run_id / "frames" / f"{layer}.png"
            assert disk_path.is_file()
            disk_bytes = disk_path.read_bytes()
            assert disk_bytes.startswith(b"\x89PNG\r\n\x1a\n")

            with Image.open(io.BytesIO(disk_bytes)) as img:
                assert img.mode == "L"
                sizes.add(img.size)

            status, served_bytes, content_type = _http_request(
                f"{base}/api/runs/{run_id}/frames/{layer}.png", method="GET"
            )
            assert status == 200
            assert content_type.startswith("image/png")
            # Byte-for-byte identity across vision input, saved PNG, and served PNG.
            assert vision_seen_bytes[layer] == disk_bytes
            assert served_bytes == disk_bytes

        # Fixed job-wide dimensions across every inspected layer.
        assert len(sizes) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_job_without_extrusion_path_writes_no_frames_and_api_returns_404(
    tmp_path: Path,
) -> None:
    empty_frames = tmp_path / "empty_frames"
    empty_frames.mkdir()
    travel_only_gcode = tmp_path / "no_extrude.gcode"
    travel_only_gcode.write_text(";LAYER_CHANGE\nG0 X10 Y10 F3000\nG0 X20 Y20\n", encoding="utf-8")

    runs_dir = tmp_path / "runs"
    for idx, gcode in enumerate((None, travel_only_gcode)):
        run_id = f"run_no_path_{idx}"
        config = RunConfig(
            mode="mock",
            job=Job.load(ROOT / "configs" / "job.example.json"),
            frames_dir=empty_frames,
            gcode_path=gcode,
            runs_dir=runs_dir,
            envelope_path=ROOT / "configs" / "envelope.json",
            inspect_every_layers=5,
        )
        summary = Pipeline.build(config, run_id=run_id).run(max_layer=5)
        assert summary["frames_recorded"] is False
        assert not (runs_dir / run_id / "frames").exists()
        assert list((runs_dir / run_id).glob("*.jpg")) == []

    server = create_server(runs_dir, port=0)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://{host}:{port}"

    try:
        status, runs_payload = _http_get_json(f"{base}/api/runs")
        assert status == 200
        assert all(item["frames_recorded"] is False for item in runs_payload["runs"])

        status, err_payload = _http_get_json(f"{base}/api/runs/run_no_path_0/frames/5.png")
        assert status == 404
        assert err_payload["error"] == "frame_not_recorded"
        assert err_payload["frames_recorded"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_accuracy_empty_state_never_infers_ground_truth(tmp_path: Path) -> None:
    run_id = "run_no_gt"
    _write_audit(tmp_path / run_id, _sample_events(run_id))

    accuracy = compute_accuracy(tmp_path)
    assert accuracy["has_ground_truth"] is False
    assert accuracy["runs_total"] == 1
    assert accuracy["runs_with_ground_truth"] == 0
    assert accuracy["classes"] == []


def test_accuracy_with_ground_truth_manifest(tmp_path: Path) -> None:
    run1 = tmp_path / "run_1"
    _write_audit(run1, _sample_events("run_1"))
    (run1 / "ground_truth.json").write_text(
        json.dumps(
            {
                "layers": {
                    "20": {"defect_class": "under_extrusion", "region": "center"},
                    "25": {"defect_class": "stringing", "region": "top_left"},
                }
            }
        ),
        encoding="utf-8",
    )

    run2 = tmp_path / "run_2"
    _write_audit(run2, _sample_events("run_2"))
    (run2 / "ground_truth.json").write_text(
        json.dumps(
            {"seeded": [{"layer": 20, "defect_class": "under_extrusion", "region": "center"}]}
        ),
        encoding="utf-8",
    )

    accuracy = compute_accuracy(tmp_path)
    assert accuracy["has_ground_truth"] is True
    assert accuracy["runs_total"] == 2
    assert accuracy["runs_with_ground_truth"] == 2

    by_class = {entry["defect_class"]: entry for entry in accuracy["classes"]}
    assert by_class["under_extrusion"]["runs_count"] == 2
    assert by_class["under_extrusion"]["detection_rate"] == 1.0
    assert by_class["under_extrusion"]["avg_latency_ms"] == 140.0
    assert by_class["stringing"]["detection_rate"] == 0.0
    assert by_class["stringing"]["avg_latency_ms"] is None


def test_http_server_endpoints_and_read_only_methods(tmp_path: Path) -> None:
    run_id = "run_http"
    run_dir = tmp_path / run_id
    _write_audit(run_dir, _sample_events(run_id, frames_recorded=True))
    expected_png = _write_png_bytes(run_dir / "frames" / "20.png")

    server = create_server(tmp_path, port=0)
    host, port = server.server_address
    assert host == "127.0.0.1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://{host}:{port}"

    try:
        status, runs_payload = _http_get_json(f"{base}/api/runs")
        assert status == 200
        assert runs_payload["runs"][0]["frames_recorded"] is True

        status, detail_payload = _http_get_json(f"{base}/api/runs/{run_id}")
        assert status == 200
        layer20 = next(item for item in detail_payload["layers"] if item["layer"] == 20)
        assert layer20["frame"]["available"] is True
        assert layer20["frame"]["url"] == f"/api/runs/{run_id}/frames/20.png"
        assert "base64" not in json.dumps(detail_payload)

        status, frame_bytes, content_type = _http_request(
            f"{base}/api/runs/{run_id}/frames/20.png", method="GET"
        )
        assert status == 200
        assert content_type.startswith("image/png")
        assert frame_bytes == expected_png

        status, missing_err = _http_get_json(f"{base}/api/runs/{run_id}/frames/25.png")
        assert status == 404
        assert missing_err["error"] == "frame_not_recorded"

        status, _, _ = _http_request(f"{base}/api/runs/..%2F..%2Fetc", method="GET")
        assert status == 404

        for method in ("POST", "PUT", "PATCH", "DELETE"):
            status, body, _ = _http_request(f"{base}/api/runs", method=method)
            assert status == 405
            assert json.loads(body.decode("utf-8"))["error"] == "method_not_allowed"
    finally:
        server.shutdown()
        server.server_close()


def test_api_exposes_runtime_mode_planner_and_canned_run_source(
    tmp_path: Path, monkeypatch
) -> None:
    runs_dir = tmp_path / "runs"
    run_id = "run_20261214T083500_mockcanned"
    _write_audit(run_dir := runs_dir / run_id, _sample_events(run_id, frames_recorded=False))

    monkeypatch.setenv("GBAC_MODE", "mock")
    monkeypatch.setenv("PLANNER_BASE_URL", "")
    monkeypatch.setenv("LLM_BASE_URL", "")

    server = create_server(runs_dir, port=0)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://{host}:{port}"

    try:
        status, runs_payload = _http_get_json(f"{base}/api/runs")
        assert status == 200
        assert runs_payload["runtime"]["mode"] == "mock"
        assert runs_payload["runtime"]["planner_url_configured"] is False
        assert "not approved" in runs_payload["runtime"]["envelope_status"].lower()
        assert runs_payload["runs"][0]["run_source"] == "canned"
        assert runs_payload["runs"][0]["planner_source"] == "canned"
        assert runs_payload["runs"][0]["transport"] == "mock"
        assert runs_payload["runs"][0]["guard_source"] == "scripted_mock_guard"

        status, detail = _http_get_json(f"{base}/api/runs/{run_id}")
        assert status == 200
        assert detail["runtime"]["mode"] == "mock"
        assert detail["run_source"] == "canned"
        assert detail["planner_source"] == "canned"
        assert detail["guard_source"] == "scripted_mock_guard"
    finally:
        server.shutdown()
        server.server_close()


def test_api_exposes_guard_threshold_and_source_from_run_record(
    tmp_path: Path, monkeypatch
) -> None:
    gcode_file = ROOT / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
    empty_frames = tmp_path / "empty_frames"
    empty_frames.mkdir()
    runs_dir = tmp_path / "runs"

    monkeypatch.setenv("GUARD_THRESHOLD", "")
    # 1) Mock run with GUARD_THRESHOLD=0.02 configured -> run record keeps threshold and marks scripted_mock_guard.
    mock_cfg = RunConfig(
        mode="mock",
        job=Job.load(ROOT / "configs" / "job.example.json"),
        frames_dir=empty_frames,
        gcode_path=gcode_file,
        runs_dir=runs_dir,
        envelope_path=ROOT / "configs" / "envelope.json",
        guard_threshold=0.02,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    mock_summary = Pipeline.build(mock_cfg, run_id="run_20261214T085000_mockgt").run(max_layer=20)
    assert mock_summary["guard_threshold"] == 0.02
    assert mock_summary["guard_source"] == "scripted_mock_guard"

    detail_mock = get_run_detail(runs_dir, "run_20261214T085000_mockgt")
    assert detail_mock["guard_threshold"] == 0.02
    assert detail_mock["guard_source"] == "scripted_mock_guard"
    layer15 = next(item for item in detail_mock["layers"] if item["layer"] == 15)
    assert layer15["guard"]["reason"] == "scripted_mock_guard"

    # 2) Non-mock software_loop run with GUARD_THRESHOLD=0.02 -> measurement_guard with threshold_used=0.02.
    sw_cfg = RunConfig(
        mode="software_loop",
        software_loop=True,
        job=Job.load(ROOT / "configs" / "job.example.json"),
        frames_dir=empty_frames,
        gcode_path=gcode_file,
        runs_dir=runs_dir,
        envelope_path=ROOT / "configs" / "envelope.json",
        guard_threshold=0.02,
        inspect_every_layers=5,
        fix_delay_layers=5,
    )
    sw_pipe = Pipeline.build(sw_cfg, run_id="run_20261214T085001_swgt")
    sw_pipe.vision = CannedVision(ROOT / "fixtures" / "canned_vision.json")
    sw_summary = sw_pipe.run(max_layer=15)
    assert sw_summary["guard_threshold"] == 0.02
    assert sw_summary["guard_source"] == "measurement_guard"

    detail_sw = get_run_detail(runs_dir, "run_20261214T085001_swgt")
    assert detail_sw["guard_threshold"] == 0.02
    assert detail_sw["guard_source"] == "measurement_guard"
    sw_l15 = next(item for item in detail_sw["layers"] if item["layer"] == 15)
    assert sw_l15["guard"]["threshold_used"] == 0.02


def test_serial_transport_runtime_provenance_and_dashboard_label(
    tmp_path: Path, monkeypatch
) -> None:
    import shutil
    import subprocess

    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("GBAC_PRINTER", "serial")
    monkeypatch.setenv("GBAC_SERIAL_PORT", "COM8")
    assert _runtime_provenance()["transport"] == "serial"

    monkeypatch.setenv("GBAC_MODE", "mock")
    monkeypatch.setenv("GBAC_PRINTER", "")
    assert _runtime_provenance()["transport"] == "mock"

    monkeypatch.setenv("GBAC_MODE", "dryrun")
    monkeypatch.setenv("GBAC_PRINTER", "")
    assert _runtime_provenance()["transport"] == "http"

    runs_dir = tmp_path / "runs"
    run_id = "run_20261214T211000_serial"
    events = _sample_events(run_id, frames_recorded=False)
    events[-1]["payload"]["transport"] = "serial"
    events[-1]["payload"]["no_printer"] = False
    _write_audit(runs_dir / run_id, events)

    runs = list_runs(runs_dir)
    assert runs[0]["transport"] == "serial"
    detail = get_run_detail(runs_dir, run_id)
    assert detail["transport"] == "serial"

    node_exe = shutil.which("node")
    esbuild_dir = ROOT / "dashboard" / "node_modules" / "esbuild"
    assert node_exe is not None and esbuild_dir.exists()

    script = (
        "const fs = require('fs');\n"
        "const esbuild = require('./node_modules/esbuild');\n"
        "const src = fs.readFileSync('src/App.jsx', 'utf8');\n"
        "const out = esbuild.transformSync(src, { loader: 'jsx', format: 'cjs' }).code;\n"
        "const m = { exports: {} };\n"
        "const fn = new Function('exports', 'require', 'module', out);\n"
        "fn(m.exports, (id) => (id.startsWith('.') || id === 'react' || id === 'lucide-react' ? {} : require(id)), m);\n"
        "const { resolveRunTransport, formatTransportLabel } = m.exports;\n"
        "const serialRun = JSON.parse(process.argv[1]);\n"
        "const outObj = {\n"
        "  serial: formatTransportLabel(resolveRunTransport(serialRun, { transport: 'serial' }, serialRun.mode)),\n"
        "  serialRunOnly: formatTransportLabel(resolveRunTransport(serialRun, null, 'live')),\n"
        "  mock: formatTransportLabel(resolveRunTransport({ transport: 'mock' }, null, 'mock')),\n"
        "  http: formatTransportLabel(resolveRunTransport({ transport: 'http' }, null, 'live')),\n"
        "  unknown: formatTransportLabel(resolveRunTransport({}, null, 'live')),\n"
        "};\n"
        "console.log(JSON.stringify(outObj));\n"
    )
    proc = subprocess.run(
        [node_exe, "-e", script, json.dumps(detail)],
        cwd=ROOT / "dashboard",
        check=True,
        capture_output=True,
        text=True,
    )
    labels = json.loads(proc.stdout)

    for key in ("serial", "serialRunOnly"):
        label = labels[key]
        assert "SERIAL" in label
        assert "SerialPrinterClient" in label
        assert "Moonraker" not in label
        assert "HttpTransport" not in label

    assert "MOCK" in labels["mock"] and "MockTransport" in labels["mock"]
    assert "MOONRAKER" in labels["http"] and "HttpTransport" in labels["http"]
    assert labels["unknown"] == "Not recorded"
    assert "Moonraker" not in labels["unknown"]


def test_truncated_audit_line_does_not_break_runs_or_detail(tmp_path: Path) -> None:
    good_id = "run_good"
    bad_id = "run_truncated"
    _write_audit(tmp_path / good_id, _sample_events(good_id))

    bad_dir = tmp_path / bad_id
    bad_dir.mkdir(parents=True, exist_ok=True)
    valid_lines = [json.dumps(e) for e in _sample_events(bad_id)[:2]]
    (bad_dir / "audit.jsonl").write_text(
        "\n".join(valid_lines) + '\n{"ts": "2026-12-16T00:00:00Z", "broken\n',
        encoding="utf-8",
    )

    runs = list_runs(tmp_path)
    assert len(runs) == 2
    by_id = {item["run_id"]: item for item in runs}
    assert by_id[good_id]["corrupt_lines"] == 0
    assert by_id[bad_id]["corrupt_lines"] == 1
    assert by_id[bad_id]["audit_truncated"] is True

    detail = get_run_detail(tmp_path, bad_id)
    assert detail["corrupt_lines"] == 1
    assert detail["audit_truncated"] is True
    assert len(detail["layers"]) == 1


def test_api_readback_check_detects_verified_and_mismatch(tmp_path: Path) -> None:
    run_id = "run_readback_check"
    events = _sample_events(run_id)
    # Give layer 25 a matching extrude_factor=1.05 for M221 S105 sent on layer 20.
    events[6]["payload"]["state"] = {
        "extrude_factor": 1.05,
        "speed_factor": 1.0,
        "hotend_target": 205.0,
    }
    _write_audit(tmp_path / run_id, events)
    detail = get_run_detail(tmp_path, run_id)
    layer20 = next(item for item in detail["layers"] if item["layer"] == 20)
    assert layer20["execution"]["readback_check"]["status"] == "verified"
    assert layer20["execution"]["readback_check"]["observed"]["flow_pct"] == 105.0

    # Now verify mismatch detection when printer ignored M221 S105 (still 1.00).
    run_bad = "run_readback_mismatch"
    events_bad = _sample_events(run_bad)
    events_bad[6]["payload"]["state"] = {"extrude_factor": 1.00}
    _write_audit(tmp_path / run_bad, events_bad)
    detail_bad = get_run_detail(tmp_path, run_bad)
    layer20_bad = next(item for item in detail_bad["layers"] if item["layer"] == 20)
    assert layer20_bad["execution"]["readback_check"]["status"] == "mismatch"


def test_dashboard_format_helpers_for_executor_and_parse_failed() -> None:
    import shutil
    import subprocess

    node_exe = shutil.which("node")
    assert node_exe is not None
    script = (
        "const fs = require('fs');\n"
        "const esbuild = require('./node_modules/esbuild');\n"
        "const src = fs.readFileSync('src/lib/format.js', 'utf8');\n"
        "const out = esbuild.transformSync(src, { loader: 'js', format: 'cjs' }).code;\n"
        "const m = { exports: {} };\n"
        "new Function('exports', 'require', 'module', out)(m.exports, require, m);\n"
        "const { formatRecommendation, recommendationTone, classifyVisionStatus } = m.exports;\n"
        "const res = {\n"
        "  execRec: formatRecommendation({ next: 'executor' }, null, null),\n"
        "  execApplied: formatRecommendation({ next: 'executor' }, null, null, { sent: ['M221 S105'] }),\n"
        "  execTone: recommendationTone({ next: 'executor' }, null, null),\n"
        "  humanRec: formatRecommendation({ next: 'human' }, null, null),\n"
        "  humanTone: recommendationTone({ next: 'human' }, null, null),\n"
        "  parseFail: classifyVisionStatus({ parse_ok: false, assessable: false, defect_class: null }, { route: 'escalate' }),\n"
        "  cleanPass: classifyVisionStatus({ parse_ok: true, assessable: true, defect_class: 'clean' }, { route: 'resume' }),\n"
        "};\n"
        "console.log(JSON.stringify(res));\n"
    )
    proc = subprocess.run(
        [node_exe, "-e", script],
        cwd=ROOT / "dashboard",
        check=True,
        capture_output=True,
        text=True,
    )
    res = json.loads(proc.stdout)
    assert res["execRec"] == "APPLY BOUNDED FIX"
    assert res["execApplied"] == "BOUNDED FIX APPLIED"
    assert res["execTone"] == "action"
    assert res["humanRec"] == "ESCALATE TO HUMAN"
    assert res["humanTone"] == "escalate"
    assert res["parseFail"]["isPass"] is False
    assert res["parseFail"]["kind"] == "parse_failed"
    assert res["cleanPass"]["isPass"] is True

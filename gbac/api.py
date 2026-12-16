"""Read-only local HTTP API over recorded GBAC runs under `runs/`.

Uses Python stdlib `http.server` only, binds strictly to `127.0.0.1`, and
exposes no write endpoints. Never infers ground truth from model outputs and
never serves placeholder frames.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import ConfigError, from_env

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_RUNS_LIST_RE = re.compile(r"^/api/runs/?$")
_RUN_DETAIL_RE = re.compile(r"^/api/runs/([^/]+)/?$")
_RUN_FRAME_RE = re.compile(r"^/api/runs/([^/]+)/frames/(\d+)\.png$")
_ACCURACY_RE = re.compile(r"^/api/accuracy/?$")


class RunNotFound(FileNotFoundError):
    """Requested run does not exist on disk."""


class FrameNotRecorded(FileNotFoundError):
    """Requested frame does not exist on disk as a recorded PNG."""

    def __init__(self, message: str, *, frames_recorded: bool) -> None:
        super().__init__(message)
        self.frames_recorded = frames_recorded


def _validate_run_dir(runs_dir: Path, run_id: str) -> Path:
    if not run_id or not _SAFE_ID_RE.match(run_id) or run_id in (".", ".."):
        raise RunNotFound(f"invalid run id {run_id!r}")
    root = runs_dir.resolve()
    candidate = (root / run_id).resolve()
    if candidate.parent != root or not (candidate / "audit.jsonl").is_file():
        raise RunNotFound(f"run {run_id!r} not found")
    return candidate


_M221_CMD_RE = re.compile(r"^M221\b.*\bS\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)
_M220_CMD_RE = re.compile(r"^M220\b.*\bS\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)
_M104_CMD_RE = re.compile(r"^M104\b.*\bS\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)


def _read_audit_safe(audit_path: Path) -> tuple[list[dict[str, Any]], int]:
    """Read audit.jsonl line-by-line, skipping truncated/corrupt JSON lines."""
    records: list[dict[str, Any]] = []
    corrupt_lines = 0
    with open(audit_path, "r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                parsed = json.loads(text)
            except ValueError:
                corrupt_lines += 1
                continue
            if isinstance(parsed, dict):
                records.append(parsed)
            else:
                corrupt_lines += 1
    return records, corrupt_lines


def _read_audit(audit_path: Path) -> list[dict[str, Any]]:
    records, _ = _read_audit_safe(audit_path)
    return records


def _parse_commanded_targets(commands: list[str]) -> dict[str, float]:
    """Extract commanded parameter targets (flow_pct, speed_pct, hotend_target_c)."""
    targets: dict[str, float] = {}
    for raw in commands:
        cmd = str(raw).split(";", 1)[0].strip()
        if m := _M221_CMD_RE.match(cmd):
            targets["flow_pct"] = float(m.group(1))
        elif m := _M220_CMD_RE.match(cmd):
            targets["speed_pct"] = float(m.group(1))
        elif m := _M104_CMD_RE.match(cmd):
            targets["hotend_target_c"] = float(m.group(1))
    return targets


def _evaluate_readback(
    commands: list[str],
    state: dict[str, Any] | None,
    *,
    source: str,
    observed_layer: int | None,
) -> dict[str, Any]:
    commanded = _parse_commanded_targets(commands)
    if not commanded:
        return {
            "commanded": {},
            "source": "not_recorded",
            "layer": observed_layer,
            "observed": {},
            "status": "no_targets",
        }
    if not isinstance(state, dict):
        return {
            "commanded": commanded,
            "source": "not_recorded",
            "layer": observed_layer,
            "observed": {},
            "status": "not_recorded",
        }

    observed: dict[str, float] = {}
    mismatches: list[str] = []
    checked = 0

    if "flow_pct" in commanded:
        ext = state.get("extrude_factor")
        if isinstance(ext, (int, float)):
            obs_flow = round(float(ext) * 100.0, 2)
            observed["flow_pct"] = obs_flow
            checked += 1
            if abs(obs_flow - commanded["flow_pct"]) > 0.5:
                mismatches.append(
                    f"flow commanded {commanded['flow_pct']:g}%, observed {obs_flow:g}%"
                )

    if "speed_pct" in commanded:
        spd = state.get("speed_factor")
        if isinstance(spd, (int, float)):
            obs_speed = round(float(spd) * 100.0, 2)
            observed["speed_pct"] = obs_speed
            checked += 1
            if abs(obs_speed - commanded["speed_pct"]) > 0.5:
                mismatches.append(
                    f"speed commanded {commanded['speed_pct']:g}%, observed {obs_speed:g}%"
                )

    if "hotend_target_c" in commanded:
        ht = state.get("hotend_target")
        if isinstance(ht, (int, float)):
            obs_ht = round(float(ht), 2)
            observed["hotend_target_c"] = obs_ht
            checked += 1
            if abs(obs_ht - commanded["hotend_target_c"]) > 0.5:
                mismatches.append(
                    f"hotend target commanded {commanded['hotend_target_c']:g}°C, observed {obs_ht:g}°C"
                )

    if checked == 0:
        status = "not_recorded"
    elif mismatches:
        status = "mismatch"
    else:
        status = "verified"

    return {
        "commanded": commanded,
        "source": source,
        "layer": observed_layer,
        "observed": observed,
        "mismatches": mismatches,
        "status": status,
    }


def _infer_job_context(payload: dict[str, Any]) -> bool | None:
    if payload.get("job_context") is not None:
        return bool(payload.get("job_context"))
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or "[USER]" not in prompt:
        return None
    user_part = prompt.split("[USER]", 1)[1].strip()
    try:
        parsed = json.loads(user_part)
    except ValueError:
        return None
    job_obj = parsed.get("job") if isinstance(parsed, dict) else None
    if isinstance(job_obj, dict):
        return bool(job_obj)
    return None


def _extract_exchange_call_id(payload: dict[str, Any]) -> str | None:
    if payload.get("response_id"):
        return str(payload["response_id"])
    raw = payload.get("raw_response")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        if isinstance(parsed, dict) and parsed.get("id"):
            return str(parsed["id"])
    return None


def _load_ground_truth(run_dir: Path) -> dict[int, dict[str, Any]] | None:
    path = run_dir / "ground_truth.json"
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[int, dict[str, Any]] = {}
    if isinstance(raw, dict) and isinstance(raw.get("layers"), dict):
        for k, val in raw["layers"].items():
            if isinstance(val, dict) and val.get("defect_class"):
                out[int(k)] = {
                    "layer": int(k),
                    "defect_class": str(val["defect_class"]),
                    "region": val.get("region"),
                }
    elif isinstance(raw, dict) and isinstance(raw.get("seeded"), list):
        for item in raw["seeded"]:
            if isinstance(item, dict) and "layer" in item and item.get("defect_class"):
                layer = int(item["layer"])
                out[layer] = {
                    "layer": layer,
                    "defect_class": str(item["defect_class"]),
                    "region": item.get("region"),
                }
    return out


def _resolve_png_path(run_dir: Path, layer: int) -> Path | None:
    frame_path = run_dir / "frames" / f"{layer}.png"
    if not frame_path.is_file():
        return None
    try:
        with open(frame_path, "rb") as handle:
            header = handle.read(len(_PNG_MAGIC))
        if header == _PNG_MAGIC:
            return frame_path
    except OSError:
        return None
    return None


def _run_has_recorded_frames(
    run_dir: Path, summary_payload: dict[str, Any] | None = None
) -> bool:
    if summary_payload is not None and isinstance(
        summary_payload.get("frames_recorded"), bool
    ):
        if not summary_payload["frames_recorded"]:
            return False
    frames_dir = run_dir / "frames"
    if not frames_dir.is_dir():
        return False
    for entry in frames_dir.glob("*.png"):
        try:
            with open(entry, "rb") as handle:
                if handle.read(len(_PNG_MAGIC)) == _PNG_MAGIC:
                    return True
        except OSError:
            continue
    return False


def _extract_outcome(
    records: list[dict[str, Any]], summary_payload: dict[str, Any] | None
) -> str | None:
    if not records:
        return None
    if summary_payload is not None:
        if summary_payload.get("safety_flags"):
            return "safety_flag"
        if (summary_payload.get("human_flags") or 0) > 0:
            return "human_flagged"
        return "completed"
    if any(r.get("event") == "human_flagged" for r in records):
        return "human_flagged"
    return "incomplete"


def _runtime_provenance() -> dict[str, Any]:
    """Read current backend run mode, planner configuration, and envelope metadata."""
    try:
        cfg = from_env()
        mode = cfg.mode
        resolved_printer = cfg.resolved_printer
        planner_url = cfg.planner.base_url or cfg.llm_base_url
        planner_url_configured = bool(planner_url)
        planner_model = (
            (cfg.planner.model or cfg.planner_model) if planner_url_configured else None
        )
        verifier_tolerance_provisional = cfg.is_provisional_tolerance
        guard_threshold = cfg.guard_threshold
        envelope_path = cfg.envelope_path
        transport: str | None = (
            "serial"
            if resolved_printer == "serial"
            else (
                "mock"
                if resolved_printer == "mock" or mode in ("mock", "software_loop")
                else ("http" if mode else None)
            )
        )
    except (ConfigError, OSError, ValueError):
        mode = None
        planner_url_configured = False
        planner_model = None
        verifier_tolerance_provisional = True
        guard_threshold = None
        envelope_path = Path("configs/envelope.json")
        transport = None

    envelope_version: str | None = None
    envelope_status: str | None = None
    try:
        raw_env = json.loads(Path(envelope_path).read_text(encoding="utf-8"))
        envelope_version = raw_env.get("version")
        envelope_status = raw_env.get("status")
    except (OSError, ValueError):
        envelope_status = (
            "PROPOSED. Not approved by the lab technician. Dry run only until it is signed off."
        )

    return {
        "mode": mode,
        "planner_url_configured": planner_url_configured,
        "planner_model": planner_model,
        "transport": transport,
        "envelope_version": envelope_version,
        "envelope_status": envelope_status,
        "verifier_tolerance_provisional": verifier_tolerance_provisional,
        "guard_threshold": guard_threshold,
    }


def _summarize_run(run_dir: Path) -> dict[str, Any]:
    records, corrupt_lines = _read_audit_safe(run_dir / "audit.jsonl")
    run_id = run_dir.name
    started_at = records[0].get("ts") if records else None
    mode = records[0].get("mode") if records else None

    summary_payload: dict[str, Any] | None = None
    captured_layers: set[int] = set()
    defects: set[str] = set()

    for rec in records:
        ev = rec.get("event")
        payload = rec.get("payload") or {}
        if ev == "layer_captured" and rec.get("layer") is not None:
            captured_layers.add(int(rec["layer"]))
        elif ev == "vision_result":
            report = payload.get("report") or {}
            primary = report.get("primary_class") if payload.get("parse_ok") else None
            if primary and primary != "clean":
                defects.add(str(primary))
        elif ev == "run_finished":
            summary_payload = payload

    if summary_payload and isinstance(summary_payload.get("layers_inspected"), list):
        layer_count = len(summary_payload["layers_inspected"])
    else:
        layer_count = len(captured_layers)

    planner_source = (
        summary_payload.get("planner_source") if summary_payload else None
    )
    planner_model = (
        summary_payload.get("planner_model") if summary_payload else None
    )
    vision_model = (
        summary_payload.get("vision_model") if summary_payload else None
    )
    guard_source: str | None = (
        summary_payload.get("guard_source") if summary_payload else None
    )
    guard_threshold: Any = (
        summary_payload.get("guard_threshold")
        if summary_payload and "guard_threshold" in summary_payload
        else None
    )
    for rec in records:
        ev = rec.get("event")
        payload = rec.get("payload") or {}
        if ev == "vision_result" and vision_model is None:
            vmodel = payload.get("model") or rec.get("model")
            if vmodel:
                vision_model = str(vmodel)
        elif ev in ("guard_blocked", "guard_passed"):
            if guard_source is None:
                guard_source = (
                    "scripted_mock_guard"
                    if payload.get("reason") == "scripted_mock_guard"
                    else "measurement_guard"
                )
            if guard_threshold is None and payload.get("threshold_used") is not None:
                guard_threshold = payload.get("threshold_used")
        elif ev == "plan_proposed":
            pmodel = payload.get("model") or rec.get("model")
            if planner_model is None and pmodel:
                planner_model = str(pmodel)
            if planner_source is None:
                if payload.get("source"):
                    planner_source = str(payload["source"])
                elif pmodel == "canned":
                    planner_source = "canned" if mode == "mock" else "scripted"
                elif pmodel:
                    planner_source = "remote"
    if mode == "mock" and planner_source in (None, "scripted") and planner_model == "canned":
        planner_source = "canned"

    run_source = (
        summary_payload.get("run_source")
        if summary_payload and summary_payload.get("run_source") is not None
        else ("canned" if mode == "mock" else mode)
    )
    transport = (
        summary_payload.get("transport")
        if summary_payload and summary_payload.get("transport") is not None
        else ("mock" if mode in ("mock", "software_loop") else ("http" if mode else None))
    )

    return {
        "run_id": run_id,
        "started_at": started_at,
        "mode": mode,
        "run_source": run_source,
        "transport": transport,
        "software_loop": mode == "software_loop"
        or bool(summary_payload and summary_payload.get("software_loop")),
        "no_printer": mode in ("mock", "software_loop")
        or bool(summary_payload and summary_payload.get("no_printer")),
        "vision_source": (
            summary_payload.get("vision_source") if summary_payload else None
        ),
        "vision_model": vision_model,
        "planner_source": planner_source,
        "planner_model": planner_model,
        "planner_url_configured": (
            summary_payload.get("planner_url_configured")
            if summary_payload and "planner_url_configured" in summary_payload
            else (planner_source == "remote")
        ),
        "guard_threshold": guard_threshold,
        "guard_source": guard_source or (
            "scripted_mock_guard" if mode == "mock" else None
        ),
        "layer_count": layer_count,
        "defect_classes": sorted(defects),
        "final_outcome": _extract_outcome(records, summary_payload),
        "frames_recorded": _run_has_recorded_frames(run_dir, summary_payload),
        "has_ground_truth": (run_dir / "ground_truth.json").is_file(),
        "corrupt_lines": corrupt_lines,
        "audit_truncated": corrupt_lines > 0,
    }


def list_runs(runs_dir: Path) -> list[dict[str, Any]]:
    """List every recorded run under `runs_dir`, newest first."""
    if not runs_dir.is_dir():
        return []
    summaries: list[dict[str, Any]] = []
    for entry in runs_dir.iterdir():
        if entry.is_dir() and (entry / "audit.jsonl").is_file():
            try:
                summaries.append(_summarize_run(entry))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                summaries.append(
                    {
                        "run_id": entry.name,
                        "started_at": None,
                        "mode": None,
                        "run_source": None,
                        "transport": None,
                        "software_loop": False,
                        "no_printer": False,
                        "vision_source": None,
                        "vision_model": None,
                        "planner_source": None,
                        "planner_model": None,
                        "planner_url_configured": False,
                        "guard_threshold": None,
                        "guard_source": None,
                        "layer_count": 0,
                        "defect_classes": [],
                        "final_outcome": "corrupt",
                        "frames_recorded": False,
                        "has_ground_truth": False,
                        "corrupt_lines": 1,
                        "audit_truncated": True,
                        "error": str(exc),
                    }
                )
    summaries.sort(
        key=lambda item: (item.get("started_at") or "", item["run_id"]),
        reverse=True,
    )
    return summaries


def _format_audit_log_entry(rec: dict[str, Any]) -> dict[str, Any] | None:
    """Format a single audit.jsonl record into a concise, read-only log line."""
    ev = rec.get("event")
    if ev == "llm_exchange":
        return None
    payload = rec.get("payload") or {}
    layer = rec.get("layer")
    ts = rec.get("ts")
    stage = rec.get("stage")
    tag = "SYS"
    message = str(ev or "event")

    if ev == "layer_captured":
        tag = "CAM"
        top = (payload.get("images") or {}).get("top") or {}
        src = top.get("source") or "none"
        state = payload.get("state") or {}
        parts = [f"Layer {layer} captured (source={src})"]
        if state.get("hotend_temperature") is not None:
            parts.append(f"nozzle {state['hotend_temperature']}°C")
        if state.get("bed_temperature") is not None:
            parts.append(f"bed {state['bed_temperature']}°C")
        message = " · ".join(parts)
    elif ev == "vision_result":
        tag = "VLM"
        model = payload.get("model") or rec.get("model") or "vision"
        if payload.get("parse_ok"):
            rep = payload.get("report") or {}
            cls = rep.get("primary_class") or "unknown"
            sev = rep.get("severity") or "unknown"
            conf = rep.get("confidence") or "unknown"
            lat = payload.get("latency_ms")
            lat_str = f", {lat} ms" if lat is not None else ""
            message = f"Vision ({model}): {cls} · severity={sev}, confidence={conf}{lat_str}"
        else:
            err = payload.get("failure_reason") or payload.get("parse_error") or payload.get("error") or "unparseable"
            message = f"Vision ({model}) failed: {err}"
    elif ev == "gate_verdict":
        tag = "GATE"
        route = payload.get("route") or "unknown"
        reason = payload.get("reason") or ""
        message = f"Gate route={route}" + (f" ({reason})" if reason else "")
    elif ev in ("guard_passed", "guard_blocked"):
        tag = "GUARD"
        verb = "passed" if ev == "guard_passed" else "blocked"
        reason = payload.get("reason") or ""
        thresh = payload.get("threshold_used")
        extra = f", threshold={thresh}" if thresh is not None else ""
        message = f"Guard {verb}: {reason}{extra}"
    elif ev == "plan_proposed":
        tag = "LLM"
        model = payload.get("model") or rec.get("model") or "planner"
        decision = payload.get("decision") or "unknown"
        cmds = payload.get("commands") or []
        cmd_str = f" [{', '.join(cmds)}]" if cmds else ""
        message = f"Planner ({model}) decision={decision}{cmd_str}"
    elif ev in ("command_validated", "command_rejected"):
        tag = "VAL"
        if payload.get("allowed"):
            message = "Validator allowed proposed commands"
        else:
            rule = payload.get("failed_rule") or "rule"
            reason = payload.get("failed_reason") or "rejected"
            message = f"Validator rejected ({rule}): {reason}"
    elif ev == "command_sent":
        tag = "CMD"
        cmd = payload.get("command") or ""
        ok = payload.get("ok")
        message = f"Executed {cmd}" + (f" (ok={ok})" if ok is not None else "")
    elif ev == "command_withheld":
        tag = "CMD"
        cmds = payload.get("commands") or []
        message = f"Withheld in dryrun: {', '.join(cmds) if cmds else 'none'}"
    elif ev == "fix_verified":
        tag = "VER"
        verdict = payload.get("verdict") or "unknown"
        before_l = payload.get("before_layer")
        after_l = payload.get("after_layer")
        score = payload.get("score")
        score_str = f", score={score}" if score is not None else ""
        message = f"Verifier {verdict} (L{before_l}→L{after_l}{score_str})"
    elif ev == "fix_rolled_back":
        tag = "WARN"
        reason = payload.get("reason") or "non-better verification"
        message = f"Rolled back fix: {reason}"
    elif ev == "human_flagged":
        tag = "WARN"
        reason = payload.get("reason") or payload.get("code") or "flagged"
        message = f"Human flag raised: {reason}"
    elif ev in ("print_paused", "print_resumed", "print_stopped"):
        tag = "SYS"
        action = ev.replace("print_", "")
        reason = payload.get("reason") or ""
        message = f"Print {action}" + (f": {reason}" if reason else "")
    elif ev == "supervisor_decision":
        tag = "SYS"
        nxt = payload.get("next") or "unknown"
        code = payload.get("reason_code") or payload.get("reason") or ""
        message = f"Supervisor -> {nxt}" + (f" ({code})" if code else "")
    elif ev == "run_finished":
        tag = "INFO"
        inspected = len(payload.get("layers_inspected") or [])
        sent = payload.get("commands_sent", 0)
        flags = payload.get("human_flags", 0)
        message = f"Run finished · {inspected} layers inspected, {sent} commands sent, {flags} human flags"

    return {
        "ts": ts,
        "layer": layer,
        "stage": stage,
        "event": ev,
        "tag": tag,
        "message": message,
    }


def get_run_detail(runs_dir: Path, run_id: str) -> dict[str, Any]:
    """Assemble full per-layer state for one recorded run."""
    run_dir = _validate_run_dir(runs_dir, run_id)
    records = _read_audit(run_dir / "audit.jsonl")
    summary_info = _summarize_run(run_dir)
    gt = _load_ground_truth(run_dir)

    summary_payload: dict[str, Any] | None = None
    layers_map: dict[int, dict[str, Any]] = {}
    logs: list[dict[str, Any]] = []

    def ensure_layer(layer_num: int) -> dict[str, Any]:
        if layer_num not in layers_map:
            layers_map[layer_num] = {
                "layer": layer_num,
                "captured_at": None,
                "frame": None,
                "vision": None,
                "gate": None,
                "guard": None,
                "plan": None,
                "command_sent": None,
                "execution": None,
                "verifier": None,
                "printer_state": None,
                "decision": None,
                "human_flag": None,
                "ground_truth": gt.get(layer_num) if gt else None,
            }
        return layers_map[layer_num]

    for rec in records:
        ev = rec.get("event")
        payload = rec.get("payload") or {}
        formatted_log = _format_audit_log_entry(rec)
        if formatted_log is not None:
            logs.append(formatted_log)
        if ev == "run_finished":
            summary_payload = payload
            continue
        layer_val = rec.get("layer")
        if layer_val is None:
            continue
        layer_num = int(layer_val)
        slot = ensure_layer(layer_num)

        if ev == "layer_captured":
            slot["captured_at"] = payload.get("captured_at") or rec.get("ts")
            slot["printer_state"] = payload.get("state")
            top_meta = (payload.get("images") or {}).get("top") or {}
            png_path = _resolve_png_path(run_dir, layer_num)
            if png_path is not None:
                size = png_path.stat().st_size
                slot["frame"] = {
                    "url": f"/api/runs/{run_id}/frames/{layer_num}.png",
                    "available": True,
                    "status": "present",
                    "source": top_meta.get("source"),
                    "bytes": size,
                    "sha256": top_meta.get("sha256"),
                }
            else:
                slot["frame"] = {
                    "url": None,
                    "available": False,
                    "status": "not_recorded",
                    "source": top_meta.get("source"),
                    "bytes": 0,
                    "sha256": None,
                }
        elif ev == "llm_exchange" and rec.get("stage") == "vision":
            call_id = _extract_exchange_call_id(payload)
            if call_id:
                slot["_last_vision_call_id"] = call_id
        elif ev == "vision_result":
            report = payload.get("report") or {}
            source = payload.get("source")
            if source is None:
                model_val = payload.get("model") or rec.get("model")
                if model_val == "canned":
                    source = "scripted"
            call_id = payload.get("call_id") or slot.pop("_last_vision_call_id", None)
            slot["vision"] = {
                "model": payload.get("model") or rec.get("model"),
                "parse_ok": payload.get("parse_ok"),
                "parse_error": payload.get("parse_error"),
                "failure_reason": payload.get("failure_reason"),
                "latency_ms": payload.get("latency_ms"),
                "source": source,
                "status": payload.get("status")
                or ("ok" if payload.get("parse_ok") else "vision_unparseable"),
                "prompt": payload.get("prompt"),
                "prompt_hash": payload.get("prompt_hash"),
                "job_context": _infer_job_context(payload),
                "call_id": call_id,
                "called_at": rec.get("ts"),
                "error": payload.get("error") or payload.get("parse_error"),
                "report": report,
                "defect_class": (
                    report.get("primary_class") if payload.get("parse_ok") else None
                ),
                "region": report.get("region") if payload.get("parse_ok") else None,
                "severity": report.get("severity") if payload.get("parse_ok") else None,
                "confidence": (
                    report.get("confidence") if payload.get("parse_ok") else None
                ),
            }
        elif ev == "gate_verdict":
            slot["gate"] = payload
        elif ev in ("guard_blocked", "guard_passed"):
            slot["guard"] = {**payload, "event": ev}
        elif ev == "plan_proposed":
            pmodel = payload.get("model") or rec.get("model")
            psource = payload.get("source")
            if psource is None:
                psource = (
                    ("canned" if summary_info.get("mode") == "mock" else "scripted")
                    if pmodel == "canned"
                    else ("remote" if pmodel else None)
                )
            slot["plan"] = {
                "plan_id": payload.get("plan_id"),
                "decision": payload.get("decision"),
                "commands": payload.get("commands"),
                "rationale": payload.get("rationale"),
                "fix_layer": payload.get("fix_layer"),
                "model": pmodel,
                "source": psource,
                "prompt": payload.get("prompt"),
                "prompt_hash": payload.get("prompt_hash"),
                "call_id": payload.get("call_id"),
                "allowed": None,
                "failed_rule": None,
                "failed_reason": None,
            }
        elif ev in ("command_validated", "command_rejected"):
            if slot["plan"] is None:
                slot["plan"] = {
                    "plan_id": payload.get("plan_id"),
                    "decision": None,
                    "commands": None,
                    "rationale": None,
                    "fix_layer": None,
                    "model": None,
                }
            slot["plan"]["allowed"] = payload.get("allowed")
            slot["plan"]["failed_rule"] = payload.get("failed_rule")
            slot["plan"]["failed_reason"] = payload.get("failed_reason")
        elif ev == "command_sent":
            exe = slot["execution"] or {
                "withheld": False,
                "sent": [],
                "withheld_commands": [],
                "readback": None,
                "readback_check": None,
            }
            cmd = payload.get("command")
            if cmd is not None:
                exe["sent"].append(cmd)
            if isinstance(payload.get("readback"), dict):
                exe["readback"] = payload.get("readback")
            slot["execution"] = exe
            slot["command_sent"] = list(exe["sent"])
        elif ev == "command_withheld":
            exe = slot["execution"] or {
                "withheld": True,
                "sent": [],
                "withheld_commands": [],
            }
            exe["withheld"] = True
            exe["withheld_commands"] = list(payload.get("commands") or [])
            slot["execution"] = exe
            slot["command_sent"] = None
        elif ev == "fix_verified":
            slot["verifier"] = {
                "plan_id": payload.get("plan_id"),
                "before_layer": payload.get("before_layer"),
                "after_layer": payload.get("after_layer"),
                "verdict": payload.get("verdict"),
                "classification": payload.get("verdict"),
                "score": payload.get("score"),
                "tolerance_used": payload.get("tolerance_used"),
                "reason": payload.get("reason"),
                "defect_class": payload.get("defect_class"),
                "region": payload.get("region"),
            }
        elif ev == "supervisor_decision":
            slot["decision"] = payload
        elif ev == "human_flagged":
            slot["human_flag"] = payload

    ordered_layers = [layers_map[k] for k in sorted(layers_map)]
    for idx, layer_obj in enumerate(ordered_layers):
        exe = layer_obj.get("execution")
        if exe and not exe.get("withheld") and exe.get("sent"):
            immediate_rb = exe.get("readback")
            if isinstance(immediate_rb, dict) and immediate_rb:
                exe["readback_check"] = _evaluate_readback(
                    exe["sent"],
                    immediate_rb,
                    source="command_readback",
                    observed_layer=layer_obj["layer"],
                )
            elif idx + 1 < len(ordered_layers):
                next_layer = ordered_layers[idx + 1]
                exe["readback_check"] = _evaluate_readback(
                    exe["sent"],
                    next_layer.get("printer_state"),
                    source="next_layer_checkpoint",
                    observed_layer=next_layer["layer"],
                )
            else:
                exe["readback_check"] = _evaluate_readback(
                    exe["sent"],
                    None,
                    source="not_recorded",
                    observed_layer=None,
                )

    return {
        **summary_info,
        "runtime": _runtime_provenance(),
        "ground_truth": (
            {"layers": {str(k): v for k, v in sorted(gt.items())}}
            if gt is not None
            else None
        ),
        "summary": summary_payload,
        "layers": ordered_layers,
        "logs": logs,
    }


def read_frame_png(runs_dir: Path, run_id: str, layer: int) -> bytes:
    """Return raw recorded PNG bytes verbatim for one layer, or raise FrameNotRecorded."""
    run_dir = _validate_run_dir(runs_dir, run_id)
    png_path = _resolve_png_path(run_dir, layer)
    if png_path is None:
        has_frames = _run_has_recorded_frames(run_dir)
        raise FrameNotRecorded(
            f"no frame recorded for run {run_id!r} layer {layer} "
            f"(frames_recorded={str(has_frames).lower()})",
            frames_recorded=has_frames,
        )
    return png_path.read_bytes()


def compute_accuracy(runs_dir: Path) -> dict[str, Any]:
    """Compute per-defect-class detection rate and latency from explicit ground truth."""
    if not runs_dir.is_dir():
        return {
            "has_ground_truth": False,
            "runs_total": 0,
            "runs_with_ground_truth": 0,
            "classes": [],
        }

    run_dirs = [
        entry
        for entry in runs_dir.iterdir()
        if entry.is_dir() and (entry / "audit.jsonl").is_file()
    ]
    runs_with_gt = 0
    per_class: dict[str, dict[str, Any]] = {}

    for run_dir in run_dirs:
        try:
            gt = _load_ground_truth(run_dir)
            if not gt:
                continue
            records, _ = _read_audit_safe(run_dir / "audit.jsonl")
        except (OSError, ValueError):
            continue
        runs_with_gt += 1
        vision_by_layer: dict[int, dict[str, Any]] = {}
        for rec in records:
            if rec.get("event") == "vision_result" and rec.get("layer") is not None:
                vision_by_layer[int(rec["layer"])] = rec.get("payload") or {}

        for layer, truth in gt.items():
            defect_class = str(truth["defect_class"])
            bucket = per_class.setdefault(
                defect_class,
                {
                    "defect_class": defect_class,
                    "runs": set(),
                    "seeded_count": 0,
                    "detected_count": 0,
                    "latencies_ms": [],
                },
            )
            bucket["runs"].add(run_dir.name)
            bucket["seeded_count"] += 1

            vis = vision_by_layer.get(layer)
            if vis is None:
                continue
            lat = vis.get("latency_ms")
            if isinstance(lat, (int, float)):
                bucket["latencies_ms"].append(float(lat))
            report = vis.get("report") or {}
            if vis.get("parse_ok") and report.get("primary_class") == defect_class:
                bucket["detected_count"] += 1

    classes_out: list[dict[str, Any]] = []
    for defect_class in sorted(per_class):
        b = per_class[defect_class]
        seeded = b["seeded_count"]
        detected = b["detected_count"]
        lats = sorted(b["latencies_ms"])
        if lats:
            p95_idx = min(len(lats) - 1, int(round(0.95 * (len(lats) - 1))))
            avg_lat: float | None = round(sum(lats) / len(lats), 2)
            min_lat: float | None = lats[0]
            max_lat: float | None = lats[-1]
            p95_lat: float | None = lats[p95_idx]
        else:
            avg_lat = min_lat = max_lat = p95_lat = None
        classes_out.append(
            {
                "defect_class": defect_class,
                "runs_count": len(b["runs"]),
                "seeded_count": seeded,
                "detected_count": detected,
                "detection_rate": (detected / seeded) if seeded else None,
                "avg_latency_ms": avg_lat,
                "min_latency_ms": min_lat,
                "max_latency_ms": max_lat,
                "p95_latency_ms": p95_lat,
                "latency_samples": len(lats),
            }
        )

    return {
        "has_ground_truth": runs_with_gt > 0,
        "runs_total": len(run_dirs),
        "runs_with_ground_truth": runs_with_gt,
        "classes": classes_out,
    }


def make_handler(runs_dir: Path) -> type[BaseHTTPRequestHandler]:
    """Create a read-only HTTP request handler bound to `runs_dir`."""
    resolved_runs = Path(runs_dir)

    class DashboardHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_png(self, data: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path

            if _RUNS_LIST_RE.match(path):
                self._send_json(
                    200,
                    {"runs": list_runs(resolved_runs), "runtime": _runtime_provenance()},
                )
                return

            if _ACCURACY_RE.match(path):
                self._send_json(200, compute_accuracy(resolved_runs))
                return

            frame_match = _RUN_FRAME_RE.match(path)
            if frame_match:
                run_id, layer_str = frame_match.group(1), frame_match.group(2)
                try:
                    png = read_frame_png(resolved_runs, run_id, int(layer_str))
                except FrameNotRecorded as exc:
                    self._send_json(
                        404,
                        {
                            "error": "frame_not_recorded",
                            "detail": str(exc),
                            "frames_recorded": exc.frames_recorded,
                        },
                    )
                    return
                except RunNotFound as exc:
                    self._send_json(404, {"error": "not_found", "detail": str(exc)})
                    return
                self._send_png(png)
                return

            detail_match = _RUN_DETAIL_RE.match(path)
            if detail_match:
                run_id = detail_match.group(1)
                try:
                    detail = get_run_detail(resolved_runs, run_id)
                except RunNotFound as exc:
                    self._send_json(404, {"error": "not_found", "detail": str(exc)})
                    return
                self._send_json(200, detail)
                return

            self._send_json(404, {"error": "not_found", "detail": f"no route for {path}"})

        def _reject_write(self) -> None:
            raw_len = self.headers.get("Content-Length")
            if raw_len:
                try:
                    length = int(raw_len)
                except ValueError:
                    length = 0
                if length > 0:
                    self.rfile.read(min(length, 1024 * 1024))
            self._send_json(
                405, {"error": "method_not_allowed", "detail": "read-only API"}
            )

        do_POST = _reject_write  # noqa: N815
        do_PUT = _reject_write  # noqa: N815
        do_PATCH = _reject_write  # noqa: N815
        do_DELETE = _reject_write  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return DashboardHandler


def create_server(
    runs_dir: str | Path = "runs", *, port: int = 8765
) -> ThreadingHTTPServer:
    """Bind the read-only dashboard API strictly to 127.0.0.1."""
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(Path(runs_dir)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gbac.api",
        description="Read-only local API over recorded GBAC runs (127.0.0.1 only).",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    server = create_server(args.runs_dir, port=args.port)
    host, actual_port = server.server_address
    print(f"GBAC read-only API listening on http://{host}:{actual_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

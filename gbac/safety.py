"""Shared best-effort heater shutdown helper for abort and stop paths."""

from __future__ import annotations

import sys
from typing import Any

from .audit import AuditLog
from .moonraker import MoonrakerError
from .serial_transport import parse_m105


def _read_heater_targets(client: Any) -> tuple[float | None, float | None]:
    """Read M105 (or PrinterState) once and return (hotend_target, bed_target)."""
    if hasattr(client, "keepalive"):
        reply = client.keepalive()
        _ht, hotend_target, _bt, bed_target = parse_m105(reply)
        return (hotend_target, bed_target)
    state = client.state()
    return (state.hotend_target, state.bed_target)


def safe_heaters_off(
    client: Any,
    mode: str,
    reason: str,
    audit: AuditLog | None = None,
    *,
    layer: int | None = None,
) -> dict[str, Any]:
    """Turn hotend and bed heaters off safely without ever raising.

    In ``dryrun`` mode, nothing is sent to the printer and the returned dict
    explicitly records ``status="skipped_dryrun"``. Otherwise, calls
    ``client.heaters_off()`` (or falls back to ``M104 S0\\nM140 S0``), reads
    back ``M105`` once to record the resulting ``hotend_target`` and
    ``bed_target``, logs a ``heaters_off`` audit event, and prints one summary
    line to stderr.
    """
    result: dict[str, Any]
    try:
        if mode == "dryrun":
            result = {
                "status": "skipped_dryrun",
                "reason": reason,
                "sent": False,
                "hotend_target": None,
                "bed_target": None,
                "error": None,
            }
        else:
            if hasattr(client, "heaters_off"):
                client.heaters_off()
            else:
                client.gcode_script("M104 S0\nM140 S0")
            hotend_target: float | None = None
            bed_target: float | None = None
            readback_error: str | None = None
            status = "sent"
            try:
                hotend_target, bed_target = _read_heater_targets(client)
            except (MoonrakerError, Exception) as rb_exc:  # noqa: BLE001
                status = "readback_failed"
                readback_error = f"{type(rb_exc).__name__}: {rb_exc}"
            result = {
                "status": status,
                "reason": reason,
                "sent": True,
                "hotend_target": hotend_target,
                "bed_target": bed_target,
                "error": readback_error,
            }
    except Exception as exc:  # noqa: BLE001
        result = {
            "status": "error",
            "reason": reason,
            "sent": False,
            "hotend_target": None,
            "bed_target": None,
            "error": f"{type(exc).__name__}: {exc}",
        }

    if audit is not None:
        try:
            audit.write(
                stage="safety",
                event="heaters_off",
                payload=result,
                layer=layer,
            )
        except Exception:  # noqa: BLE001
            pass

    try:
        print(
            f"[safety] heaters_off status={result['status']} reason={reason} "
            f"hotend_target={result['hotend_target']} bed_target={result['bed_target']}"
            + (f" error={result['error']}" if result.get("error") else ""),
            file=sys.stderr,
            flush=True,
        )
    except Exception:  # noqa: BLE001
        pass

    return result

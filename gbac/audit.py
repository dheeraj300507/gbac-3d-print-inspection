"""Append-only JSONL audit log.

One record per event, in the shape the design fixes:

    {ts, run_id, layer, stage, event, model, inputs_ref, payload, mode}

Append only. Nothing here rewrites or truncates a line, because the log is the
only record of what the loop decided and why.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

# Event names fixed by the design. Kept here so a typo is a KeyError, not a new
# event type nobody queries for.
EVENTS = frozenset(
    {
        "layer_captured",
        "capture_failed",
        "capture_abandoned",
        "vision_result",
        "llm_exchange",
        "gate_verdict",
        "retake_skipped",
        "supervisor_decision",
        "plan_proposed",
        "command_validated",
        "command_rejected",
        "command_sent",
        "command_withheld",
        "fix_verified",
        "fix_rolled_back",
        "verify_skipped",
        "human_flagged",
        "print_resumed",
        "print_paused",
        "print_stopped",
        "heaters_off",
        "guard_blocked",
        "guard_passed",
        "run_finished",
    }
)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class AuditLog:
    def __init__(self, path: str | Path, run_id: str, mode: str) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self.mode = mode
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(
        self,
        *,
        stage: str,
        event: str,
        payload: Any = None,
        layer: int | None = None,
        model: str | None = None,
        inputs_ref: str | None = None,
    ) -> dict[str, Any]:
        if event not in EVENTS:
            raise KeyError(f"unknown audit event {event!r}")
        record = {
            "ts": now_iso(),
            "run_id": self.run_id,
            "layer": layer,
            "stage": stage,
            "event": event,
            "model": model,
            "inputs_ref": inputs_ref,
            "payload": payload,
            "mode": self.mode,
        }
        line = json.dumps(record, default=str) + "\n"
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line)
        return record

    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with open(self.path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

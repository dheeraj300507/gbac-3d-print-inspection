"""Node 7, the executor. A thin wrapper around Moonraker's gcode script call.

Three rules, and they are the whole module:

  1. It sends only commands the validator allowed, in this same cycle.
  2. It never sends a refused plan, and it raises rather than sending part of one.
  3. In `dryrun` it sends nothing at all. The commands go to
     runs/<id>/proposed.jsonl for a person to apply.

The readback after the send is the evidence a fix landed. `ok` from
gcode.script is not evidence, and neither is the planner's word.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .moonraker import MoonrakerError, PrinterState
from .printer_client import PrinterClient
from .validator import ValidationVerdict, parse_command


@dataclass(frozen=True)
class ExecutionResult:
    plan_id: str
    layer: int
    mode: str
    sent: tuple[dict[str, Any], ...]
    readback: dict[str, Any]
    all_ok: bool
    error: str | None
    withheld: bool
    resume_sent: bool
    audit_events: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "layer": self.layer,
            "mode": self.mode,
            "sent": [dict(item) for item in self.sent],
            "readback": self.readback,
            "all_ok": self.all_ok,
            "error": self.error,
            "withheld": self.withheld,
            "resume_sent": self.resume_sent,
            "audit_events": [dict(item) for item in self.audit_events],
        }


def inverse_command(command: str, before: PrinterState) -> str | None:
    """The command that puts a lever back where it was before the fix.

    Used for a rollback when a fix made things worse or did nothing. The rollback
    is not trusted either: it goes through the validator like any other command,
    and a human is flagged if the validator refuses it.
    """
    family, _params, error = parse_command(command)
    if error is not None:
        return None
    if family == "M221":
        return f"M221 S{int(round(before.extrude_factor * 100))}"
    if family == "M220":
        return f"M220 S{int(round(before.speed_factor * 100))}"
    if family == "M104":
        return f"M104 S{int(round(before.hotend_target))}"
    if family == "SET_GCODE_OFFSET":
        if before.z_offset_mm is None:
            return None
        return f"SET_GCODE_OFFSET Z={before.z_offset_mm:g}"
    if family == "M206":
        if before.z_offset_mm is None:
            return None
        return f"M206 Z{before.z_offset_mm:g}"
    return None


class Executor:
    def __init__(
        self,
        client: PrinterClient,
        *,
        mode: str,
        runs_dir: str | Path,
        run_id: str,
    ) -> None:
        self.client = client
        self.mode = mode
        self.runs_dir = Path(runs_dir)
        self.run_id = run_id

    def execute(self, verdict: ValidationVerdict, layer: int) -> ExecutionResult:
        if not verdict.allowed:
            raise ValueError(
                f"refusing to execute plan {verdict.plan_id}: the validator did "
                f"not allow it ({verdict.failed_rule})"
            )
        commands = verdict.approved_commands

        if self.mode == "dryrun":
            path = self.runs_dir / self.run_id / "proposed.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "ts": datetime.now().astimezone().isoformat(
                                timespec="seconds"
                            ),
                            "plan_id": verdict.plan_id,
                            "layer": layer,
                            "commands": list(commands),
                            "note": "dryrun: apply by hand, nothing was sent",
                        }
                    )
                    + "\n"
                )
            try:
                readback = self.client.state().to_dict()
            except MoonrakerError as exc:
                result = ExecutionResult(
                    plan_id=verdict.plan_id,
                    layer=layer,
                    mode=self.mode,
                    sent=(),
                    readback={},
                    all_ok=False,
                    error=f"readback failed: {exc}",
                    withheld=True,
                    resume_sent=False,
                    audit_events=(
                        {
                            "event": "command_withheld",
                            "plan_id": verdict.plan_id,
                            "commands": list(commands),
                        },
                    ),
                )
                raise MoonrakerError(
                    f"readback failed in dryrun: {exc}",
                    status_code=getattr(exc, "status_code", None),
                    kind="readback_failed",
                    execution_result=result,
                ) from exc
            return ExecutionResult(
                plan_id=verdict.plan_id,
                layer=layer,
                mode=self.mode,
                sent=(),
                readback=readback,
                all_ok=True,
                error=None,
                withheld=True,
                resume_sent=False,
                audit_events=(
                    {
                        "event": "command_withheld",
                        "plan_id": verdict.plan_id,
                        "commands": list(commands),
                    },
                ),
            )

        sent: list[dict[str, Any]] = []
        error: str | None = None
        for index, command in enumerate(commands):
            entry: dict[str, Any] = {
                "index": index,
                "command": command,
                "sent_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "http_status": None,
                "moonraker_result": None,
                "ok": False,
            }
            try:
                entry["moonraker_result"] = self.client.gcode_script(command)
                entry["http_status"] = 200
                entry["ok"] = True
            except MoonrakerError as exc:
                entry["moonraker_result"] = str(exc)
                error = str(exc)
                sent.append(entry)
                break
            sent.append(entry)

        readback_error: MoonrakerError | None = None
        try:
            readback = self.client.state().to_dict()
        except MoonrakerError as exc:
            readback = {}
            readback_error = exc
            error = f"readback failed: {exc}" if error is None else f"{error}; readback failed: {exc}"
        all_ok = (
            readback_error is None
            and len(sent) == len(commands)
            and all(item["ok"] for item in sent)
        )
        result = ExecutionResult(
            plan_id=verdict.plan_id,
            layer=layer,
            mode=self.mode,
            sent=tuple(sent),
            readback=readback,
            all_ok=all_ok,
            error=error,
            withheld=False,
            resume_sent=False,
            audit_events=tuple(
                {"event": "command_sent", **item} for item in sent if item["ok"]
            ),
        )
        if readback_error is not None:
            raise MoonrakerError(
                f"readback failed after send: {readback_error}",
                status_code=getattr(readback_error, "status_code", None),
                kind="readback_failed",
                execution_result=result,
            ) from readback_error
        return result

    def resume(self) -> bool:
        """Resume the print. Withheld in dryrun; recorded in mock."""
        if self.mode == "dryrun":
            return False
        self.client.resume()
        return True

    def cancel(self) -> bool:
        if self.mode == "dryrun":
            return False
        self.client.cancel()
        return True

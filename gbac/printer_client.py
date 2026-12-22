"""Printer client protocol shared across Moonraker, Serial, and Mock backends."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from .moonraker import PrinterState


@runtime_checkable
class PrinterClient(Protocol):
    """High-level printer interface consumed by the pipeline, capture, and executor."""

    def state(self) -> PrinterState:
        ...

    def gcode_script(self, script: str) -> str:
        ...

    def resume(self) -> str:
        ...

    def info(self) -> dict[str, Any]:
        ...

    def objects_list(self) -> dict[str, Any]:
        ...

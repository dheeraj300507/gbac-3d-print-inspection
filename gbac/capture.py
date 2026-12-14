"""Node 1, capture. Photograph the top layer and read printer state.

The capture node does not know whether the frame is real or simulated: it is
handed a FrameSource. That is the one rule the simulator spec sets for the camera
contract, and it is why the same code runs against the replay folder, the G-code
rasterizer, and the printer's snapshot endpoint.

Capture never moves the toolhead and never commands anything.
"""

from __future__ import annotations

import hashlib
import io
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Protocol

import requests
from PIL import Image, UnidentifiedImageError

from .moonraker import MoonrakerClient, PrinterState
from .rasterizer import (
    BBOX_MARGIN_MM,
    NOZZLE_WIDTH_MM,
    PX_PER_MM,
    parse_gcode,
    render_parsed_layer,
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class FrameMissing(RuntimeError):
    """No frame for this layer, and no camera to take one."""


class CorruptFrameError(FrameMissing):
    """Frame bytes were empty, truncated, or not a decodable image."""


@dataclass(frozen=True)
class CaptureBundle:
    run_id: str
    layer: int
    captured_at: str
    mode: str
    images: dict[str, dict[str, Any]]
    state: dict[str, Any]
    capture_attempt: int
    head_parked_ack: bool | None
    settle_ms: int
    top_bytes: bytes = b""
    front_bytes: bytes = b""

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "layer": self.layer,
            "captured_at": self.captured_at,
            "mode": self.mode,
            "images": self.images,
            "state": self.state,
            "capture_attempt": self.capture_attempt,
            "head_parked_ack": self.head_parked_ack,
            "settle_ms": self.settle_ms,
        }


class FrameSource(Protocol):
    def frame(self, layer: int, attempt: int) -> bytes:
        ...

    def describe(self) -> str:
        """One word for the audit log: replay, http, raster, or none."""
        ...


class DirectoryFrameSource:
    """Replay source: `<dir>/layer_0001.jpg` or `<dir>/layer_0001.png`."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def describe(self) -> str:
        return "replay"

    def frame(self, layer: int, attempt: int) -> bytes:
        for ext in ("png", "jpg"):
            path = self.directory / f"layer_{layer:04d}.{ext}"
            if path.exists():
                return path.read_bytes()
        raise FrameMissing(
            f"no frame at {self.directory / f'layer_{layer:04d}.jpg'}. "
            "Drop recorded frames here or set CAMERA_TOP_URL to a snapshot endpoint."
        )


class HttpFrameSource:
    """mjpg-streamer snapshot: `http://<host>:8080/?action=snapshot`."""

    def __init__(
        self,
        url: str,
        timeout_s: float = 5.0,
        *,
        retries: int = 2,
        retry_delay_s: float = 0.2,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self.retries = retries
        self.retry_delay_s = retry_delay_s
        self._sleep = sleep_fn

    def describe(self) -> str:
        return "http"

    def frame(self, layer: int, attempt: int) -> bytes:
        max_attempts = 1 + max(0, self.retries)
        last_detail = "unknown error"
        for idx in range(max_attempts):
            try:
                response = requests.get(self.url, timeout=self.timeout_s)
                if response.status_code >= 400:
                    last_detail = f"HTTP {response.status_code}"
                elif not response.content:
                    last_detail = "empty response body"
                else:
                    return response.content
            except requests.RequestException as exc:
                last_detail = str(exc)
            if idx < max_attempts - 1 and self.retry_delay_s > 0:
                self._sleep(self.retry_delay_s)
        raise FrameMissing(
            f"snapshot failed at {self.url} after {max_attempts} attempt(s): {last_detail}"
        )


class RasterFrameSource:
    """Deterministic G-code rasterizer frame source rendering PNG bytes per layer."""

    def __init__(
        self,
        gcode_path: str | Path,
        *,
        px_per_mm: float = PX_PER_MM,
        margin_mm: float = BBOX_MARGIN_MM,
        nozzle_width_mm: float = NOZZLE_WIDTH_MM,
    ) -> None:
        self.gcode_path = Path(gcode_path)
        self.px_per_mm = px_per_mm
        self.margin_mm = margin_mm
        self.nozzle_width_mm = nozzle_width_mm
        self._layers: dict[int, list[Any]] = {}
        self._bbox: tuple[float, float, float, float] | None = None
        if self.gcode_path.is_file():
            try:
                with open(self.gcode_path, "r", encoding="utf-8", errors="replace") as handle:
                    self._layers, self._bbox = parse_gcode(
                        handle,
                        margin_mm=margin_mm,
                        default_width_mm=nozzle_width_mm,
                    )
            except ValueError:
                self._layers = {}
                self._bbox = None

    @property
    def has_path_data(self) -> bool:
        return bool(self._layers) and self._bbox is not None

    def describe(self) -> str:
        return "raster"

    def frame(self, layer: int, attempt: int) -> bytes:
        if not self.has_path_data or self._bbox is None or layer not in self._layers:
            return b""
        rendered = render_parsed_layer(
            self._layers[layer],
            layer,
            self._bbox,
            px_per_mm=self.px_per_mm,
            nozzle_width_mm=self.nozzle_width_mm,
        )
        buf = io.BytesIO()
        rendered.image.save(buf, format="PNG")
        return buf.getvalue()


class NoFrameSource:
    """Explicit no-frame source when a job has no extrusion path data or camera."""

    def frame(self, layer: int, attempt: int) -> bytes:
        return b""

    def describe(self) -> str:
        return "none"


class PlaceholderFrameSource:
    """Legacy in-memory byte stub used only by isolated HTTP LLM unit tests."""

    def frame(self, layer: int, attempt: int) -> bytes:
        return b"GBAC-PLACEHOLDER-FRAME-" + f"{layer:04d}".encode("ascii")

    def describe(self) -> str:
        return "placeholder"


def _sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _normalize_to_png_bytes(blob: bytes) -> bytes | None:
    """Return PNG bytes if `blob` is a valid PNG or decodable image, else None."""
    if not blob:
        return None
    try:
        with Image.open(io.BytesIO(blob)) as img:
            img.verify()
        with Image.open(io.BytesIO(blob)) as img:
            img.load()
            if blob.startswith(_PNG_MAGIC) and img.format == "PNG":
                return blob
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        return None


def _head_clear_of_part(
    position: tuple[float, float, float],
    bounds: tuple[float, float, float, float] | None,
    margin_mm: float = 20.0,
) -> bool | None:
    """Is the nozzle clear of the part? Unknown without part bounds."""
    if bounds is None:
        return None
    x_min, y_min, x_max, y_max = bounds
    x, y = position[0], position[1]
    return not (
        x_min - margin_mm <= x <= x_max + margin_mm
        and y_min - margin_mm <= y <= y_max + margin_mm
    )


class CaptureNode:
    def __init__(
        self,
        client: MoonrakerClient,
        frame_source: FrameSource,
        *,
        runs_dir: str | Path,
        run_id: str,
        mode: str,
        settle_ms: int = 500,
        part_bounds_mm: tuple[float, float, float, float] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.frame_source = frame_source
        self.runs_dir = Path(runs_dir)
        self.run_id = run_id
        self.mode = mode
        self.settle_ms = settle_ms
        self.part_bounds_mm = part_bounds_mm
        self._sleep = sleep_fn

    def capture(self, layer: int, attempt: int = 1) -> CaptureBundle:
        state: PrinterState = self.client.state()
        if self.settle_ms > 0 and self.mode not in ("mock", "software_loop"):
            self._sleep(self.settle_ms / 1000.0)
        raw_blob = self.frame_source.frame(layer, attempt)
        source_kind = self.frame_source.describe()
        png_bytes = (
            _normalize_to_png_bytes(raw_blob)
            if source_kind != "placeholder"
            else None
        )

        if source_kind == "http" or (
            self.mode in ("dryrun", "live")
            and source_kind not in ("none", "placeholder")
        ):
            if source_kind == "http" and not raw_blob:
                raise CorruptFrameError(
                    f"empty frame from {source_kind} at layer {layer}"
                )
            if raw_blob and png_bytes is None:
                raise CorruptFrameError(
                    f"corrupt or non-image frame bytes ({len(raw_blob)} bytes) "
                    f"from {source_kind} at layer {layer}"
                )

        if png_bytes is not None:
            frames_dir = self.runs_dir / self.run_id / "frames"
            frames_dir.mkdir(parents=True, exist_ok=True)
            path = frames_dir / f"{layer}.png"
            path.write_bytes(png_bytes)
            top_bytes = png_bytes
            top_meta = {
                "path": str(path),
                "sha256": _sha256(png_bytes),
                "bytes": len(png_bytes),
                "status": "present",
                "source": source_kind,
            }
        else:
            top_bytes = raw_blob if source_kind in ("placeholder", "replay") else b""
            top_meta = {
                "path": None,
                "sha256": _sha256(top_bytes) if top_bytes else None,
                "bytes": len(top_bytes),
                "status": "not_recorded",
                "source": source_kind,
            }

        images = {
            "top": top_meta,
            "front": {
                "path": None,
                "sha256": None,
                "bytes": 0,
                "status": "not_configured",
            },
        }
        return CaptureBundle(
            run_id=self.run_id,
            layer=layer,
            captured_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            mode=self.mode,
            images=images,
            state=state.to_dict(),
            capture_attempt=attempt,
            head_parked_ack=_head_clear_of_part(state.position, self.part_bounds_mm),
            settle_ms=self.settle_ms,
            top_bytes=top_bytes,
        )

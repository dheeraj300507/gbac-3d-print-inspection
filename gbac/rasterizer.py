"""Deterministic top-down G-code extrusion path rasterizer.

Renders one layer's commanded extrusion geometry into a grayscale image cropped
to the job-wide part bounding box plus a fixed 5 mm margin at 10 px/mm, with
frame dimensions rounded up to a multiple of 3 for the verifier's 3x3 grid.

Bead width is modulated continuously by the commanded extrusion ratio (actual
dE/mm divided by nominal E/mm from the commanded line width, layer height, and
1.75 mm filament cross-section). Rendering is supersampled at 8x (80 px/mm)
with integer stroke widths (clamped via ``max(1, ...)`` only at the
supersampled scale) and box-downsampled back to 10 px/mm without rounding the
stroke width. Below roughly 0.25x flow the downsampled width saturates toward
sub-pixel thickness (and reaches the 1 px supersampled floor around 0.03x), so
the roughness metric stops being monotonic there. No camera simulation,
lighting, blur, or noise is applied.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw

PX_PER_MM = 10.0
SUPERSAMPLE_FACTOR = 8
BBOX_MARGIN_MM = 5.0
NOZZLE_WIDTH_MM = 0.4
DEFAULT_LAYER_HEIGHT_MM = 0.2
FILAMENT_DIAMETER_MM = 1.75
FILAMENT_AREA_MM2 = math.pi * (FILAMENT_DIAMETER_MM / 2.0) ** 2
RASTER_MODE = "L"

_LAYER_CHANGE_RE = re.compile(r"^;\s*LAYER_CHANGE\b", re.IGNORECASE)
_CURRENT_LAYER_RE = re.compile(r"^SET_PRINT_STATS_INFO\b.*\bCURRENT_LAYER=(\d+)")
_CURA_LAYER_RE = re.compile(r"^;\s*LAYER:(\d+)\b", re.IGNORECASE)
_WIDTH_COMMENT_RE = re.compile(r"^;\s*WIDTH:([-+]?(?:\d+(?:\.\d*)?|\.\d+))\b", re.IGNORECASE)
_HEIGHT_COMMENT_RE = re.compile(r"^;\s*HEIGHT:([-+]?(?:\d+(?:\.\d*)?|\.\d+))\b", re.IGNORECASE)
_PARAM_RE = re.compile(r"([XYEFxyef])\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))")


@dataclass(frozen=True)
class ExtrusionSegment:
    layer: int
    x0: float
    y0: float
    x1: float
    y1: float
    de: float
    width_mm: float = NOZZLE_WIDTH_MM
    height_mm: float = DEFAULT_LAYER_HEIGHT_MM

    @property
    def flow_ratio(self) -> float:
        length_mm = math.hypot(self.x1 - self.x0, self.y1 - self.y0)
        if length_mm <= 0.0:
            return 0.0
        nominal_e_per_mm = (self.width_mm * self.height_mm) / FILAMENT_AREA_MM2
        return (self.de / length_mm) / nominal_e_per_mm


@dataclass(frozen=True)
class RasterFrame:
    """One rasterized layer together with its fixed scale and job bounding box."""

    image: Image.Image
    layer: int
    px_per_mm: float
    bbox: tuple[float, float, float, float]


def _round_up_multiple_of_3(value: int) -> int:
    return ((value + 2) // 3) * 3


def _parse_params(command_body: str) -> dict[str, float]:
    return {
        letter.upper(): float(num) for letter, num in _PARAM_RE.findall(command_body)
    }


def parse_gcode(
    lines: Iterable[str],
    *,
    margin_mm: float = BBOX_MARGIN_MM,
    default_width_mm: float = NOZZLE_WIDTH_MM,
    default_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
) -> tuple[dict[int, list[ExtrusionSegment]], tuple[float, float, float, float]]:
    """Parse extruding XY segments per layer and compute the job-wide part bbox."""
    if margin_mm < 0:
        raise ValueError(f"margin_mm must be non-negative, got {margin_mm!r}")
    layers: dict[int, list[ExtrusionSegment]] = {}
    current_layer = 0
    saw_explicit_layer = False
    abs_xyz = True
    abs_e = True
    x = 0.0
    y = 0.0
    e = 0.0
    current_width_mm = default_width_mm
    current_height_mm = default_height_mm

    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue

        width_match = _WIDTH_COMMENT_RE.match(stripped)
        if width_match:
            val = float(width_match.group(1))
            if val > 0.0:
                current_width_mm = val
            continue

        height_match = _HEIGHT_COMMENT_RE.match(stripped)
        if height_match:
            val = float(height_match.group(1))
            if val > 0.0:
                current_height_mm = val
            continue

        if _LAYER_CHANGE_RE.match(stripped):
            current_layer += 1
            saw_explicit_layer = True
            layers.setdefault(current_layer, [])
            continue

        cur_match = _CURRENT_LAYER_RE.match(stripped)
        if cur_match:
            current_layer = int(cur_match.group(1))
            saw_explicit_layer = True
            layers.setdefault(current_layer, [])
            continue

        if not saw_explicit_layer:
            cura_match = _CURA_LAYER_RE.match(stripped)
            if cura_match:
                current_layer = int(cura_match.group(1)) + 1
                layers.setdefault(current_layer, [])
                continue

        code_part = stripped.split(";", 1)[0].strip()
        if not code_part:
            continue

        tokens = code_part.split()
        cmd = tokens[0].upper()

        if cmd == "G90":
            abs_xyz = True
            continue
        if cmd == "G91":
            abs_xyz = False
            continue
        if cmd == "M82":
            abs_e = True
            continue
        if cmd == "M83":
            abs_e = False
            continue

        if cmd == "G92":
            params = _parse_params(code_part[len(cmd) :])
            if "X" in params:
                x = params["X"]
            if "Y" in params:
                y = params["Y"]
            if "E" in params:
                e = params["E"]
            continue

        if cmd not in ("G0", "G1"):
            continue

        params = _parse_params(code_part[len(cmd) :])
        nx = (params["X"] if abs_xyz else x + params["X"]) if "X" in params else x
        ny = (params["Y"] if abs_xyz else y + params["Y"]) if "Y" in params else y

        de = 0.0
        if "E" in params:
            if abs_e:
                de = params["E"] - e
                e = params["E"]
            else:
                de = params["E"]
                e += params["E"]

        if cmd == "G1" and de > 0.0 and (nx != x or ny != y) and current_layer >= 1:
            seg = ExtrusionSegment(
                layer=current_layer,
                x0=x,
                y0=y,
                x1=nx,
                y1=ny,
                de=de,
                width_mm=current_width_mm,
                height_mm=current_height_mm,
            )
            layers.setdefault(current_layer, []).append(seg)
            min_x = min(min_x, x, nx)
            min_y = min(min_y, y, ny)
            max_x = max(max_x, x, nx)
            max_y = max(max_y, y, ny)

        x, y = nx, ny

    if not math.isfinite(min_x):
        raise ValueError("G-code contains no extruding layer geometry")

    bbox = (
        min_x - margin_mm,
        min_y - margin_mm,
        max_x + margin_mm,
        max_y + margin_mm,
    )
    return layers, bbox


def render_parsed_layer(
    segments: Iterable[ExtrusionSegment],
    layer: int,
    bbox: tuple[float, float, float, float],
    *,
    px_per_mm: float = PX_PER_MM,
    nozzle_width_mm: float = NOZZLE_WIDTH_MM,
    flow_override: float | None = None,
) -> RasterFrame:
    """Render pre-parsed segments for one layer against a fixed job bbox.

    Draws at 8x supersampling (80 px/mm) with integer stroke widths modulated by
    the extrusion ratio, then box-downsamples back to ``px_per_mm`` (10 px/mm).
    Below roughly 0.25x flow, downsampled bead thickness saturates and the
    roughness metric stops being monotonic.
    """
    if px_per_mm <= 0:
        raise ValueError(f"px_per_mm must be positive, got {px_per_mm!r}")
    if nozzle_width_mm <= 0:
        raise ValueError(f"nozzle_width_mm must be positive, got {nozzle_width_mm!r}")
    if flow_override is not None and flow_override <= 0:
        raise ValueError(f"flow_override must be positive, got {flow_override!r}")

    x_min, y_min, x_max, y_max = bbox
    width_px = max(3, _round_up_multiple_of_3(math.ceil((x_max - x_min) * px_per_mm)))
    height_px = max(3, _round_up_multiple_of_3(math.ceil((y_max - y_min) * px_per_mm)))

    hi_px_per_mm = px_per_mm * SUPERSAMPLE_FACTOR
    hi_width_px = width_px * SUPERSAMPLE_FACTOR
    hi_height_px = height_px * SUPERSAMPLE_FACTOR

    img_hi = Image.new(RASTER_MODE, (hi_width_px, hi_height_px), 0)
    draw = ImageDraw.Draw(img_hi)

    for seg in segments:
        ratio = flow_override if flow_override is not None else seg.flow_ratio
        # Clamp at 1 px only at the supersampled scale; no round() on stroke width.
        # Tiny eps avoids dropping exact integers (e.g. 17.99997 from 5-dec G-code) by 1 px.
        stroke_px = max(1, int(seg.width_mm * ratio * hi_px_per_mm + 1e-4))
        p0 = ((seg.x0 - x_min) * hi_px_per_mm, (y_max - seg.y0) * hi_px_per_mm)
        p1 = ((seg.x1 - x_min) * hi_px_per_mm, (y_max - seg.y1) * hi_px_per_mm)
        if p1 < p0:
            p0, p1 = p1, p0
        draw.line([p0, p1], fill=255, width=stroke_px)

    img = img_hi.resize((width_px, height_px), Image.Resampling.BOX)
    img.info["px_per_mm"] = px_per_mm
    img.info["bbox"] = bbox
    return RasterFrame(image=img, layer=layer, px_per_mm=px_per_mm, bbox=bbox)


def _render_from_lines(
    lines: Iterable[str],
    layer: int,
    *,
    px_per_mm: float,
    margin_mm: float,
    nozzle_width_mm: float,
    flow_override: float | None,
    source_name: str,
) -> RasterFrame:
    if layer < 1:
        raise ValueError(f"layer must be >= 1, got {layer}")
    layers, bbox = parse_gcode(
        lines,
        margin_mm=margin_mm,
        default_width_mm=nozzle_width_mm,
    )
    if layer not in layers:
        raise ValueError(f"layer {layer} not found in {source_name}")
    return render_parsed_layer(
        layers[layer],
        layer,
        bbox,
        px_per_mm=px_per_mm,
        nozzle_width_mm=nozzle_width_mm,
        flow_override=flow_override,
    )


def render_gcode_text(
    gcode_text: str,
    layer: int,
    *,
    px_per_mm: float = PX_PER_MM,
    margin_mm: float = BBOX_MARGIN_MM,
    nozzle_width_mm: float = NOZZLE_WIDTH_MM,
    flow_override: float | None = None,
) -> RasterFrame:
    """Parse G-code text and render one layer into a RasterFrame."""
    return _render_from_lines(
        gcode_text.splitlines(),
        layer,
        px_per_mm=px_per_mm,
        margin_mm=margin_mm,
        nozzle_width_mm=nozzle_width_mm,
        flow_override=flow_override,
        source_name="G-code",
    )


def render_layer(
    gcode_path: str | Path,
    layer: int,
    *,
    px_per_mm: float = PX_PER_MM,
    margin_mm: float = BBOX_MARGIN_MM,
    nozzle_width_mm: float = NOZZLE_WIDTH_MM,
    flow_override: float | None = None,
) -> RasterFrame:
    """Render one layer of a `.gcode` file into a RasterFrame."""
    if layer < 1:
        raise ValueError(f"layer must be >= 1, got {layer}")
    path = Path(gcode_path)
    if not path.is_file():
        raise FileNotFoundError(f"G-code file not found: {path}")
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return _render_from_lines(
            handle,
            layer,
            px_per_mm=px_per_mm,
            margin_mm=margin_mm,
            nozzle_width_mm=nozzle_width_mm,
            flow_override=flow_override,
            source_name=str(path),
        )

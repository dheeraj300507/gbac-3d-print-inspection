"""Node 8, the verifier. Code in version one.

The design never fixed a tolerance for "did the defect region improve", and this
module refuses to invent one. With no tolerance configured, the answer is
`inconclusive` with reason `tolerance_unset`, and the supervisor flags a human.
That is the honest answer until somebody measures a threshold on real frames.

ScriptedVerifier is the simulator's Mode A oracle: it returns verdicts the harness
told it to return, so the loop's failure paths can be tested with no GPU and no
pixels. It is not a verifier and its output is not evidence about a print.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple

import numpy as np
from PIL import Image

VERDICTS = ("better", "no_change", "worse", "inconclusive")

REGIONS = frozenset(
    {"top_left", "top_right", "bottom_left", "bottom_right", "center", "full"}
)

_REGION_GRID = {
    "top_left": (0, 0),
    "top_right": (0, 2),
    "bottom_left": (2, 0),
    "bottom_right": (2, 2),
    "center": (1, 1),
}

METRIC_NAME = "delta_roughness"


class CompareScore(NamedTuple):
    score: float
    metric: str


def region_slice(height: int, width: int, region: str) -> tuple[slice, slice]:
    """Map one of the six vision zones onto a 3x3 grid (or full frame).

    Regions are part-relative for rasterized frames and bed-relative for camera frames.
    """
    if region not in REGIONS:
        raise ValueError(f"unknown region {region!r}")
    if height < 3 or width < 3:
        raise ValueError(f"frame dimensions {width}x{height} are too small for 3x3 grid")
    if region == "full":
        return slice(0, height), slice(0, width)
    row_idx, col_idx = _REGION_GRID[region]
    row_bounds = (0, height // 3, (2 * height) // 3, height)
    col_bounds = (0, width // 3, (2 * width) // 3, width)
    return (
        slice(row_bounds[row_idx], row_bounds[row_idx + 1]),
        slice(col_bounds[col_idx], col_bounds[col_idx + 1]),
    )


def _array_from_pil(img: Image.Image) -> tuple[np.ndarray, tuple[int, int], str]:
    shape = (img.height, img.width)
    mode = img.mode
    gray = np.asarray(img.convert("L"), dtype=np.float64) / 255.0
    return gray, shape, mode


def _load_frame_with_meta(frame: Any) -> tuple[np.ndarray, tuple[int, int], str]:
    """Decode a frame to ([0, 1] float64 gray, (height, width), mode)."""
    if frame is None:
        raise ValueError("frame is None")
    if hasattr(frame, "image") and isinstance(frame.image, Image.Image):
        frame = frame.image
    if hasattr(frame, "top_bytes"):
        raw_bytes = getattr(frame, "top_bytes", b"")
        if raw_bytes:
            frame = raw_bytes
        else:
            top_path = getattr(frame, "images", {}).get("top", {}).get("path")
            if not top_path:
                raise ValueError("CaptureBundle has neither top_bytes nor top image path")
            frame = Path(top_path)

    if isinstance(frame, np.ndarray):
        arr = np.asarray(frame, dtype=np.float64)
        if arr.ndim == 2:
            shape = (arr.shape[0], arr.shape[1])
            mode = "L"
        elif arr.ndim == 3:
            shape = (arr.shape[0], arr.shape[1])
            channels = arr.shape[2]
            if channels == 1:
                mode = "L"
                arr = arr[..., 0]
            elif channels in (3, 4):
                mode = "RGB" if channels == 3 else "RGBA"
                rgb = arr[..., :3]
                arr = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
            else:
                raise ValueError(f"unsupported channel count {channels}")
        else:
            raise ValueError(f"expected 2D or 3D array, got shape {arr.shape}")
        if arr.max(initial=0.0) > 1.0:
            arr = arr / 255.0
        return np.clip(arr, 0.0, 1.0), shape, mode

    if isinstance(frame, Image.Image):
        return _array_from_pil(frame)

    if isinstance(frame, (bytes, bytearray)):
        try:
            with Image.open(io.BytesIO(frame)) as img:
                return _array_from_pil(img)
        except OSError as exc:
            raise ValueError(f"could not decode image bytes: {exc}") from exc

    if isinstance(frame, (str, Path)):
        try:
            with Image.open(frame) as img:
                return _array_from_pil(img)
        except OSError as exc:
            raise ValueError(f"could not open image {frame!r}: {exc}") from exc

    raise TypeError(f"unsupported frame type {type(frame).__name__}")


def _region_roughness(patch: np.ndarray) -> float:
    """Mean spatial gradient magnitude after a 3x3 box filter."""
    if patch.shape[0] >= 3 and patch.shape[1] >= 3:
        smoothed = (
            patch[:-2, :-2]
            + patch[:-2, 1:-1]
            + patch[:-2, 2:]
            + patch[1:-1, :-2]
            + patch[1:-1, 1:-1]
            + patch[1:-1, 2:]
            + patch[2:, :-2]
            + patch[2:, 1:-1]
            + patch[2:, 2:]
        ) / 9.0
    else:
        smoothed = patch
    dx = np.abs(smoothed[:, 1:] - smoothed[:, :-1]) if smoothed.shape[1] > 1 else np.zeros((1,))
    dy = np.abs(smoothed[1:, :] - smoothed[:-1, :]) if smoothed.shape[0] > 1 else np.zeros((1,))
    return float(0.5 * (np.mean(dx) + np.mean(dy)))


def compare_frames(before: Any, after: Any, region: str) -> CompareScore:
    """Compute signed change in local gradient roughness (after minus before) in a zone.

    Surface defects such as under-extrusion gaps, over-extrusion ridges, and stringing
    add high-frequency spatial texture that a successful correction removes, so
    measuring roughness(after) - roughness(before) separates improved (negative),
    unchanged (near zero), and worse (positive) frames against the pre-fix baseline.
    Applying a 3x3 box average before finite differences damps single-pixel sensor
    noise while keeping multi-pixel extrusion structure intact.

    What this choice cannot detect: uniform brightness or color shifts, smooth
    geometric displacements without local texture change (such as a clean layer
    shift or smooth curl), and swapping one defect for a different defect of equal
    roughness in the same zone.
    """
    before_arr, before_shape, before_mode = _load_frame_with_meta(before)
    after_arr, after_shape, after_mode = _load_frame_with_meta(after)
    if before_shape != after_shape:
        raise ValueError(
            f"frame size mismatch: before is {before_shape[1]}x{before_shape[0]}, "
            f"after is {after_shape[1]}x{after_shape[0]}"
        )
    if before_mode != after_mode:
        raise ValueError(
            f"frame mode mismatch: before is {before_mode!r}, after is {after_mode!r}"
        )
    rows, cols = region_slice(before_shape[0], before_shape[1], region)
    score = _region_roughness(after_arr[rows, cols]) - _region_roughness(
        before_arr[rows, cols]
    )
    return CompareScore(score=score, metric=METRIC_NAME)


@dataclass(frozen=True)
class VerifyVerdict:
    plan_id: str
    layer: int
    verdict: str
    reason: str
    defect_class: str | None
    region: str
    before_layer: int
    after_layer: int
    rollback: dict[str, Any] | None
    tolerance_used: Any
    attempt_outcome: str
    score: float | None = None

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise ValueError(f"unknown verdict {self.verdict!r}")

    def with_rollback(self, command: str | None, target_value: float | None) -> "VerifyVerdict":
        if command is None:
            return self
        return replace(
            self,
            rollback={
                "command": command,
                "target_value": target_value,
                "validated": False,
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "layer": self.layer,
            "verdict": self.verdict,
            "reason": self.reason,
            "defect_class": self.defect_class,
            "region": self.region,
            "before_layer": self.before_layer,
            "after_layer": self.after_layer,
            "rollback": self.rollback,
            "tolerance_used": self.tolerance_used,
            "attempt_outcome": self.attempt_outcome,
            "score": self.score,
        }


class ScriptedVerifier:
    """Mode A oracle. Deterministic, and deliberately not a measurement."""

    def __init__(self, script: str | Mapping[tuple[int, int], str] = "better") -> None:
        self.script = script

    def verify(
        self,
        *,
        plan_id: str,
        before: Any,
        after: Any,
        fix: Mapping[str, Any],
        defect_class: str | None,
        region: str,
        tolerance: Any = None,
        after_layer: int | None = None,
    ) -> VerifyVerdict:
        before_layer = int(fix["before_layer"])
        resolved_after_layer = (
            int(after_layer) if after_layer is not None else int(fix["fix_layer"])
        )
        if isinstance(self.script, str):
            verdict = self.script
        else:
            verdict = self.script.get((before_layer, resolved_after_layer), "better")
        return VerifyVerdict(
            plan_id=plan_id,
            layer=resolved_after_layer,
            verdict=verdict,
            reason=f"scripted verdict {verdict!r} for layers {before_layer} to {resolved_after_layer}",
            defect_class=defect_class,
            region=region,
            before_layer=before_layer,
            after_layer=resolved_after_layer,
            rollback=None,
            tolerance_used="scripted",
            attempt_outcome=verdict,
        )


class DifferenceVerifier:
    """Compares before/after patches using delta_roughness once a tolerance is set.

    `tolerance` may be a per-region mapping `{region: threshold | None}` (preferred,
    where `None` marks a region with too little material to measure), a scalar
    float, or `None`. With no tolerance set, verify answers `inconclusive` with
    reason `tolerance_unset`.
    """

    def __init__(
        self,
        *,
        tolerance: Mapping[str, float | None] | float | None = None,
        comparer: Callable[[Any, Any, str], Any] | None = None,
    ) -> None:
        if isinstance(tolerance, Mapping):
            validated: dict[str, float | None] = {}
            for key, val in tolerance.items():
                if key not in REGIONS:
                    raise ValueError(f"unknown region in tolerance mapping: {key!r}")
                if val is not None:
                    fval = float(val)
                    if fval < 0:
                        raise ValueError(
                            f"tolerance for {key!r} must be non-negative, got {val!r}"
                        )
                    validated[key] = fval
                else:
                    validated[key] = None
            self.tolerance: Mapping[str, float | None] | float | None = validated
        elif tolerance is not None:
            fval = float(tolerance)
            if fval < 0:
                raise ValueError(f"tolerance must be non-negative, got {tolerance!r}")
            self.tolerance = fval
        else:
            self.tolerance = None
        self.comparer = compare_frames if comparer is None else comparer

    def verify(
        self,
        *,
        plan_id: str,
        before: Any,
        after: Any,
        fix: Mapping[str, Any],
        defect_class: str | None,
        region: str,
        tolerance: Mapping[str, float | None] | float | None = None,
        after_layer: int | None = None,
    ) -> VerifyVerdict:
        before_layer = int(fix["before_layer"])
        resolved_after_layer = (
            int(after_layer) if after_layer is not None else int(fix["fix_layer"])
        )
        raw_tol = tolerance if tolerance is not None else self.tolerance

        def answer(
            verdict: str,
            reason: str,
            tol_used: float | None = None,
            score_val: float | None = None,
        ) -> VerifyVerdict:
            return VerifyVerdict(
                plan_id=plan_id,
                layer=resolved_after_layer,
                verdict=verdict,
                reason=reason,
                defect_class=defect_class,
                region=region,
                before_layer=before_layer,
                after_layer=resolved_after_layer,
                rollback=None,
                tolerance_used=tol_used,
                attempt_outcome=verdict,
                score=score_val,
            )

        if raw_tol is None:
            return answer("inconclusive", "tolerance_unset", None)

        if isinstance(raw_tol, Mapping):
            if region not in raw_tol:
                return answer("inconclusive", f"tolerance_unset:{region}", None)
            region_tol = raw_tol[region]
            if region_tol is None:
                return answer("inconclusive", f"insufficient_material:{region}", None)
            used = float(region_tol)
        else:
            used = float(raw_tol)

        if used < 0:
            raise ValueError(f"tolerance must be non-negative, got {used!r}")
        if before is None or after is None:
            return answer("inconclusive", "missing frame for comparison", used)

        if self.comparer is compare_frames:
            b_arr, b_shape, _ = _load_frame_with_meta(before)
            a_arr, a_shape, _ = _load_frame_with_meta(after)
            if b_shape == a_shape:
                rows, cols = region_slice(b_shape[0], b_shape[1], region)
                b_patch = b_arr[rows, cols]
                a_patch = a_arr[rows, cols]
                if np.ptp(b_patch) == 0.0 and np.ptp(a_patch) == 0.0:
                    return answer(
                        "inconclusive", f"insufficient_material:{region}", used
                    )

        raw = self.comparer(before, after, region)
        if isinstance(raw, tuple):
            score = float(raw[0])
            metric = str(raw[1])
        else:
            score = float(raw)
            metric = "custom"

        if score <= -used:
            return answer("better", f"{metric} {score:+.6f} <= -{used:g}", used, score)
        if score >= used:
            return answer("worse", f"{metric} {score:+.6f} >= +{used:g}", used, score)
        return answer("inconclusive", f"{metric} {score:+.6f} within +/-{used:g}", used, score)

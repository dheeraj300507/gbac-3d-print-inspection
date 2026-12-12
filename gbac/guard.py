"""Pre-execution measurement guard between Gate and Planner/Executor.

Prevents a fixable vision verdict from becoming a printer command unless the
frame's physical measurements confirm the defect:

  1. A configured roughness threshold exists (default None -> fails closed).
  2. The inspected zone's spatial roughness exceeds that configured threshold.
  3. A clean reference frame exists and the zone drifted relative to it in the
     direction the claimed defect class implies (positive roughness delta, plus
     increased interior dark-gap fraction for under-extrusion).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

from .verifier import (
    REGIONS,
    _load_frame_with_meta,
    _region_roughness,
    compare_frames,
    region_slice,
)


@dataclass(frozen=True)
class GuardVerdict:
    layer: int
    allowed: bool
    route: str
    defect_class: str
    region: str
    roughness: float | None
    dark_gap_fraction: float | None
    threshold_used: float | None
    reference_layer: int | None
    delta_roughness: float | None
    delta_dark_gap: float | None
    failed_check: str | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "allowed": self.allowed,
            "route": self.route,
            "defect_class": self.defect_class,
            "region": self.region,
            "roughness": self.roughness,
            "dark_gap_fraction": self.dark_gap_fraction,
            "threshold_used": self.threshold_used,
            "reference_layer": self.reference_layer,
            "delta_roughness": self.delta_roughness,
            "delta_dark_gap": self.delta_dark_gap,
            "failed_check": self.failed_check,
            "reason": self.reason,
        }


def compute_zone_measurements(frame: Any, region: str) -> tuple[float, float]:
    """Return ``(roughness, interior_dark_gap_fraction)`` for ``region``."""
    gray, (height, width), _mode = _load_frame_with_meta(frame)
    rslice, cslice = region_slice(height, width, region)
    patch = gray[rslice, cslice]
    roughness = _region_roughness(patch)

    # Interior dark-gap fraction excludes outside-bed background border.
    ys, xs = np.where(gray > 0.05)
    if ys.size:
        r0 = max(int(ys.min()), rslice.start)
        r1 = min(int(ys.max()) + 1, rslice.stop)
        c0 = max(int(xs.min()), cslice.start)
        c1 = min(int(xs.max()) + 1, cslice.stop)
        if r1 > r0 and c1 > c0:
            inner = gray[r0:r1, c0:c1]
            dark_gap = float(np.mean(inner < 0.5))
        else:
            dark_gap = float(np.mean(patch < 0.5))
    else:
        dark_gap = float(np.mean(patch < 0.5))
    return float(roughness), float(dark_gap)


class MeasurementGuard:
    """Fail-closed pre-execution measurement guard driven by config thresholds."""

    def __init__(
        self,
        threshold: float | Mapping[str, float | None] | None = None,
    ) -> None:
        self.threshold = threshold

    def _resolve_threshold(self, region: str) -> float | None:
        if self.threshold is None:
            return None
        if isinstance(self.threshold, Mapping):
            if region not in REGIONS:
                raise ValueError(f"unknown region {region!r}")
            raw = self.threshold.get(region)
            return None if raw is None else float(raw)
        return float(self.threshold)

    def evaluate(
        self,
        current_frame: Any,
        *,
        layer: int,
        defect_class: str,
        region: str,
        reference_frame: Any = None,
        reference_layer: int | None = None,
    ) -> GuardVerdict:
        resolved = self._resolve_threshold(region)
        if resolved is None:
            return GuardVerdict(
                layer=layer,
                allowed=False,
                route="escalate",
                defect_class=defect_class,
                region=region,
                roughness=None,
                dark_gap_fraction=None,
                threshold_used=None,
                reference_layer=reference_layer,
                delta_roughness=None,
                delta_dark_gap=None,
                failed_check="guard_threshold_unset",
                reason="measurement guard threshold is unset for this zone; escalating",
            )

        try:
            roughness, dark_gap = compute_zone_measurements(current_frame, region)
        except (TypeError, ValueError) as exc:
            return GuardVerdict(
                layer=layer,
                allowed=False,
                route="escalate",
                defect_class=defect_class,
                region=region,
                roughness=None,
                dark_gap_fraction=None,
                threshold_used=resolved,
                reference_layer=reference_layer,
                delta_roughness=None,
                delta_dark_gap=None,
                failed_check="frame_unreadable",
                reason=f"could not measure current frame: {exc}",
            )

        if reference_frame is None:
            return GuardVerdict(
                layer=layer,
                allowed=False,
                route="escalate",
                defect_class=defect_class,
                region=region,
                roughness=roughness,
                dark_gap_fraction=dark_gap,
                threshold_used=resolved,
                reference_layer=None,
                delta_roughness=None,
                delta_dark_gap=None,
                failed_check="no_reference_frame",
                reason=(
                    f"no clean reference frame available to verify {defect_class} "
                    f"(roughness={roughness:.6f}, dark_gap={dark_gap:.4f})"
                ),
            )

        try:
            delta_rough = compare_frames(reference_frame, current_frame, region).score
            _ref_rough, ref_dark_gap = compute_zone_measurements(reference_frame, region)
            delta_gap = float(dark_gap - ref_dark_gap)
        except (TypeError, ValueError) as exc:
            return GuardVerdict(
                layer=layer,
                allowed=False,
                route="escalate",
                defect_class=defect_class,
                region=region,
                roughness=roughness,
                dark_gap_fraction=dark_gap,
                threshold_used=resolved,
                reference_layer=reference_layer,
                delta_roughness=None,
                delta_dark_gap=None,
                failed_check="reference_unreadable",
                reason=f"could not compare against reference frame: {exc}",
            )

        if roughness <= resolved:
            return GuardVerdict(
                layer=layer,
                allowed=False,
                route="escalate",
                defect_class=defect_class,
                region=region,
                roughness=roughness,
                dark_gap_fraction=dark_gap,
                threshold_used=resolved,
                reference_layer=reference_layer,
                delta_roughness=delta_rough,
                delta_dark_gap=delta_gap,
                failed_check="threshold_not_met",
                reason=(
                    f"{region} roughness {roughness:.6f} <= configured threshold "
                    f"{resolved:.6f} (dark_gap={dark_gap:.4f}, delta_roughness={delta_rough:+.6f})"
                ),
            )

        direction_ok = delta_rough > 0.0
        if defect_class == "under_extrusion":
            direction_ok = direction_ok and delta_gap > 0.0

        if not direction_ok:
            return GuardVerdict(
                layer=layer,
                allowed=False,
                route="escalate",
                defect_class=defect_class,
                region=region,
                roughness=roughness,
                dark_gap_fraction=dark_gap,
                threshold_used=resolved,
                reference_layer=reference_layer,
                delta_roughness=delta_rough,
                delta_dark_gap=delta_gap,
                failed_check="reference_direction_mismatch",
                reason=(
                    f"{defect_class} direction unsupported vs L{reference_layer}: "
                    f"delta_roughness={delta_rough:+.6f}, delta_dark_gap={delta_gap:+.4f}"
                ),
            )

        return GuardVerdict(
            layer=layer,
            allowed=True,
            route="plan",
            defect_class=defect_class,
            region=region,
            roughness=roughness,
            dark_gap_fraction=dark_gap,
            threshold_used=resolved,
            reference_layer=reference_layer,
            delta_roughness=delta_rough,
            delta_dark_gap=delta_gap,
            failed_check=None,
            reason=(
                f"{region} roughness {roughness:.6f} > {resolved:.6f} with "
                f"delta_roughness={delta_rough:+.6f}, delta_dark_gap={delta_gap:+.4f}"
            ),
        )


class ScriptedGuard:
    """Mock-mode stand-in; non-mock modes must always run MeasurementGuard."""

    def evaluate(
        self,
        current_frame: Any,
        *,
        layer: int,
        defect_class: str,
        region: str,
        reference_frame: Any = None,
        reference_layer: int | None = None,
    ) -> GuardVerdict:
        del current_frame, reference_frame
        return GuardVerdict(
            layer=layer,
            allowed=True,
            route="plan",
            defect_class=defect_class,
            region=region,
            roughness=None,
            dark_gap_fraction=None,
            threshold_used=None,
            reference_layer=reference_layer,
            delta_roughness=None,
            delta_dark_gap=None,
            failed_check=None,
            reason="scripted_mock_guard",
        )

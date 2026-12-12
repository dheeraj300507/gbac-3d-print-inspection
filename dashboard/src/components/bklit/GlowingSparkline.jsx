import { useMemo } from "react";
import { curveMonotoneX, line } from "d3-shape";
import { NotRecorded } from "../kokonutui/surface-card";

function verdictDotColor(verdict) {
  if (verdict === "better") return "#7fd18c";
  if (verdict === "worse") return "#e2685c";
  if (verdict === "inconclusive") return "#8a8580";
  return "#9a9186";
}

/**
 * BKLit UI sparkline across inspected layers' verifier scores.
 * Zero SVG gradients, strict Phase 9 verdict colors.
 */
export function GlowingSparkline({
  layers,
  selectedLayer,
  onSelectLayer,
  height = 54,
}) {
  const width = 280;
  const padX = 12;
  const padY = 10;

  const { linePath, zeroY, points } = useMemo(() => {
    const scored = layers
      .map((entry, idx) => ({
        idx,
        layer: entry.layer,
        score: entry.verifier?.score,
        verdict: entry.verifier?.verdict ?? null,
      }))
      .filter((pt) => pt.score !== null && pt.score !== undefined);

    if (scored.length === 0) {
      return { linePath: "", zeroY: height / 2, points: [] };
    }

    const values = scored.map((p) => p.score);
    const minVal = Math.min(-0.05, ...values);
    const maxVal = Math.max(0.05, ...values);
    const span = maxVal - minVal || 0.1;

    const toX = (idx) => {
      if (layers.length <= 1) return width / 2;
      return padX + (idx / (layers.length - 1)) * (width - padX * 2);
    };
    const toY = (val) =>
      height - padY - ((val - minVal) / span) * (height - padY * 2);

    const coords = scored.map((p) => ({
      ...p,
      x: toX(p.idx),
      y: toY(p.score),
    }));

    const lineGen = line()
      .x((d) => d.x)
      .y((d) => d.y)
      .curve(curveMonotoneX);

    return {
      linePath: lineGen(coords) ?? "",
      zeroY: toY(0),
      points: coords,
    };
  }, [layers, height]);

  if (points.length === 0) {
    return (
      <div className="flex h-[54px] items-center justify-center border border-[var(--hairline)] bg-[var(--bg-base)]">
        <NotRecorded />
      </div>
    );
  }

  return (
    <div className="relative w-full border border-[var(--hairline)] bg-[var(--bg-base)] p-1">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-[54px] w-full overflow-visible"
        role="img"
        aria-label="Verifier score sparkline across inspected layers"
      >
        <line
          x1={padX}
          x2={width - padX}
          y1={zeroY}
          y2={zeroY}
          stroke="rgba(255,255,255,0.12)"
          strokeDasharray="3 3"
          strokeWidth="1"
        />

        <path d={linePath} fill="none" stroke="#9a9186" strokeWidth="1.5" />

        {points.map((pt) => {
          const isSelected = pt.layer === selectedLayer;
          const color = verdictDotColor(pt.verdict);
          return (
            <rect
              key={pt.layer}
              x={pt.x - (isSelected ? 4 : 3)}
              y={pt.y - (isSelected ? 4 : 3)}
              width={isSelected ? 8 : 6}
              height={isSelected ? 8 : 6}
              fill={color}
              stroke={isSelected ? "#ffb454" : "#070503"}
              strokeWidth="1.5"
              className="cursor-pointer"
              onClick={() => onSelectLayer?.(pt.layer)}
            >
              <title>{`L${pt.layer}: ${pt.score} (${pt.verdict ?? "unverified"})`}</title>
            </rect>
          );
        })}
      </svg>
    </div>
  );
}

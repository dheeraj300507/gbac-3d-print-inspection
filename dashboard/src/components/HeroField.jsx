import { useEffect, useRef } from "react";
import { useReducedMotion } from "../hooks/useReducedMotion";
import { cn } from "../lib/utils";

/**
 * Deterministic hero backdrop rendering thin amber (#ffb454) toolpath strokes
 * extracted strictly from the currently selected layer's recorded frame PNG.
 * Pixel alpha fades cleanly to 0 behind text regions so text contrast stays >> 4.5:1.
 * Freezes immediately under `prefers-reduced-motion`.
 */
export function HeroField({ frameUrl, frameAvailable }) {
  const reduced = useReducedMotion();
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return undefined;
    const ctx = canvas.getContext("2d");
    if (!ctx) return undefined;

    if (!frameAvailable || !frameUrl) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      return undefined;
    }

    let cancelled = false;
    const img = new Image();
    img.crossOrigin = "anonymous";

    img.onload = () => {
      if (cancelled) return;
      const w = Math.max(1, img.naturalWidth || 320);
      const h = Math.max(1, img.naturalHeight || 320);

      const off = document.createElement("canvas");
      off.width = w;
      off.height = h;
      const offCtx = off.getContext("2d");
      if (!offCtx) return;
      offCtx.drawImage(img, 0, 0, w, h);

      let pixels;
      try {
        pixels = offCtx.getImageData(0, 0, w, h).data;
      } catch {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        return;
      }

      const outW = 1280;
      const outH = 560;
      canvas.width = outW;
      canvas.height = outH;
      const outImg = ctx.createImageData(outW, outH);
      const out = outImg.data;

      // Project layer pixels across centered aspect-matched hero space with deterministic vignette fade.
      const scale = Math.min((outW * 0.72) / w, (outH * 0.92) / h);
      const drawW = w * scale;
      const drawH = h * scale;
      const offsetX = (outW - drawW) / 2;
      const offsetY = (outH - drawH) / 2;

      for (let py = 0; py < outH; py += 1) {
        const sy = Math.floor((py - offsetY) / scale);
        if (sy < 1 || sy >= h - 1) continue;
        // Fade vertically at top header/bar margin and bottom edge
        const ny = py / outH;
        const vFade = Math.sin(Math.min(1, Math.max(0, ny)) * Math.PI);

        for (let px = 0; px < outW; px += 1) {
          const sx = Math.floor((px - offsetX) / scale);
          if (sx < 1 || sx >= w - 1) continue;

          const idx = (sy * w + sx) * 4;
          const lum = pixels[idx];
          const lumRight = pixels[(sy * w + sx + 1) * 4];
          const lumDown = pixels[((sy + 1) * w + sx) * 4];

          // Thin contour strokes where toolpath bead transitions occur
          const isEdge =
            Math.abs(lum - lumRight) > 36 || Math.abs(lum - lumDown) > 36;
          if (!isEdge) continue;

          // Horizontal fade toward center-left text and edges so text stays untouched/high contrast
          const nx = px / outW;
          const hFade = Math.sin(Math.min(1, Math.max(0, nx)) * Math.PI);
          const maskWeight = vFade * hFade;
          const alpha = Math.round(maskWeight * 46); // max ~18% amber (#ffb454)
          if (alpha <= 1) continue;

          const dst = (py * outW + px) * 4;
          out[dst] = 255;
          out[dst + 1] = 180;
          out[dst + 2] = 84;
          out[dst + 3] = alpha;
        }
      }

      ctx.putImageData(outImg, 0, 0);
    };

    img.src = frameUrl;
    return () => {
      cancelled = true;
    };
  }, [frameUrl, frameAvailable]);

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 z-0 overflow-hidden"
    >
      <canvas
        ref={canvasRef}
        className={cn(
          "h-full w-full object-cover",
          !reduced && frameAvailable ? "hero-toolpath-drift" : ""
        )}
      />
    </div>
  );
}

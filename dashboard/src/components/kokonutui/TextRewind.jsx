import { useEffect, useRef, useState } from "react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { cn } from "../../lib/utils";

const SCRAMBLE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_";

/**
 * Deterministic character-scramble / rewind transition in mono duty font.
 */
export function TextRewind({
  text,
  fallback = "Not recorded",
  className,
  durationMs = 220,
}) {
  const reduced = useReducedMotion();
  const target =
    text === null || text === undefined || text === "" ? null : String(text);

  const [display, setDisplay] = useState(target ?? fallback);
  const prevTargetRef = useRef(target);

  useEffect(() => {
    if (target === null) {
      setDisplay(fallback);
      prevTargetRef.current = null;
      return undefined;
    }

    if (reduced || prevTargetRef.current === target) {
      setDisplay(target);
      prevTargetRef.current = target;
      return undefined;
    }

    prevTargetRef.current = target;
    let rafId = null;
    const start = performance.now();

    const step = (now) => {
      const progress = Math.min(1, (now - start) / durationMs);
      const lockedChars = Math.floor(progress * target.length);
      let out = "";
      for (let i = 0; i < target.length; i += 1) {
        if (i < lockedChars || target[i] === " " || target[i] === "_") {
          out += target[i];
        } else {
          const idx = (i * 7 + Math.floor(progress * 23)) % SCRAMBLE_ALPHABET.length;
          out += SCRAMBLE_ALPHABET[idx];
        }
      }
      setDisplay(progress >= 1 ? target : out);
      if (progress < 1) {
        rafId = requestAnimationFrame(step);
      }
    };

    rafId = requestAnimationFrame(step);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
    };
  }, [target, fallback, reduced, durationMs]);

  return (
    <span
      className={cn(
        "font-mono-duty",
        target === null ? "text-[var(--text-secondary)]" : "",
        className
      )}
    >
      {display}
    </span>
  );
}

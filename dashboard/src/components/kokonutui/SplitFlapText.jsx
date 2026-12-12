import { useEffect, useState } from "react";
import { motion } from "motion/react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { cn } from "../../lib/utils";

/**
 * Kokonut UI `SplitFlapText`: sharp square hinged tiles in warm raised surface,
 * mono typeface strictly for layer tags & numeric scores.
 */
export function SplitFlapText({
  text,
  className,
  tileClassName,
  padLength = 0,
}) {
  const reduced = useReducedMotion();
  const str = String(text ?? "").padStart(padLength, " ");
  const [flipKey, setFlipKey] = useState(0);

  useEffect(() => {
    setFlipKey((k) => k + 1);
  }, [str]);

  return (
    <span
      className={cn("inline-flex items-center gap-[2px] font-mono-duty", className)}
      aria-label={str}
    >
      {str.split("").map((ch, idx) => (
        <span
          key={idx}
          className={cn(
            "relative inline-flex h-[1.45em] min-w-[0.72em] items-center justify-center overflow-hidden border border-[var(--hairline-strong)] bg-[var(--bg-raised)] px-[2px] leading-none",
            tileClassName
          )}
        >
          <span className="pointer-events-none absolute right-0 left-0 top-1/2 z-10 h-px bg-[var(--bg-base)]" />
          {reduced ? (
            <span>{ch === " " ? "\u00A0" : ch}</span>
          ) : (
            <motion.span
              key={`${flipKey}-${idx}-${ch}`}
              initial={{ rotateX: -72, opacity: 0.45 }}
              animate={{ rotateX: 0, opacity: 1 }}
              transition={{ duration: 0.22, delay: idx * 0.02, ease: [0.22, 1, 0.36, 1] }}
              style={{ transformPerspective: 220 }}
              className="inline-block"
            >
              {ch === " " ? "\u00A0" : ch}
            </motion.span>
          )}
        </span>
      ))}
    </span>
  );
}

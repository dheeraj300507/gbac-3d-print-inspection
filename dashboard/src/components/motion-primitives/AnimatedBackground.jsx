import { useId } from "react";
import { AnimatePresence, motion } from "motion/react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { cn } from "../../lib/utils";

/**
 * Motion Primitives `AnimatedBackground` pattern: solid warm amber hairline highlight
 * for the active selectable layer node (no gradients, no rounded edges).
 */
export function AnimatedBackground({
  items,
  selectedId,
  className,
  style,
  transition = { type: "spring", bounce: 0.16, duration: 0.28 },
  renderItem,
}) {
  const uniqueId = useId();
  const reduced = useReducedMotion();

  return (
    <div className={className} style={style}>
      {items.map((item) => {
        const active = item.id === selectedId;
        return (
          <div key={item.id} className="relative">
            <AnimatePresence initial={false}>
              {active && (
                <motion.div
                  layoutId={reduced ? undefined : `anim-bg-${uniqueId}`}
                  transition={reduced ? { duration: 0 } : transition}
                  className={cn(
                    "pointer-events-none absolute inset-0 border border-[var(--accent)] bg-[var(--accent-dim)]"
                  )}
                />
              )}
            </AnimatePresence>
            <div className="relative z-10">{renderItem(item, active)}</div>
          </div>
        );
      })}
    </div>
  );
}

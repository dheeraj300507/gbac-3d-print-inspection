import { useEffect, useId, useRef } from "react";
import { AnimatePresence, MotionConfig, motion } from "motion/react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { cn } from "../../lib/utils";

/**
 * Motion Primitives `MorphingPopover` pattern: flat raised overlay, zero shadow, zero radius.
 */
export function MorphingPopover({
  open,
  onOpenChange,
  trigger,
  children,
  triggerClassName,
  contentClassName,
  triggerStyle,
}) {
  const id = useId();
  const reduced = useReducedMotion();
  const panelRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (event.key === "Escape") onOpenChange(false);
    };
    const onPointerDown = (event) => {
      if (panelRef.current && !panelRef.current.contains(event.target)) {
        onOpenChange(false);
      }
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPointerDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open, onOpenChange]);

  return (
    <MotionConfig
      transition={
        reduced
          ? { duration: 0 }
          : { type: "spring", bounce: 0.12, duration: 0.28 }
      }
    >
      <>
        <motion.button
          type="button"
          layoutId={reduced ? undefined : `popover-${id}`}
          onClick={(e) => {
            e.stopPropagation();
            onOpenChange(!open);
          }}
          style={triggerStyle}
          className={cn("text-left", triggerClassName)}
        >
          {trigger}
        </motion.button>

        <AnimatePresence>
          {open && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--bg-base)]/80 p-4">
              <motion.div
                ref={panelRef}
                role="dialog"
                aria-modal="true"
                layoutId={reduced ? undefined : `popover-${id}`}
                initial={reduced ? false : { opacity: 0, scale: 0.96 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={reduced ? undefined : { opacity: 0, scale: 0.96 }}
                className={cn(
                  "w-full max-w-md border border-[var(--hairline-strong)] bg-[var(--bg-raised)] text-[var(--text-primary)]",
                  contentClassName
                )}
              >
                {children}
              </motion.div>
            </div>
          )}
        </AnimatePresence>
      </>
    </MotionConfig>
  );
}

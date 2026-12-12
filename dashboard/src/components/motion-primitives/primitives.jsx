import { AnimatePresence, motion } from "motion/react";
import { cn } from "../../lib/utils";

const EASE_OUT_QUART = [0.22, 1, 0.36, 1];

/**
 * Motion Primitives fade-in group on initial mount only.
 */
export function FadePanel({
  children,
  delay = 0,
  className,
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.28, delay, ease: EASE_OUT_QUART }}
      className={className}
    >
      {children}
    </motion.div>
  );
}

/**
 * Motion Primitives layout disclosure wrapper used for the expanding
 * selected layer node inside the horizontal timeline.
 */
export function ExpandingLayerShell({
  expanded,
  children,
  expandedContent,
  className,
  onClick,
  ariaSelected,
  role,
  ...rest
}) {
  return (
    <motion.button
      type="button"
      layout
      role={role}
      aria-selected={ariaSelected}
      onClick={onClick}
      transition={{ layout: { duration: 0.22, ease: EASE_OUT_QUART } }}
      className={cn(className)}
      {...rest}
    >
      <motion.div layout="position" className="flex items-center gap-2">
        {children}
      </motion.div>
      <AnimatePresence initial={false} mode="popLayout">
        {expanded && expandedContent ? (
          <motion.div
            key="expanded-detail"
            initial={{ opacity: 0, width: 0 }}
            animate={{ opacity: 1, width: "auto" }}
            exit={{ opacity: 0, width: 0 }}
            transition={{ duration: 0.2, ease: EASE_OUT_QUART }}
            className="overflow-hidden whitespace-nowrap"
          >
            {expandedContent}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.button>
  );
}

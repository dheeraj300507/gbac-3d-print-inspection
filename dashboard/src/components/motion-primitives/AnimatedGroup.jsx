import React from "react";
import { motion } from "motion/react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { cn } from "../../lib/utils";

const DEFAULT_EASE = [0.22, 1, 0.36, 1];

/**
 * Motion Primitives `AnimatedGroup` pattern: staggers children on initial mount
 * and renders static immediately when `prefers-reduced-motion` is enabled.
 */
export function AnimatedGroup({
  children,
  className,
  staggerChildren = 0.06,
}) {
  const reduced = useReducedMotion();

  if (reduced) {
    return <div className={className}>{children}</div>;
  }

  return (
    <motion.div
      initial="hidden"
      animate="visible"
      variants={{
        hidden: {},
        visible: {
          transition: { staggerChildren },
        },
      }}
      className={className}
    >
      {React.Children.map(children, (child, index) => (
        <motion.div
          key={child?.key ?? index}
          variants={{
            hidden: { opacity: 0, y: 6 },
            visible: {
              opacity: 1,
              y: 0,
              transition: { duration: 0.28, ease: DEFAULT_EASE },
            },
          }}
          className="h-full"
        >
          {child}
        </motion.div>
      ))}
    </motion.div>
  );
}

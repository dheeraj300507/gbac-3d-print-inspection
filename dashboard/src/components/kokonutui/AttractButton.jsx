import { useRef, useState } from "react";
import { useReducedMotion } from "../../hooks/useReducedMotion";
import { cn } from "../../lib/utils";

/**
 * Kokonut UI `AttractButton` — touchable control styled exclusively with amber (#ffb454).
 * Zero radius, zero drop shadow.
 */
export function AttractButton({
  children,
  onClick,
  active = false,
  disabled = false,
  className,
  ariaLabel,
  title,
}) {
  const reduced = useReducedMotion();
  const btnRef = useRef(null);
  const [offset, setOffset] = useState({ x: 0, y: 0 });

  const handleMove = (event) => {
    if (reduced || disabled || !btnRef.current) return;
    const rect = btnRef.current.getBoundingClientRect();
    const dx = (event.clientX - (rect.left + rect.width / 2)) * 0.14;
    const dy = (event.clientY - (rect.top + rect.height / 2)) * 0.14;
    setOffset({
      x: Math.max(-4, Math.min(4, dx)),
      y: Math.max(-3, Math.min(3, dy)),
    });
  };

  const reset = () => setOffset({ x: 0, y: 0 });

  return (
    <button
      ref={btnRef}
      type="button"
      disabled={disabled}
      onClick={onClick}
      onPointerMove={handleMove}
      onPointerLeave={reset}
      aria-label={ariaLabel}
      title={title}
      className={cn(
        "font-structure inline-flex cursor-pointer items-center gap-1.5 border px-3 py-1.5 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45",
        active
          ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-on)]"
          : "border-[var(--accent)] bg-[var(--bg-base)] text-[var(--accent)] hover:bg-[var(--accent-dim)]",
        className
      )}
    >
      <span
        style={{
          transform: reduced ? "none" : `translate3d(${offset.x}px, ${offset.y}px, 0)`,
          transition: "transform 120ms ease-out",
        }}
        className="inline-flex items-center gap-1.5"
      >
        {children}
      </span>
    </button>
  );
}

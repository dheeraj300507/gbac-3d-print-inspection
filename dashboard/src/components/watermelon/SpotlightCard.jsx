import { useRef } from "react";
import { cn } from "../../lib/utils";

/**
 * Watermelon UI dark workbench card surface with pointer-tracking radial spotlight.
 * Strictly zero hover scale and zero lift per design brief.
 */
export function SpotlightCard({
  title,
  meta,
  rightSlot,
  highlighted = false,
  children,
  className,
  bodyClassName,
}) {
  const cardRef = useRef(null);

  const handlePointerMove = (event) => {
    const el = cardRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    el.style.setProperty("--spot-x", `${event.clientX - rect.left}px`);
    el.style.setProperty("--spot-y", `${event.clientY - rect.top}px`);
    el.style.setProperty("--spot-opacity", "1");
  };

  const handlePointerLeave = () => {
    const el = cardRef.current;
    if (!el) return;
    el.style.setProperty("--spot-opacity", "0");
  };

  return (
    <section
      ref={cardRef}
      onPointerMove={handlePointerMove}
      onPointerLeave={handlePointerLeave}
      className={cn(
        "relative flex flex-col overflow-hidden rounded-lg border bg-[#111114] text-[#FAFAFA] transition-colors",
        highlighted ? "border-[#38BDF8]" : "border-[#27272A]",
        className
      )}
    >
      {/* Subtle neutral radial pointer spotlight */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 z-0 transition-opacity duration-200"
        style={{
          opacity: "var(--spot-opacity, 0)",
          background:
            "radial-gradient(240px circle at var(--spot-x, -200px) var(--spot-y, -200px), rgba(250,250,250,0.055), transparent 72%)",
        }}
      />

      {(title || meta || rightSlot) && (
        <header className="relative z-10 flex items-center justify-between gap-2 border-b border-[#27272A] px-3.5 py-2">
          <div className="flex min-w-0 items-center gap-2">
            {title && (
              <h2 className="truncate text-[12px] font-semibold tracking-[0.04em] text-[#FAFAFA] uppercase">
                {title}
              </h2>
            )}
            {meta && (
              <span className="truncate font-mono text-[10px] font-medium tracking-[0.06em] text-[#71717A] uppercase">
                {meta}
              </span>
            )}
          </div>
          {rightSlot && <div className="shrink-0">{rightSlot}</div>}
        </header>
      )}

      <div className={cn("relative z-10 flex-1 p-3.5", bodyClassName)}>
        {children}
      </div>
    </section>
  );
}

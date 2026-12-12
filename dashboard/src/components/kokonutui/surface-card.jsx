import { cn } from "../../lib/utils";

/**
 * Explicit unrecorded state label — rendered strictly in mono duty font,
 * never substituting 0 or dashes.
 */
export function NotRecorded({ label = "Not recorded", className }) {
  return (
    <span
      className={cn(
        "font-mono-duty text-[12px] font-medium text-[var(--text-secondary)]",
        className
      )}
    >
      {label}
    </span>
  );
}

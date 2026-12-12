/**
 * Kokonut UI `TopoBackground` pattern: ultra-low-opacity contour lines
 * strictly in neutral ink behind the hero frame.
 */
export function TopoBackground() {
  return (
    <svg
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 h-full w-full opacity-[0.045]"
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 800 600"
      preserveAspectRatio="none"
    >
      <g fill="none" stroke="#FAFAFA" strokeWidth="1">
        <path d="M-40 90 C 160 40, 280 150, 480 95 S 720 40, 840 110" />
        <path d="M-40 165 C 140 120, 310 220, 500 160 S 730 105, 840 180" />
        <path d="M-40 245 C 180 205, 290 295, 490 245 S 700 190, 840 260" />
        <path d="M-40 330 C 150 285, 320 375, 515 320 S 740 280, 840 350" />
        <path d="M-40 415 C 170 370, 295 455, 495 405 S 715 360, 840 430" />
        <path d="M-40 500 C 155 460, 310 535, 510 490 S 735 450, 840 520" />
      </g>
    </svg>
  );
}

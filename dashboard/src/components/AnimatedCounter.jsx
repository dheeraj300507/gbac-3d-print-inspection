import { animate } from "animejs";
import { useEffect, useRef, useState } from "react";
import { useReducedMotion } from "../hooks/useReducedMotion";
import { cn } from "../lib/utils";
import { NotRecorded } from "./kokonutui/surface-card";

/**
 * anime.js counter that interpolates when numeric telemetry changes.
 * Strictly rendered in Mono duty typeface and displays `Not recorded` for missing values.
 */
export function AnimatedCounter({
  value,
  decimals = 0,
  suffix = "",
  prefix = "",
  signed = false,
  className = "",
}) {
  const reduced = useReducedMotion();
  const isMissing =
    value === null ||
    value === undefined ||
    Number.isNaN(Number(value));

  const target = isMissing ? 0 : Number(value);
  const [display, setDisplay] = useState(target);
  const currentRef = useRef(target);
  const animRef = useRef(null);

  useEffect(() => {
    if (isMissing) {
      if (animRef.current) animRef.current.pause();
      return undefined;
    }
    if (reduced) {
      currentRef.current = target;
      setDisplay(target);
      return undefined;
    }

    const proxy = { val: currentRef.current };
    if (animRef.current) animRef.current.pause();

    animRef.current = animate(proxy, {
      val: target,
      duration: 320,
      ease: "outExpo",
      onUpdate: () => {
        currentRef.current = proxy.val;
        setDisplay(proxy.val);
      },
      onComplete: () => {
        currentRef.current = target;
        setDisplay(target);
      },
    });

    return () => {
      if (animRef.current) animRef.current.pause();
    };
  }, [target, isMissing, reduced]);

  if (isMissing) {
    return <NotRecorded />;
  }

  const fixed = display.toFixed(decimals);
  const signPrefix = signed && display > 0 ? "+" : "";

  return (
    <span className={cn("font-mono-duty", className)}>
      {prefix}
      {signPrefix}
      {fixed}
      {suffix}
    </span>
  );
}

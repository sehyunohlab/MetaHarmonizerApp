import { useEffect, useRef, useState } from 'react';

const prefersReducedMotion = () =>
  typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/**
 * Smoothly counts to `value` using a requestAnimationFrame ease-out: from 0 on
 * mount, then from the number currently shown whenever `value` changes, so a
 * refetch continues the count instead of restarting it. Respects reduced-motion
 * settings.
 */
export default function AnimatedNumber({
  value,
  duration = 900,
  decimals = 0,
  suffix = '',
  prefix = '',
}: {
  value: number;
  duration?: number;
  decimals?: number;
  suffix?: string;
  prefix?: string;
}) {
  const [display, setDisplay] = useState(() => (prefersReducedMotion() ? value : 0));
  const shown = useRef(display);
  const frame = useRef<number>();

  useEffect(() => {
    if (prefersReducedMotion()) {
      shown.current = value;
      setDisplay(value);
      return;
    }

    const start = performance.now();
    // A non-finite value (e.g. a missing metric) must not poison later counts.
    const from = Number.isFinite(shown.current) ? shown.current : 0;

    const tick = (now: number) => {
      const t = Math.min((now - start) / duration, 1);
      const eased = 1 - Math.pow(1 - t, 3); // ease-out cubic
      shown.current = from + (value - from) * eased;
      setDisplay(shown.current);
      if (t < 1) frame.current = requestAnimationFrame(tick);
    };

    frame.current = requestAnimationFrame(tick);
    return () => {
      if (frame.current) cancelAnimationFrame(frame.current);
    };
  }, [value, duration]);

  const formatted = display.toLocaleString(undefined, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });

  return (
    <span>
      {prefix}
      {formatted}
      {suffix}
    </span>
  );
}

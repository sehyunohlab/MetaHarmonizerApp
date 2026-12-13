/** Scroll-spy rules for the Guide's pinned storyboard. */

/** How far past the midpoint between two steps (as a fraction of one step) the
 *  scroll must go before the active step changes. */
const STEP_HYSTERESIS = 0.15;

/** Step to show for a storyboard scroll `progress` (0..1). Keeps `current` until
 *  the position is clearly past the midpoint, so small scrolls at a boundary
 *  don't flip between two steps. */
export function stepForProgress(progress: number, stepCount: number, current: number): number {
  const position = Math.min(1, Math.max(0, progress)) * (stepCount - 1);
  return Math.abs(position - current) > 0.5 + STEP_HYSTERESIS ? Math.round(position) : current;
}

export interface ScrollLock {
  /** Where the programmatic smooth scroll is heading. */
  targetY: number;
  /** Time (ms) when the lock lapses even if the target was never reached. */
  until: number;
}

/** True while a programmatic scroll is still on its way to its target, so the
 *  scroll-spy must not select the steps it passes. */
export function scrollLockHolds(lock: ScrollLock | null, scrollY: number, now: number): boolean {
  return lock !== null && now < lock.until && Math.abs(scrollY - lock.targetY) > 2;
}

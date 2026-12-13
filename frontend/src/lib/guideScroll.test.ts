import { describe, expect, it } from 'vitest';
import { scrollLockHolds, stepForProgress } from './guideScroll';

describe('stepForProgress', () => {
  // Eight steps: step k sits at progress k / 7.
  const at = (position: number) => position / 7;

  it('keeps the current step until the scroll is clearly past the midpoint', () => {
    expect(stepForProgress(at(0.6), 8, 0)).toBe(0);
    expect(stepForProgress(at(0.7), 8, 0)).toBe(1);
    expect(stepForProgress(at(0.4), 8, 1)).toBe(1);
    expect(stepForProgress(at(0.3), 8, 1)).toBe(0);
  });

  it('jumps straight to a distant step', () => {
    expect(stepForProgress(at(6.2), 8, 1)).toBe(6);
  });

  it('clamps progress outside 0..1', () => {
    expect(stepForProgress(-0.2, 8, 3)).toBe(0);
    expect(stepForProgress(1.3, 8, 3)).toBe(7);
  });
});

describe('scrollLockHolds', () => {
  const lock = { targetY: 4000, until: 2000 };

  it('holds while a long smooth scroll is still travelling', () => {
    expect(scrollLockHolds(lock, 2500, 1200)).toBe(true);
  });

  it('releases once the target is reached', () => {
    expect(scrollLockHolds(lock, 3999, 1200)).toBe(false);
  });

  it('releases at the fallback time even if the target was never reached', () => {
    expect(scrollLockHolds(lock, 2500, 2000)).toBe(false);
  });

  it('does not hold without a lock', () => {
    expect(scrollLockHolds(null, 2500, 1200)).toBe(false);
  });
});

import { describe, expect, it } from 'vitest';
import { computePopoverPosition } from './popoverPosition';

describe('computePopoverPosition', () => {
  it('opens downward when there is ample space below the trigger', () => {
    const pos = computePopoverPosition(
      { top: 120, bottom: 156, left: 200, right: 340, width: 140 },
      { width: 1280, height: 800 },
      { preferredWidth: 320, minDesiredHeight: 280, maxHeightCap: 420 },
    );
    expect(pos.placement).toBe('bottom');
    expect(pos.top).toBe(162);
    expect(pos.bottom).toBeUndefined();
    expect(pos.left).toBe(200);
    expect(pos.width).toBe(320);
    expect(pos.maxHeight).toBe(420);
  });

  it('flips upward when opening downward would overflow near the viewport bottom', () => {
    const pos = computePopoverPosition(
      { top: 640, bottom: 676, left: 280, right: 420, width: 140 },
      { width: 1280, height: 800 },
      { preferredWidth: 320, minDesiredHeight: 280, maxHeightCap: 420 },
    );
    expect(pos.placement).toBe('top');
    expect(pos.top).toBeUndefined();
    expect(pos.bottom).toBe(800 - 640 + 6);
    expect(pos.maxHeight).toBe(420);
  });

  it('clamps horizontal left so the panel never overflows the right viewport edge', () => {
    const pos = computePopoverPosition(
      { top: 100, bottom: 136, left: 1150, right: 1260, width: 110 },
      { width: 1280, height: 800 },
      { preferredWidth: 320, margin: 12 },
    );
    expect(pos.left).toBe(1280 - 12 - 320);
  });

  it('matches anchor width when requested', () => {
    const pos = computePopoverPosition(
      { top: 690, bottom: 730, left: 40, right: 480, width: 440 },
      { width: 1280, height: 800 },
      { matchAnchorWidth: true, minDesiredHeight: 220, maxHeightCap: 240 },
    );
    expect(pos.placement).toBe('top');
    expect(pos.width).toBe(440);
    expect(pos.maxHeight).toBe(240);
  });
});

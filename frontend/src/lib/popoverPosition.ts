export interface AnchorRect {
  top: number;
  bottom: number;
  left: number;
  right: number;
  width: number;
}

export interface ViewportSize {
  width: number;
  height: number;
}

export interface PopoverPositionOptions {
  preferredWidth?: number;
  minDesiredHeight?: number;
  maxHeightCap?: number;
  gap?: number;
  margin?: number;
  matchAnchorWidth?: boolean;
}

export interface PopoverPosition {
  placement: 'bottom' | 'top';
  left: number;
  top?: number;
  bottom?: number;
  width: number;
  maxHeight: number;
}

/**
 * Compute viewport-safe fixed coordinates for a portaled popover anchored to a
 * trigger element. Automatically flips upward when below-space is cramped and
 * clamps width, horizontal offset, and maxHeight so the panel never clips off
 * screen or pushes/corrupts surrounding page layout.
 */
export function computePopoverPosition(
  anchor: AnchorRect,
  viewport: ViewportSize,
  opts: PopoverPositionOptions = {},
): PopoverPosition {
  const {
    preferredWidth = 320,
    minDesiredHeight = 280,
    maxHeightCap = 420,
    gap = 6,
    margin = 12,
    matchAnchorWidth = false,
  } = opts;

  const maxAllowedWidth = Math.max(160, viewport.width - margin * 2);
  const width = Math.min(matchAnchorWidth ? Math.max(160, anchor.width) : preferredWidth, maxAllowedWidth);

  const left = Math.max(margin, Math.min(anchor.left, viewport.width - margin - width));

  const spaceBelow = Math.max(0, viewport.height - anchor.bottom - gap - margin);
  const spaceAbove = Math.max(0, anchor.top - gap - margin);

  const placement: 'bottom' | 'top' =
    spaceBelow < minDesiredHeight && spaceAbove > spaceBelow ? 'top' : 'bottom';

  const available = placement === 'bottom' ? spaceBelow : spaceAbove;
  const maxHeight = Math.max(140, Math.min(maxHeightCap, Math.floor(available)));

  if (placement === 'top') {
    return {
      placement,
      left: Math.round(left),
      bottom: Math.round(Math.max(margin, viewport.height - anchor.top + gap)),
      width: Math.round(width),
      maxHeight,
    };
  }

  return {
    placement,
    left: Math.round(left),
    top: Math.round(Math.max(margin, anchor.bottom + gap)),
    width: Math.round(width),
    maxHeight,
  };
}

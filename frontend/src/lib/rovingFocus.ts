import type { KeyboardEvent } from 'react';

/** The item a tab list or radio group moves to for an arrow, Home or End key,
 *  wrapping at both ends; null for any other key. */
export function rovingIndex(key: string, current: number, count: number): number | null {
    if (count <= 0) return null;
    switch (key) {
        case 'ArrowRight':
        case 'ArrowDown':
            return (current + 1) % count;
        case 'ArrowLeft':
        case 'ArrowUp':
            return (current - 1 + count) % count;
        case 'Home':
            return 0;
        case 'End':
            return count - 1;
        default:
            return null;
    }
}

/** Keydown handler for a group whose items are sibling elements: selects the
 *  next item and moves focus to it, like native radio buttons. */
export function handleRovingKey(
    e: Pick<KeyboardEvent<HTMLElement>, 'key' | 'preventDefault' | 'currentTarget'>,
    index: number,
    count: number,
    select: (index: number) => void,
): void {
    const next = rovingIndex(e.key, index, count);
    if (next === null) return;
    e.preventDefault();
    select(next);
    (e.currentTarget.parentElement?.children[next] as HTMLElement | undefined)?.focus();
}

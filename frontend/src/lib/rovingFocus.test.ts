import { describe, expect, it, vi } from 'vitest';
import { handleRovingKey, rovingIndex } from './rovingFocus';

describe('rovingIndex', () => {
    it('wraps arrow keys at both ends', () => {
        expect(rovingIndex('ArrowRight', 2, 3)).toBe(0);
        expect(rovingIndex('ArrowDown', 0, 3)).toBe(1);
        expect(rovingIndex('ArrowLeft', 0, 3)).toBe(2);
        expect(rovingIndex('ArrowUp', 2, 3)).toBe(1);
    });

    it('jumps to the ends with Home and End', () => {
        expect(rovingIndex('Home', 2, 3)).toBe(0);
        expect(rovingIndex('End', 0, 3)).toBe(2);
    });

    it('ignores other keys and empty groups', () => {
        expect(rovingIndex('Enter', 0, 3)).toBeNull();
        expect(rovingIndex('ArrowRight', 0, 0)).toBeNull();
    });
});

describe('handleRovingKey', () => {
    const group = () => {
        const items = [{ focus: vi.fn() }, { focus: vi.fn() }, { focus: vi.fn() }];
        const event = (key: string) => ({
            key,
            preventDefault: vi.fn(),
            currentTarget: { parentElement: { children: items } } as unknown as HTMLElement,
        });
        return { items, event };
    };

    it('selects and focuses the next sibling', () => {
        const { items, event } = group();
        const select = vi.fn();
        const e = event('ArrowRight');
        handleRovingKey(e, 1, 3, select);
        expect(select).toHaveBeenCalledWith(2);
        expect(items[2].focus).toHaveBeenCalled();
        expect(e.preventDefault).toHaveBeenCalled();
    });

    it('leaves other keys alone', () => {
        const { items, event } = group();
        const select = vi.fn();
        const e = event('Tab');
        handleRovingKey(e, 1, 3, select);
        expect(select).not.toHaveBeenCalled();
        expect(items.some((i) => i.focus.mock.calls.length > 0)).toBe(false);
        expect(e.preventDefault).not.toHaveBeenCalled();
    });
});

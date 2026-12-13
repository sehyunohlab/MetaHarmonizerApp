import { describe, expect, it } from 'vitest';
import { rowWindow } from './rowWindow';

const rows = Array.from({ length: 60 }, (_, i) => i);

describe('rowWindow', () => {
  it('shows the first page and offers the next one', () => {
    const { shown, more } = rowWindow(rows);
    expect(shown).toEqual(rows.slice(0, 25));
    expect(more).toBe(25);
  });

  it('offers only the rows that are left', () => {
    expect(rowWindow(rows, 50).more).toBe(10);
    expect(rowWindow(rows, 60)).toEqual({ shown: rows, more: 0 });
    expect(rowWindow(rows.slice(0, 3))).toEqual({ shown: [0, 1, 2], more: 0 });
  });
});

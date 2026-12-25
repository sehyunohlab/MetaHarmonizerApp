import { afterEach, describe, expect, it, vi } from 'vitest';
import { timeAgo, watchTimeAgo } from './timeAgo';

describe('timeAgo', () => {
    const now = Date.parse('2026-12-24T12:00:00Z');

    it('rounds down at every unit', () => {
        expect(timeAgo(now, now)).toBe('just now');
        expect(timeAgo(now - 59_999, now)).toBe('59s ago');
        expect(timeAgo(now - 60_000, now)).toBe('1m ago');
        expect(timeAgo(now - 3_599_999, now)).toBe('59m ago');
        expect(timeAgo(now - 3_600_000, now)).toBe('1h ago');
        expect(timeAgo(now - 86_400_000, now)).toBe('1d ago');
    });

    it('reads ISO dates and treats missing or invalid times as unknown', () => {
        expect(timeAgo('2026-12-24T11:57:30Z', now)).toBe('2m ago');
        expect(timeAgo(now + 5_000, now)).toBe('just now');
        expect(timeAgo(null, now)).toBe('—');
        expect(timeAgo('not a date', now)).toBe('—');
    });
});

describe('watchTimeAgo', () => {
    afterEach(() => {
        vi.useRealTimers();
    });

    it('advances the text every second with nothing else changing, until stopped', () => {
        vi.useFakeTimers();
        vi.setSystemTime(Date.parse('2026-12-24T12:00:00Z'));
        const seen: string[] = [];
        const stop = watchTimeAgo(Date.now(), (text) => seen.push(text));
        expect(seen).toEqual(['just now']);

        vi.advanceTimersByTime(2_000);
        expect(seen).toEqual(['just now', '1s ago', '2s ago']);

        vi.advanceTimersByTime(58_000);
        expect(seen[seen.length - 1]).toBe('1m ago');
        const calls = seen.length;
        vi.advanceTimersByTime(30_000); // still "1m ago": no repeated updates
        expect(seen).toHaveLength(calls);

        stop();
        vi.advanceTimersByTime(60_000);
        expect(seen).toHaveLength(calls);
    });
});

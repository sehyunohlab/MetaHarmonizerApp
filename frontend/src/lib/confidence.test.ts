import { describe, expect, it } from 'vitest';
import { confidenceBand, withAutoAccept } from './confidence';

describe('confidenceBand', () => {
    it('is high from the server threshold up, not from a fixed 0.9', () => {
        expect(confidenceBand(0.85, 0.8)).toBe('high');
        expect(confidenceBand(0.92, 0.95)).toBe('med');
        expect(confidenceBand(0.95, 0.95)).toBe('high');
    });

    it('keeps the review and low bands below the threshold', () => {
        expect(confidenceBand(0.5, 0.9)).toBe('med');
        expect(confidenceBand(0.49, 0.9)).toBe('low');
    });
});

describe('withAutoAccept', () => {
    it('writes every placeholder as the threshold percent', () => {
        expect(withAutoAccept('≥ {autoAccept} auto · < {autoAccept} pending', 0.9)).toBe(
            '≥ 90% auto · < 90% pending',
        );
        expect(withAutoAccept('≥ {autoAccept}', 0.875)).toBe('≥ 87.5%');
    });
});

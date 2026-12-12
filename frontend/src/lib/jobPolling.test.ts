import { describe, expect, it } from 'vitest';
import { ApiError } from '../api/http';
import { deletedStudyIds, nextPollDelay } from './jobPolling';

describe('nextPollDelay', () => {
    it('polls every 2 s while the job keeps changing', () => {
        expect(nextPollDelay(0)).toBe(2_000);
    });

    it('backs off while the job sits unchanged, up to 15 s', () => {
        expect([1, 2, 3, 50].map((polls) => nextPollDelay(polls))).toEqual([
            4_000, 8_000, 15_000, 15_000,
        ]);
    });
});

describe('deletedStudyIds', () => {
    it('drops only studies whose poll answered 404', () => {
        const results: PromiseSettledResult<unknown>[] = [
            { status: 'fulfilled', value: { state: 'running' } },
            { status: 'rejected', reason: new ApiError(404, 'HTTP_ERROR', 'Study not found') },
            { status: 'rejected', reason: new ApiError(503, 'SERVICE_UNAVAILABLE', 'busy') },
            { status: 'rejected', reason: new TypeError('Failed to fetch') },
        ];

        expect(deletedStudyIds(['ok', 'gone', 'busy', 'offline'], results)).toEqual(new Set(['gone']));
    });
});

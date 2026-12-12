import { describe, expect, it } from 'vitest';
import { ApiError } from '../api/http';
import { deletedStudyIds } from './jobPolling';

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

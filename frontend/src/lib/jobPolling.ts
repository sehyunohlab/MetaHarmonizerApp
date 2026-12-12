import { ApiError } from '../api/http';

/** Studies whose status poll answered 404. The study was deleted (another tab,
 *  an admin, idle expiry), so polling it again can never succeed; any other
 *  failure is treated as transient. `results` is in the same order as `ids`. */
export function deletedStudyIds(
    ids: string[],
    results: PromiseSettledResult<unknown>[],
): Set<string> {
    return new Set(
        ids.filter((_, i) => {
            const result = results[i];
            return (
                result?.status === 'rejected' &&
                result.reason instanceof ApiError &&
                result.reason.status === 404
            );
        }),
    );
}

import { ApiError } from '../api/http';

const FIRST_POLL_DELAY_MS = 2_000;
const MAX_POLL_DELAY_MS = 15_000;

/** Delay before the next job-status poll: 2 s while the job keeps changing,
 *  doubling with every poll that saw no change, up to 15 s. */
export function nextPollDelay(unchangedPolls: number): number {
    return Math.min(MAX_POLL_DELAY_MS, FIRST_POLL_DELAY_MS * 2 ** Math.max(0, unchangedPolls));
}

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

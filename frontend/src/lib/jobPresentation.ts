import type { JobPhase, TrackedJob } from '../context/JobsContext';

/** The line under an active job's progress bar: the worker's current step
 *  once the job runs. */
export function activeJobMessage(job: Pick<TrackedJob, 'phase' | 'message'>): string {
    if (job.phase === 'queued') return 'Waiting for an available worker…';
    return job.message?.trim() || 'Processing…';
}

const PHASE_ANNOUNCEMENT: Record<JobPhase, string> = {
    queued: 'waiting for an available worker',
    processing: 'harmonizing',
    done: 'harmonization complete, ready for review',
    failed: 'harmonization failed',
    cancelled: 'harmonization cancelled',
};

type AnnouncedJob = Pick<TrackedJob, 'studyName' | 'phase' | 'startedAt' | 'finishedAt'>;

export interface JobAnnouncement {
    text: string;
    /** When the announced change happened (epoch ms). */
    at: number;
}

/** The screen-reader sentence for the most recent job change: the latest
 *  finish, or a start after every finish. Removing a job never re-announces
 *  an older one; the previous sentence stays until something newer happens. */
export function nextJobAnnouncement(
    jobs: AnnouncedJob[],
    previous: JobAnnouncement | null,
): JobAnnouncement | null {
    const changedAt = (job: AnnouncedJob) => job.finishedAt ?? job.startedAt;
    let latest: AnnouncedJob | undefined;
    for (const job of jobs) {
        if (!latest || changedAt(job) >= changedAt(latest)) latest = job;
    }
    if (!latest) return previous;
    const at = changedAt(latest);
    const text = `${latest.studyName}: ${PHASE_ANNOUNCEMENT[latest.phase]}.`;
    if (previous && (at < previous.at || text === previous.text)) return previous;
    return { text, at };
}
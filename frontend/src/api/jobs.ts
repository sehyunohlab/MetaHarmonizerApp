/*  Job status polling and cancellation.  */

import { apiFetch } from './http';
import type { JobProgress } from './types';

/** Latest job state for a study, polled by the persistent jobs tracker. */
export interface JobStatus {
    study_id: string;
    /** job_runs lifecycle: queued | running | succeeded | failed | cancelled | dead_letter | null */
    state: string | null;
    attempt: number;
    error_code: string | null;
    /** Latest cached progress snapshot, or null if none yet. */
    progress: JobProgress | null;
}

export async function getJobStatus(studyId: string): Promise<JobStatus> {
    return apiFetch<JobStatus>(`/jobs/${encodeURIComponent(studyId)}`);
}

/** Request cancellation of a running job. */
export async function cancelJob(studyId: string): Promise<void> {
    await apiFetch(`/jobs/${encodeURIComponent(studyId)}/cancel`, { method: 'POST' });
}

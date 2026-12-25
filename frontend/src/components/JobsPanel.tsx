/*  Harmonization jobs — in-page section (Upload page).
 *
 *  Replaces the old floating tray. Same persistent job tracking (fed by the
 *  app-root JobsProvider, localStorage-backed, polling the backend so it
 *  survives tab-switch/reload) — just rendered inline as a normal page section
 *  instead of a docked card.
 *
 *  Shows in-progress and failed runs. A finished run is celebrated by the
 *  Upload page's "complete" card; cancelled runs are hidden entirely (a
 *  cancelled upload simply disappears).
 */

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { CheckCircle2, AlertCircle, Loader2, X, ArrowRight, Ban } from 'lucide-react';
import { useJobs, type TrackedJob } from '../context/JobsContext';
import { activeJobMessage } from '../lib/jobPresentation';
import { Card } from './ui/Card';
import ConfirmDialog from './ConfirmDialog';

function relTime(ms: number): string {
    const s = Math.max(1, Math.round((Date.now() - ms) / 1000));
    if (s < 60) return `${s}s ago`;
    const m = Math.round(s / 60);
    if (m < 60) return `${m}m ago`;
    const h = Math.round(m / 60);
    return `${h}h ago`;
}

export default function JobsPanel() {
    const { jobs, cancel, dismiss, activeCount } = useJobs();
    const navigate = useNavigate();
    const [cancelId, setCancelId] = useState<string | null>(null);

    // In-progress + failed runs only. Done runs are shown by the page's
    // "complete" card; cancelled runs are hidden.
    const visible = jobs.filter(
        (j) => j.phase === 'queued' || j.phase === 'processing' || j.phase === 'failed',
    );
    // The confirmation closes by itself if the run finishes first.
    const cancelTarget = visible.find((j) => j.studyId === cancelId && j.phase !== 'failed');
    useEffect(() => {
        if (cancelId && !cancelTarget) setCancelId(null);
    }, [cancelId, cancelTarget]);
    if (visible.length === 0) return null;

    return (
        <Card className="overflow-hidden">
            <div className="flex items-center gap-2 border-b border-slate-100 bg-slate-50/60 px-4 py-3 dark:border-slate-800 dark:bg-slate-800/40">
                {activeCount > 0 ? (
                    <Loader2 className="h-4 w-4 animate-spin text-primary-600" />
                ) : (
                    <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                )}
                <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                    {activeCount > 0
                        ? `Processing ${activeCount} ${activeCount === 1 ? 'study' : 'studies'}`
                        : 'Harmonization jobs'}
                </h3>
            </div>
            <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                {visible.map((job) => (
                    <JobRow
                        key={job.studyId}
                        job={job}
                        onCancel={() => setCancelId(job.studyId)}
                        onDismiss={() => dismiss(job.studyId)}
                        onReview={() => navigate(`/review/${job.studyId}`)}
                    />
                ))}
            </ul>
            <ConfirmDialog
                open={cancelTarget !== undefined}
                onCancel={() => setCancelId(null)}
                title="Cancel this harmonization?"
                description={
                    <p>
                        <span className="font-semibold">{cancelTarget?.studyName}</span> stops processing and is
                        marked cancelled. To harmonize it later, upload the file again.
                    </p>
                }
                cancelLabel="Keep running"
                confirmLabel="Cancel run"
                tone="danger"
                onConfirm={() => {
                    if (cancelTarget) void cancel(cancelTarget.studyId);
                    setCancelId(null);
                }}
            />
        </Card>
    );
}

function JobRow({
    job,
    onCancel,
    onDismiss,
    onReview,
}: {
    job: TrackedJob;
    onCancel: () => void;
    onDismiss: () => void;
    onReview: () => void;
}) {
    const active = job.phase === 'queued' || job.phase === 'processing';

    return (
        <li className="px-4 py-3">
            <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                    <p className="truncate text-sm font-semibold text-slate-900 dark:text-slate-100" title={job.studyName}>
                        {job.studyName}
                    </p>
                    <p className="mt-0.5 flex items-center gap-1.5 text-xs">
                        <PhaseBadge job={job} />
                        <span className="text-slate-400">·</span>
                        <span className="text-slate-500 dark:text-slate-400">
                            {job.finishedAt ? relTime(job.finishedAt) : relTime(job.startedAt)}
                        </span>
                    </p>
                </div>
                {active ? (
                    <button
                        type="button"
                        onClick={onCancel}
                        title="Cancel"
                        aria-label={`Cancel harmonization of ${job.studyName}`}
                        className="shrink-0 rounded-lg p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-500/15 dark:hover:text-rose-400"
                    >
                        <Ban className="h-4 w-4" />
                    </button>
                ) : (
                    <button
                        type="button"
                        onClick={onDismiss}
                        title="Dismiss"
                        className="shrink-0 rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                    >
                        <X className="h-4 w-4" />
                    </button>
                )}
            </div>

            {/* Progress bar while active: the worker's current step once it runs */}
            {active && (
                <div className="mt-2">
                    <div
                        role="progressbar"
                        aria-label={`Harmonization of ${job.studyName}`}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={job.phase === 'processing' ? job.pct : undefined}
                        aria-valuetext={activeJobMessage(job)}
                        className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800"
                    >
                        {job.phase === 'processing' ? (
                            <div
                                className="h-full rounded-full bg-primary-500 transition-[width] duration-500 motion-reduce:transition-none"
                                style={{ width: `${Math.min(100, Math.max(5, job.pct))}%` }}
                            />
                        ) : (
                            <div className="job-progress-indeterminate h-full w-1/3 rounded-full bg-primary-500" />
                        )}
                    </div>
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                        {activeJobMessage(job)}
                    </p>
                </div>
            )}

            {/* Action when done (kept for parity if a done job ever lands here) */}
            {job.phase === 'done' && (
                <button
                    type="button"
                    onClick={onReview}
                    className="mt-2 inline-flex items-center gap-1 text-xs font-semibold text-primary-700 hover:text-primary-800 dark:text-primary-300 dark:hover:text-primary-200"
                >
                    Review mappings <ArrowRight className="h-3 w-3" />
                </button>
            )}
            {job.phase === 'failed' && (
                <p className="mt-1.5 text-xs text-rose-700 dark:text-rose-400">{job.message || 'Harmonization failed.'}</p>
            )}
        </li>
    );
}

function PhaseBadge({ job }: { job: TrackedJob }) {
    switch (job.phase) {
        case 'done':
            return (
                <span className="inline-flex items-center gap-1 font-medium text-emerald-700 dark:text-emerald-400">
                    <CheckCircle2 className="h-3 w-3" /> Ready to review
                </span>
            );
        case 'failed':
            return (
                <span className="inline-flex items-center gap-1 font-medium text-rose-700 dark:text-rose-400">
                    <AlertCircle className="h-3 w-3" /> Failed
                </span>
            );
        case 'queued':
            return <span className="font-medium text-amber-700 dark:text-amber-400">Queued</span>;
        default:
            return <span className="font-medium text-primary-700 dark:text-primary-300">Processing</span>;
    }
}

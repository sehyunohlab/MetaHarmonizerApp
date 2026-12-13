// The UI copy is English, so numbers use English digit grouping everywhere.
const COUNT = new Intl.NumberFormat('en-US');
const KB = new Intl.NumberFormat('en-US', { style: 'unit', unit: 'kilobyte', maximumFractionDigits: 1 });
const MB = new Intl.NumberFormat('en-US', { style: 'unit', unit: 'megabyte', maximumFractionDigits: 1 });

/** "21,881". */
export function formatCount(n: number): string {
    return COUNT.format(n);
}

/** "1 row", "21,881 rows", or "— rows" when the count is unknown. */
export function pluralize(count: number | null | undefined, singular: string, plural = `${singular}s`): string {
    if (count == null) return `— ${plural}`;
    return `${COUNT.format(count)} ${count === 1 ? singular : plural}`;
}

/** File size in the binary units the server's upload caps use: "12.3 kB", "45 MB". */
export function formatFileSize(bytes: number): string {
    const mb = bytes / (1024 * 1024);
    return mb >= 1 ? MB.format(mb) : KB.format(bytes / 1024);
}

const STUDY_STATUS_LABELS: Record<string, string> = {
    queued: 'Queued',
    processing: 'Processing',
    review: 'Ready for review',
    completed: 'Completed',
    failed: 'Failed',
    cancelled: 'Cancelled',
};

/** Reader-facing study status: "review" → "Ready for review"; unknown values pass through. */
export function studyStatusLabel(status: string): string {
    return STUDY_STATUS_LABELS[status.toLowerCase()] ?? status;
}

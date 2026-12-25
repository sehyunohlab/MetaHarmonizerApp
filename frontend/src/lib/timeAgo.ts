/** Relative time since `at` (epoch ms or an ISO date): "just now", "12s ago",
 *  "3m ago", "2h ago", "5d ago"; "—" when the time is missing or invalid. */
export function timeAgo(at: number | string | null | undefined, now = Date.now()): string {
    const ms = typeof at === 'string' ? Date.parse(at) : at;
    if (ms == null || !Number.isFinite(ms)) return '—';
    const s = Math.max(0, Math.floor((now - ms) / 1000));
    if (s < 1) return 'just now';
    if (s < 60) return `${s}s ago`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ago`;
    const h = Math.floor(m / 60);
    if (h < 24) return `${h}h ago`;
    return `${Math.floor(h / 24)}d ago`;
}

/** Calls `onChange` with `timeAgo(at)` now and again whenever that text
 *  changes, checking every second. Returns a function that stops it. */
export function watchTimeAgo(
    at: number | string | null | undefined,
    onChange: (text: string) => void,
): () => void {
    let text = timeAgo(at);
    onChange(text);
    const timer = setInterval(() => {
        const next = timeAgo(at);
        if (next !== text) onChange((text = next));
    }, 1000);
    return () => clearInterval(timer);
}

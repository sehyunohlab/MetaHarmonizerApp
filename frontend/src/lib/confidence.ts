/** The server's AUTO_ACCEPT_THRESHOLD default, used until /config answers. */
export const DEFAULT_AUTO_ACCEPT_THRESHOLD = 0.9;

export type ConfidenceBand = 'high' | 'med' | 'low';

/** `high` from the auto-accept threshold up (the scores the server accepts
 *  without review), `med` from 0.5, else `low`. */
export function confidenceBand(score: number, autoAccept: number): ConfidenceBand {
    if (score >= autoAccept) return 'high';
    return score >= 0.5 ? 'med' : 'low';
}

/** Copy with each `{autoAccept}` replaced by the threshold as a percent
 *  (0.9 → "90%", 0.875 → "87.5%"). */
export function withAutoAccept(text: string, autoAccept: number): string {
    return text.split('{autoAccept}').join(`${Number((autoAccept * 100).toFixed(1))}%`);
}

const MAX_SUGGESTIONS = 12;

/** Columns to suggest for the typed text, best match first: the exact name
 *  (ignoring case), then names that start with it, then names that contain it,
 *  each tier in file order. Columns already chosen are left out. */
export function columnSuggestions(options: string[], chosen: string[], query: string): string[] {
    const q = query.trim().toLowerCase();
    const taken = new Set(chosen.map((c) => c.toLowerCase()));
    const exact: string[] = [];
    const prefix: string[] = [];
    const partial: string[] = [];
    for (const column of options) {
        const name = column.toLowerCase();
        if (taken.has(name)) continue;
        if (!q || name.includes(q)) {
            (name === q ? exact : name.startsWith(q) ? prefix : partial).push(column);
        }
    }
    return [...exact, ...prefix, ...partial].slice(0, MAX_SUGGESTIONS);
}

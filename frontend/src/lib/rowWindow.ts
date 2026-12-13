/** Rows a long list renders at first, and adds on each "Show more". */
export const ROWS_PER_PAGE = 25;

export interface RowWindow<T> {
  shown: readonly T[];
  /** How many rows the next "Show more" adds; 0 once every row is shown. */
  more: number;
}

/** The first ``limit`` rows, so a long list keeps a bounded number of DOM rows. */
export function rowWindow<T>(rows: readonly T[], limit = ROWS_PER_PAGE): RowWindow<T> {
  return { shown: rows.slice(0, limit), more: Math.min(ROWS_PER_PAGE, Math.max(0, rows.length - limit)) };
}

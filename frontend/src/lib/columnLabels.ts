/** How a column with a blank header is shown. */
export const UNNAMED_COLUMN = '(unnamed)';

export interface ColumnLabel {
  text: string;
  /** True when ``text`` stands in for a header that has no usable name. */
  placeholder: boolean;
}

/** A header as written in the uploaded file: an empty one reads "(unnamed)". */
export function headerLabel(header: string): ColumnLabel {
  return header ? { text: header, placeholder: false } : { text: UNNAMED_COLUMN, placeholder: true };
}

// The server reads uploads with pandas, which renames a blank header to
// "Unnamed: <index>" and the second "age" header to "age.1".
const PANDAS_UNNAMED = /^Unnamed: (\d+)$/;
const PANDAS_DUPLICATE = /^(.+)\.(\d+)$/;

/**
 * A column name as the server stored it, labelled the way the upload preview
 * labels headers. "<name>.<n>" counts as a duplicate only when ``columns``
 * (every column of the study) also has "<name>".
 */
export function storedColumnLabel(name: string, columns: ReadonlySet<string>): ColumnLabel {
  const unnamed = PANDAS_UNNAMED.exec(name);
  if (unnamed) return { text: `(unnamed column ${Number(unnamed[1]) + 1})`, placeholder: true };
  if (!name.trim()) return headerLabel('');
  const duplicate = PANDAS_DUPLICATE.exec(name);
  if (duplicate && columns.has(duplicate[1])) {
    return { text: `${duplicate[1]} (duplicate ${duplicate[2]})`, placeholder: false };
  }
  return headerLabel(name);
}

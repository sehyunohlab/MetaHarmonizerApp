/** Toast text after "Find suggestions". The server checks the most frequent
 *  unmatched values first and reports how many rarer ones it skipped; those
 *  are only reached once some of the checked values get a term. */
export function suggestionSummary(found: number, unchecked: number): string {
  const head =
    found === 0
      ? 'No confident ontology suggestions found'
      : `Found ${found} suggested ${found === 1 ? 'match' : 'matches'} to review`;
  if (unchecked <= 0) return `${head}.`;
  const rest = unchecked === 1 ? '1 rarer value wasn’t' : `${unchecked} rarer values weren’t`;
  return `${head}; ${rest} checked. Assign terms to some values and try again.`;
}

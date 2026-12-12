import { describe, expect, it } from 'vitest';
import { suggestionSummary } from './ontologySuggestions';

describe('suggestionSummary', () => {
  it('keeps the plain messages when every value was checked', () => {
    expect(suggestionSummary(0, 0)).toBe('No confident ontology suggestions found.');
    expect(suggestionSummary(1, 0)).toBe('Found 1 suggested match to review.');
    expect(suggestionSummary(3, 0)).toBe('Found 3 suggested matches to review.');
  });

  it('says how many rarer values were not checked', () => {
    expect(suggestionSummary(0, 37)).toBe(
      'No confident ontology suggestions found; 37 rarer values weren’t checked. Assign terms to some values and try again.',
    );
    expect(suggestionSummary(2, 1)).toBe(
      'Found 2 suggested matches to review; 1 rarer value wasn’t checked. Assign terms to some values and try again.',
    );
  });
});

// Titles that open a display name but aren't initials ("Dr. María José" → "MJ").
const HONORIFICS = new Set(['dr', 'prof', 'mr', 'mrs', 'ms', 'mx', 'miss', 'sir', 'dame']);
const LETTER_OR_DIGIT = /[\p{L}\p{N}]/u;

type GraphemeSegmenter = { segment(input: string): Iterable<{ segment: string }> };
// Intl.Segmenter isn't in this project's ES2020 lib types, and Firefox before 125 lacks it.
const Segmenter = (Intl as unknown as {
  Segmenter?: new (locales?: string, options?: { granularity: 'grapheme' }) => GraphemeSegmenter;
}).Segmenter;
const graphemes = Segmenter ? new Segmenter(undefined, { granularity: 'grapheme' }) : null;

function firstLetter(word: string): string | undefined {
  const parts = graphemes ? Array.from(graphemes.segment(word), (s) => s.segment) : Array.from(word);
  return parts.find((part) => LETTER_OR_DIGIT.test(part));
}

/**
 * Up to two avatar initials: the first letter of the first two words, skipping
 * titles such as "Dr." and words without a letter (emoji). Works on whole
 * graphemes, so an accented initial keeps its accent. Empty if nothing qualifies.
 */
export function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter((word) => word && !HONORIFICS.has(word.toLowerCase().replace(/\.$/, '')))
    .map(firstLetter)
    .filter((letter): letter is string => !!letter)
    .slice(0, 2)
    .join('')
    .toLocaleUpperCase();
}

import { describe, expect, it } from 'vitest';
import { initials } from './initials';

describe('initials', () => {
  it('takes the first letter of the first two words', () => {
    expect(initials('Ada Lovelace')).toBe('AL');
    expect(initials('jane.doe@example.org')).toBe('J');
  });

  it('skips titles and words without letters', () => {
    expect(initials('Dr. María José García')).toBe('MJ');
    expect(initials('Prof Dr. Kim')).toBe('K');
    expect(initials('👩🏽‍💻 Priya')).toBe('P');
  });

  it('keeps a whole grapheme, accent included', () => {
    expect(initials('e\u0301mile zola')).toBe('E\u0301Z');
  });

  it('is empty when nothing qualifies, so callers can fall back', () => {
    expect(initials('')).toBe('');
    expect(initials('Dr.')).toBe('');
    expect(initials('🚀')).toBe('');
  });
});

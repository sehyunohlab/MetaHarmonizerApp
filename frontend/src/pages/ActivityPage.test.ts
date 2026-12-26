import { describe, expect, it } from 'vitest';
import { meta, rowVerb } from './ActivityPage';

describe('Activity action labels', () => {
  it('labels a sign-in instead of showing its raw action key', () => {
    expect(meta('auth.sign_in').verb).toBe('Signed in');
  });

  it('keeps acronyms when a row lower-cases its label', () => {
    expect(rowVerb('Created an API token')).toBe('created an API token');
    expect(rowVerb('Ran an LLM rematch')).toBe('ran an LLM rematch');
  });
});

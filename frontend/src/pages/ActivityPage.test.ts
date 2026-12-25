import { describe, expect, it } from 'vitest';
import { meta } from './ActivityPage';

describe('Activity action labels', () => {
  it('labels a sign-in instead of showing its raw action key', () => {
    expect(meta('auth.sign_in').verb).toBe('Signed in');
  });
});

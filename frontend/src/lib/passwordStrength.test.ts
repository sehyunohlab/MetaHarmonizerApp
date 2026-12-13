import { describe, expect, it } from 'vitest';
import { passwordStrength } from './passwordStrength';

describe('passwordStrength', () => {
  it('reads "Too short" below the server minimum, however varied', () => {
    expect(passwordStrength('Abc12!x')).toMatchObject({ score: 0, label: 'Too short' });
  });

  it('reads "Too long" above the server maximum', () => {
    expect(passwordStrength('a'.repeat(201))).toMatchObject({ score: 0, label: 'Too long' });
  });

  it('scores length and variety once the length is allowed', () => {
    expect(passwordStrength('abcdefgh')).toMatchObject({ score: 1, label: 'Weak' });
    expect(passwordStrength('Abc12!xy')).toMatchObject({ score: 4, label: 'Strong' });
    expect(passwordStrength('Abc12!xyzwvu')).toMatchObject({ score: 5, label: 'Excellent' });
  });
});

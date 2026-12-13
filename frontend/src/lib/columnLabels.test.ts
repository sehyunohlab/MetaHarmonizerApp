import { describe, expect, it } from 'vitest';
import { headerLabel, storedColumnLabel } from './columnLabels';

describe('headerLabel', () => {
  it('labels only an empty header, like the upload preview always did', () => {
    expect(headerLabel('')).toEqual({ text: '(unnamed)', placeholder: true });
    expect(headerLabel('age')).toEqual({ text: 'age', placeholder: false });
    expect(headerLabel('  ')).toEqual({ text: '  ', placeholder: false });
  });
});

describe('storedColumnLabel', () => {
  const columns = new Set(['age', 'age.1', 'Unnamed: 10', '   ', 'version.2']);

  it('turns pandas blank-header names into the unnamed label with the column number', () => {
    expect(storedColumnLabel('Unnamed: 10', columns)).toEqual({ text: '(unnamed column 11)', placeholder: true });
    expect(storedColumnLabel('   ', columns)).toEqual({ text: '(unnamed)', placeholder: true });
  });

  it('marks a repeated header as a duplicate only when its base name is a column', () => {
    expect(storedColumnLabel('age.1', columns)).toEqual({ text: 'age (duplicate 1)', placeholder: false });
    expect(storedColumnLabel('version.2', columns)).toEqual({ text: 'version.2', placeholder: false });
    expect(storedColumnLabel('age', columns)).toEqual({ text: 'age', placeholder: false });
  });
});

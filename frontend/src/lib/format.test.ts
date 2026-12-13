import { describe, expect, it } from 'vitest';
import { formatCount, formatFileSize, pluralize, studyStatusLabel } from './format';

describe('formatCount', () => {
    it('groups thousands', () => {
        expect(formatCount(21881)).toBe('21,881');
    });
});

describe('pluralize', () => {
    it('agrees the noun with the count', () => {
        expect(pluralize(1, 'row')).toBe('1 row');
        expect(pluralize(0, 'row')).toBe('0 rows');
        expect(pluralize(21881, 'row')).toBe('21,881 rows');
        expect(pluralize(2, 'study', 'studies')).toBe('2 studies');
    });

    it('shows a dash for an unknown count', () => {
        expect(pluralize(undefined, 'column')).toBe('— columns');
        expect(pluralize(null, 'column')).toBe('— columns');
    });
});

describe('formatFileSize', () => {
    it('uses MB from one binary megabyte up', () => {
        expect(formatFileSize(45 * 1024 * 1024)).toBe('45 MB');
        expect(formatFileSize(1.5 * 1024 * 1024)).toBe('1.5 MB');
    });

    it('uses kB below that', () => {
        expect(formatFileSize(12_600)).toBe('12.3 kB');
    });
});

describe('studyStatusLabel', () => {
    it('names the study enum in plain words and passes unknown values through', () => {
        expect(studyStatusLabel('review')).toBe('Ready for review');
        expect(studyStatusLabel('archived')).toBe('archived');
    });
});

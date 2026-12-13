import { describe, expect, it } from 'vitest';
import { columnSuggestions } from './columnSuggestions';

describe('columnSuggestions', () => {
    const columns = ['AJCC_STAGE', 'page_count', 'AGE', 'age_at_dx', 'SEX'];

    it('puts the exact column first, then prefix and substring matches', () => {
        expect(columnSuggestions(columns, [], 'age')).toEqual(['AGE', 'age_at_dx', 'AJCC_STAGE', 'page_count']);
        expect(columnSuggestions(columns, [], ' sex ')).toEqual(['SEX']);
    });

    it('leaves out chosen columns, ignoring case', () => {
        expect(columnSuggestions(columns, ['age'], 'age')).toEqual(['age_at_dx', 'AJCC_STAGE', 'page_count']);
    });

    it('lists unchosen columns in file order for a blank query, capped at 12', () => {
        const many = Array.from({ length: 20 }, (_, i) => `col_${i}`);
        expect(columnSuggestions(many, ['col_0'], '')).toEqual(many.slice(1, 13));
    });
});

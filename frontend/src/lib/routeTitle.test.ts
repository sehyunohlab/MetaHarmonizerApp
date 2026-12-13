import { describe, expect, it } from 'vitest';
import { routeTitle } from './routeTitle';

describe('routeTitle', () => {
    it('names the page, including study sub-routes', () => {
        expect(routeTitle('/upload')).toBe('Upload · MetaHarmonizer');
        expect(routeTitle('/review/3f2a')).toBe('Schema review · MetaHarmonizer');
    });

    it('matches whole path segments only and falls back to the app name', () => {
        expect(routeTitle('/reviews')).toBe('MetaHarmonizer');
        expect(routeTitle('/')).toBe('MetaHarmonizer');
    });
});

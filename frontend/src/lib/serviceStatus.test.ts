import { describe, expect, it } from 'vitest';
import { knowledgeBaseStatus } from './serviceStatus';

describe('knowledgeBaseStatus', () => {
    it('reports the probe result instead of assuming the KB is active', () => {
        expect(knowledgeBaseStatus('ok', false)).toEqual({ label: 'Active · Local', tone: 'ok' });
        expect(knowledgeBaseStatus('disabled', false)).toEqual({ label: 'Disabled', tone: 'off' });
        expect(knowledgeBaseStatus('error: incomplete (2 required asset(s) missing)', false)).toEqual({
            label: 'Unavailable',
            tone: 'error',
        });
    });

    it('never claims a state it could not read', () => {
        expect(knowledgeBaseStatus(undefined, true).label).toBe('Checking…');
        expect(knowledgeBaseStatus(undefined, false)).toEqual({ label: 'Status unknown', tone: 'unknown' });
    });
});

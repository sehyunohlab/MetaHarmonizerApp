import { describe, expect, it } from 'vitest';
import { activeJobMessage, nextJobAnnouncement } from './jobPresentation';

describe('activeJobMessage', () => {
    it('describes queued work without claiming progress', () => {
        expect(activeJobMessage('queued')).toBe('Waiting for an available worker…');
    });

    it('describes processing without a misleading percentage', () => {
        const message = activeJobMessage('processing');
        expect(message).toBe('Processing…');
        expect(message).not.toContain('%');
    });
});

describe('nextJobAnnouncement', () => {
    it('announces the job that finished last', () => {
        const jobs = [
            { studyName: 'a', phase: 'processing' as const, startedAt: 100, finishedAt: null },
            { studyName: 'b', phase: 'done' as const, startedAt: 50, finishedAt: 200 },
        ];
        expect(nextJobAnnouncement(jobs, null)).toEqual({
            text: 'b: harmonization complete, ready for review.',
            at: 200,
        });
    });

    it('announces a run started after every finish, and its next phase', () => {
        const queued = [
            { studyName: 'a', phase: 'failed' as const, startedAt: 50, finishedAt: 200 },
            { studyName: 'c', phase: 'queued' as const, startedAt: 300, finishedAt: null },
        ];
        const first = nextJobAnnouncement(queued, null);
        expect(first?.text).toBe('c: waiting for an available worker.');
        const running = [queued[0], { ...queued[1], phase: 'processing' as const }];
        expect(nextJobAnnouncement(running, first)?.text).toBe('c: harmonizing.');
    });

    it('keeps the last sentence when the newest job is dismissed', () => {
        const previous = { text: 'b: harmonization failed.', at: 200 };
        const older = [{ studyName: 'a', phase: 'done' as const, startedAt: 10, finishedAt: 100 }];
        expect(nextJobAnnouncement(older, previous)).toBe(previous);
        expect(nextJobAnnouncement([], previous)).toBe(previous);
        expect(nextJobAnnouncement([], null)).toBeNull();
    });
});
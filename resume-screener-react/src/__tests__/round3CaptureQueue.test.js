import { describe, it, expect } from 'vitest';
import {
    createCaptureQueue,
    createMemoryCaptureStore,
} from '../lib/round3CaptureQueue';

describe('round3CaptureQueue reconduct isolation (R3-04)', () => {
    it('clears stale captures from abandoned attempts and pre-reconduct fallback timestamps', async () => {
        const queue = createCaptureQueue({ store: createMemoryCaptureStore() });
        const reconductTime = '2026-12-22T12:00:00.000Z';
        const reconductMs = Date.parse(reconductTime);

        await queue.put({
            applicationId: 'app-r3',
            attemptId: 'att-old',
            questionId: 'q1',
            createdAt: reconductMs - 60_000,
        });
        await queue.put({
            applicationId: 'app-r3',
            attemptId: 'app-r3',
            questionId: 'q2',
            createdAt: reconductMs - 30_000,
        });
        await queue.put({
            applicationId: 'app-r3',
            attemptId: 'att-new',
            questionId: 'q1',
            createdAt: reconductMs + 10_000,
        });
        await queue.put({
            applicationId: 'other-app',
            attemptId: 'att-other',
            questionId: 'q1',
            createdAt: reconductMs - 100_000,
        });

        expect(typeof queue.clearStaleForInterview).toBe('function');

        await queue.clearStaleForInterview({
            applicationId: 'app-r3',
            activeAttemptId: 'att-new',
            reconductedAt: reconductTime,
        });

        expect(await queue.list('att-old')).toHaveLength(0);
        expect(await queue.list('app-r3')).toHaveLength(0);
        expect(await queue.list('att-new')).toHaveLength(1);
        expect(await queue.list('att-other')).toHaveLength(1);
    });
});

import { describe, expect, it, vi } from 'vitest';
import {
    captureKey,
    classifyLocalCapture,
    createCaptureQueue,
    createClientAnswerId,
    createMemoryCaptureStore,
    reconcileLocalCaptures,
} from '../round3CaptureQueue';

const makeCapture = (overrides = {}) => ({
    attemptId: 'attempt-1',
    questionId: 'q1',
    qId: 'q1',
    clientAnswerId: 'client-1',
    isPractice: false,
    duration: 30,
    createdAt: 1000,
    blob: new Blob(['audio'], { type: 'audio/webm' }),
    ...overrides,
});

describe('durable Round 3 capture queue', () => {
    it('persists captures by attempt and question and lists them oldest first', async () => {
        const queue = createCaptureQueue({ store: createMemoryCaptureStore() });

        await queue.put(makeCapture({ questionId: 'q2', qId: 'q2', createdAt: 2000 }));
        await queue.put(makeCapture({ questionId: 'q1', qId: 'q1', createdAt: 1000 }));
        await queue.put(
            makeCapture({
                attemptId: 'attempt-2',
                questionId: 'q1',
                qId: 'q1',
                createdAt: 500,
            })
        );

        expect(captureKey('attempt-1', 'q1')).toBe('attempt-1::q1');
        const records = await queue.list('attempt-1');
        expect(records.map((record) => record.questionId)).toEqual(['q1', 'q2']);
        expect(records[0].createdAt).toBe(1000);
        expect(records[1].createdAt).toBe(2000);

        const stored = await queue.get('attempt-1', 'q2');
        expect(stored.clientAnswerId).toBe('client-1');
        expect(stored.questionId).toBe('q2');
    });

    it('removes a capture by key or only when the recording identity matches', async () => {
        const queue = createCaptureQueue({ store: createMemoryCaptureStore() });
        await queue.put(makeCapture());

        // A stale upload finishing must not delete a newer re-recording.
        await queue.removeIfMatch('attempt-1', 'q1', 'older-client');
        expect(await queue.get('attempt-1', 'q1')).not.toBeNull();

        await queue.removeIfMatch('attempt-1', 'q1', 'client-1');
        expect(await queue.get('attempt-1', 'q1')).toBeNull();

        await queue.put(makeCapture({ clientAnswerId: 'client-2' }));
        await queue.remove('attempt-1', 'q1');
        expect(await queue.get('attempt-1', 'q1')).toBeNull();
    });

    it('clears only the requested attempt', async () => {
        const queue = createCaptureQueue({ store: createMemoryCaptureStore() });
        await queue.put(makeCapture({ questionId: 'q1', qId: 'q1' }));
        await queue.put(makeCapture({ questionId: 'q2', qId: 'q2' }));
        await queue.put(
            makeCapture({ attemptId: 'attempt-2', questionId: 'q1', qId: 'q1' })
        );

        await queue.clearAttempt('attempt-1');

        expect(await queue.list('attempt-1')).toEqual([]);
        expect((await queue.list('attempt-2')).map((r) => r.questionId)).toEqual(['q1']);
    });

    it('keeps working in memory when IndexedDB or the injected store fails', async () => {
        const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const brokenStore = {
            durable: true,
            async get() {
                throw new Error('blocked');
            },
            async put() {
                throw new Error('quota exceeded');
            },
            async delete() {
                throw new Error('blocked');
            },
            async values() {
                throw new Error('blocked');
            },
        };
        const queue = createCaptureQueue({ store: brokenStore });

        await queue.put(makeCapture());
        const records = await queue.list('attempt-1');
        expect(records).toHaveLength(1);
        expect(records[0].questionId).toBe('q1');

        await queue.removeIfMatch('attempt-1', 'q1', 'client-1');
        expect(await queue.list('attempt-1')).toEqual([]);
        warnSpy.mockRestore();
    });

    it('creates unique client answer ids', () => {
        const first = createClientAnswerId();
        const second = createClientAnswerId();
        expect(typeof first).toBe('string');
        expect(first.length).toBeGreaterThan(8);
        expect(first).not.toBe(second);
    });
});

describe('reconciling local captures with server answers', () => {
    const capture = makeCapture({ clientAnswerId: 'capture-1' });

    it('accepts a capture the server already queued or evaluated', () => {
        expect(
            classifyLocalCapture(capture, {
                question_id: 'q1',
                client_answer_id: 'capture-1',
                evaluation_status: 'received',
                audio_storage_path: 'attempt-1/audio/q1.webm',
            })
        ).toBe('accepted');
        expect(
            classifyLocalCapture(capture, {
                question_id: 'q1',
                client_answer_id: 'capture-1',
                evaluation_status: 'processing',
                audio_storage_path: 'attempt-1/audio/q1.webm',
            })
        ).toBe('accepted');
        expect(
            classifyLocalCapture(capture, {
                question_id: 'q1',
                client_answer_id: 'capture-1',
                evaluation_status: 'completed',
                scores: { overall: 80 },
                transcript: 'answer',
                audio_storage_path: 'attempt-1/audio/q1.webm',
            })
        ).toBe('accepted');
        expect(
            classifyLocalCapture(capture, {
                question_id: 'q1',
                client_answer_id: 'capture-1',
                evaluation_status: 'manual_review',
                audio_storage_path: 'attempt-1/audio/q1.webm',
            })
        ).toBe('accepted');
    });

    it('flags silent captures for re-record and unsaved captures for upload', () => {
        expect(
            classifyLocalCapture(capture, {
                question_id: 'q1',
                client_answer_id: 'capture-1',
                evaluation_status: 'no_speech',
                audio_storage_path: 'attempt-1/audio/q1.webm',
            })
        ).toBe('needs_rerecord');

        // A different client id means this local clip was never accepted.
        expect(
            classifyLocalCapture(capture, {
                question_id: 'q1',
                client_answer_id: 'some-other-capture',
                evaluation_status: 'completed',
                scores: { overall: 80 },
                transcript: 'answer',
                audio_storage_path: 'attempt-1/audio/q1.webm',
            })
        ).toBe('upload');

        expect(classifyLocalCapture(capture, null)).toBe('upload');
    });

    it('handles practice captures separately from scored ones', () => {
        const practice = makeCapture({
            questionId: 'q0',
            qId: 'q0',
            clientAnswerId: 'practice-1',
            isPractice: true,
        });
        expect(
            classifyLocalCapture(practice, {
                question_id: 'q0',
                client_answer_id: 'practice-1',
                evaluation_status: 'practice',
                audible: true,
                audio_storage_path: 'attempt-1/audio/q0.webm',
            })
        ).toBe('accepted');
        expect(
            classifyLocalCapture(practice, {
                question_id: 'q0',
                client_answer_id: 'practice-1',
                evaluation_status: 'processing',
                is_practice: true,
                audio_storage_path: 'attempt-1/audio/q0.webm',
            })
        ).toBe('accepted');
        expect(
            classifyLocalCapture(practice, {
                question_id: 'q0',
                client_answer_id: 'practice-1',
                evaluation_status: 'no_speech',
                audible: false,
                audio_storage_path: 'attempt-1/audio/q0.webm',
            })
        ).toBe('needs_rerecord');
    });

    it('partitions queued captures into pending uploads and resolved entries', () => {
        const pendingCapture = makeCapture({
            questionId: 'q2',
            qId: 'q2',
            clientAnswerId: 'capture-q2',
        });
        const acceptedCapture = makeCapture({
            questionId: 'q1',
            qId: 'q1',
            clientAnswerId: 'capture-q1',
        });
        const silentCapture = makeCapture({
            questionId: 'q3',
            qId: 'q3',
            clientAnswerId: 'capture-q3',
        });

        const result = reconcileLocalCaptures(
            [pendingCapture, acceptedCapture, silentCapture],
            [
                {
                    question_id: 'q1',
                    client_answer_id: 'capture-q1',
                    evaluation_status: 'received',
                    audio_storage_path: 'attempt-1/audio/q1.webm',
                },
                {
                    question_id: 'q3',
                    client_answer_id: 'capture-q3',
                    evaluation_status: 'no_speech',
                    audio_storage_path: 'attempt-1/audio/q3.webm',
                },
            ]
        );

        expect(result.pending).toEqual([pendingCapture]);
        expect(result.resolved.map((entry) => [entry.capture.questionId, entry.action])).toEqual([
            ['q1', 'accepted'],
            ['q3', 'needs_rerecord'],
        ]);
    });
});

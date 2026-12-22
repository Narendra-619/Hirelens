import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const getSession = vi.hoisted(() => vi.fn());
const refreshSession = vi.hoisted(() => vi.fn());

vi.mock('../lib/supabase', () => ({
    supabase: {
        auth: {
            getSession,
            refreshSession,
        },
    },
}));

import {
    ApiError,
    audioFileExtension,
    fetchAttemptAnswers,
    manualScoreHRAnswer,
    submitHRAnswer,
} from '../api';

describe('submitHRAnswer timeout', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        getSession.mockResolvedValue({
            data: { session: { access_token: 'test-token' } },
        });
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
        vi.clearAllMocks();
    });

    it('aborts a stalled answer ingest at the bounded request timeout', async () => {
        let signal;
        const fetchMock = vi.fn((_url, options) => {
            signal = options.signal;
            return new Promise((_resolve, reject) => {
                options.signal.addEventListener('abort', () => {
                    const error = new Error('Aborted');
                    error.name = 'AbortError';
                    reject(error);
                });
            });
        });
        vi.stubGlobal('fetch', fetchMock);

        const pending = submitHRAnswer(
            'attempt-1',
            'q1',
            new Blob(['audio'], { type: 'audio/webm' }),
            30,
            'client-answer-1'
        ).catch((error) => error);

        await vi.advanceTimersByTimeAsync(0);
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(signal.aborted).toBe(false);

        // Ingest only stores the clip now; it no longer waits through the old
        // 240s synchronous STT/evaluation budget.
        await vi.advanceTimersByTimeAsync(59999);
        expect(signal.aborted).toBe(false);

        await vi.advanceTimersByTimeAsync(1);
        const error = await pending;
        expect(error).toBeInstanceOf(ApiError);
        expect(error.status).toBe(0);
        expect(error.message).toContain('timed out');
    });

    it('sends the client answer id and returns the 202 accepted ingest payload', async () => {
        vi.useRealTimers();
        let body;
        const accepted = {
            status: 'accepted',
            question_id: 'q1',
            client_answer_id: 'client-answer-1',
            duplicate: false,
            evaluation: {
                evaluation_status: 'received',
                is_practice: false,
                recording_saved: true,
            },
        };
        vi.stubGlobal(
            'fetch',
            vi.fn(async (_url, options) => {
                body = options.body;
                return {
                    ok: true,
                    status: 202,
                    text: async () => JSON.stringify(accepted),
                };
            })
        );

        const result = await submitHRAnswer(
            'attempt-1',
            'q1',
            new Blob(['audio'], { type: 'audio/webm' }),
            30,
            'client-answer-1'
        );

        expect(body.get('client_answer_id')).toBe('client-answer-1');
        expect(body.get('question_id')).toBe('q1');
        expect(result).toEqual(accepted);
    });

    it('refreshes the session and retries once on 401, or surfaces session expiry', async () => {
        vi.useRealTimers();
        refreshSession.mockResolvedValueOnce({
            data: { session: { access_token: 'fresh-token' } },
        });
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce({
                ok: false,
                status: 401,
                text: async () => JSON.stringify({ detail: 'Token expired' }),
            })
            .mockResolvedValueOnce({
                ok: true,
                status: 200,
                text: async () => JSON.stringify([{ question_id: 'q1' }]),
            });
        vi.stubGlobal('fetch', fetchMock);

        const rows = await fetchAttemptAnswers('attempt-1');
        expect(rows).toEqual([{ question_id: 'q1' }]);
        expect(refreshSession).toHaveBeenCalledTimes(1);
        expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe('Bearer fresh-token');

        refreshSession.mockResolvedValueOnce({ data: { session: null } });
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue({
                ok: false,
                status: 401,
                text: async () => JSON.stringify({ detail: 'Unauthorized' }),
            })
        );

        await expect(fetchAttemptAnswers('attempt-1')).rejects.toThrow(/session has expired/i);
    });

    it('keeps the recorded MIME type extension in multipart upload filenames', async () => {
        expect(audioFileExtension(new Blob(['a'], { type: 'audio/webm;codecs=opus' }))).toBe(
            'webm'
        );
        expect(audioFileExtension(new Blob(['a'], { type: 'audio/mp4' }))).toBe('mp4');
        expect(audioFileExtension(new Blob(['a'], { type: 'audio/x-m4a' }))).toBe('m4a');
        expect(audioFileExtension(new Blob(['a'], { type: 'audio/mpeg' }))).toBe('mp3');
        expect(audioFileExtension(new Blob(['a'], { type: 'audio/wav' }))).toBe('wav');
        expect(audioFileExtension(new Blob(['a'], { type: 'audio/ogg' }))).toBe('ogg');
        expect(audioFileExtension(new Blob(['a']))).toBe('webm');

        let body;
        vi.stubGlobal(
            'fetch',
            vi.fn(async (_url, options) => {
                body = options.body;
                return {
                    ok: true,
                    status: 200,
                    text: async () => JSON.stringify({ status: 'ok' }),
                };
            })
        );

        const saved = await submitHRAnswer(
            'attempt-1',
            'q1',
            new Blob(['audio'], { type: 'audio/mp4' }),
            30,
            'client-answer-1'
        );

        const file = body.get('audio');
        expect(file.name).toBe('answer_q1.mp4');
        expect(file.type).toBe('audio/mp4');
        expect(body.get('client_answer_id')).toBe('client-answer-1');
    });

    it('explains an unreachable backend and offline browser instead of masking it', async () => {
        vi.useRealTimers();
        vi.stubGlobal('navigator', { onLine: true });
        vi.stubGlobal('fetch', vi.fn(async () => {
            throw new TypeError('Failed to fetch');
        }));

        const error = await submitHRAnswer(
            'attempt-1',
            'q1',
            new Blob(['audio'], { type: 'audio/webm' }),
            30
        ).catch((err) => err);
        expect(error).toBeInstanceOf(ApiError);
        expect(error.status).toBe(0);
        expect(error.message).toMatch(/backend server is running/i);
        expect(error.message).toMatch(/cors/i);

        vi.stubGlobal('navigator', { onLine: false });
        await expect(
            submitHRAnswer(
                'attempt-1',
                'q1',
                new Blob(['audio'], { type: 'audio/webm' }),
                30
            )
        ).rejects.toThrow(/offline/i);
    });

    it('posts manual recruiter score payloads cleanly to manual-score endpoint', async () => {
        vi.useRealTimers();
        let capturedUrl = '';
        let capturedOptions = null;
        vi.stubGlobal(
            'fetch',
            vi.fn(async (url, options) => {
                capturedUrl = url;
                capturedOptions = options;
                return {
                    ok: true,
                    status: 200,
                    text: async () =>
                        JSON.stringify({ status: 'manual_scored', overall_score: 79.3 }),
                };
            })
        );

        const res = await manualScoreHRAnswer('att-1', 'q2_5', {
            score: 70,
            reason: 'Reviewed audio directly',
        });
        expect(res.overall_score).toBe(79.3);
        expect(capturedUrl).toMatch(/\/round3\/attempts\/att-1\/answers\/q2_5\/manual-score$/);
        expect(capturedOptions.method).toBe('POST');
        expect(JSON.parse(capturedOptions.body)).toEqual({
            score: 70,
            reason: 'Reviewed audio directly',
        });
    });
});

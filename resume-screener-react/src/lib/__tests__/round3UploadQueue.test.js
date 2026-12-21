import { describe, expect, it } from 'vitest';
import {
    UPLOAD_FAILED,
    UPLOAD_PENDING,
    UPLOAD_SAVED,
    UPLOAD_RETRY_BASE_MS,
    UPLOAD_RETRY_MAX_MS,
    failedUploadIds,
    formatFinalSavingProgress,
    formatQuestionSavingChip,
    formatUploadStatus,
    isRetryableUploadError,
    markUploadFailed,
    markUploadPending,
    markUploadSaved,
    pendingUploadIds,
    shouldWarnBeforeUnload,
    summarizeUploads,
    uploadRetryDelayMs,
} from '../round3UploadQueue';
import { canRescoreAnswer } from '../round3Interview';

describe('Round 3 upload queue', () => {
    it('tracks pending, saved and failed answers without mutating the old state', () => {
        const pending = markUploadPending({}, 'q1');
        expect(pending.q1.status).toBe(UPLOAD_PENDING);

        const saved = markUploadSaved(pending, 'q1');
        expect(saved.q1.status).toBe(UPLOAD_SAVED);
        expect(pending.q1.status).toBe(UPLOAD_PENDING);

        const failed = markUploadFailed(saved, 'q2', new Error('network down'));
        expect(failed.q2.status).toBe(UPLOAD_FAILED);
        expect(failed.q2.error).toContain('network down');
        expect(failed.q2.needsRerecord).toBe(false);
        expect(saved.q2).toBeUndefined();
    });

    it('marks a silent clip as needing a new recording instead of a retry', () => {
        const failed = markUploadFailed({}, 'q2', 'no speech detected', {
            needsRerecord: true,
        });
        expect(failed.q2.needsRerecord).toBe(true);
        expect(failed.q2.durable).toBe(false);

        const durableSilent = markUploadFailed({}, 'q2', 'no speech detected', {
            needsRerecord: true,
            durable: true,
        });
        expect(durableSilent.q2.durable).toBe(true);
        expect(formatUploadStatus(durableSilent)).toBe('1 answer had no speech detected');

        const mixed = markUploadFailed(durableSilent, 'q3', 'offline');
        expect(formatUploadStatus(mixed)).toBe('2 answers not saved');
    });

    it('counts each state for the progress chip', () => {
        let states = {};
        states = markUploadPending(states, 'q1');
        states = markUploadPending(states, 'q2');
        states = markUploadSaved(states, 'q1');
        states = markUploadFailed(states, 'q3', 'offline');

        expect(summarizeUploads(states)).toEqual({
            pending: 1,
            saved: 1,
            failed: 1,
            total: 3,
        });
    });

    it('shows a blocking message when an answer failed, otherwise the pending count', () => {
        expect(formatUploadStatus({})).toBe('');

        const pending = markUploadPending(
            markUploadPending({}, 'q1'),
            'q2'
        );
        expect(formatUploadStatus(pending)).toBe('Saving answers… (2 pending)');

        const failed = markUploadFailed(pending, 'q2', 'offline');
        expect(formatUploadStatus(failed)).toBe('1 answer not saved');
    });

    it('formats per-question saving chip and final N-of-M progress', () => {
        const questions = [
            { id: 'q0', isPractice: true },
            { id: 'q1_4', isPractice: false },
            { id: 'q2', isPractice: false },
            { id: 'q3', isPractice: false },
        ];
        let states = markUploadSaved({}, 'q1_4');
        states = markUploadPending(states, 'q2');
        expect(formatQuestionSavingChip(states, questions)).toBe('Saving Q2…');
        expect(formatFinalSavingProgress(states, 5)).toBe('Saving answers… 1 of 5');

        states = markUploadPending(states, 'q3');
        expect(formatQuestionSavingChip(states, questions)).toBe('Saving Q2, Q3…');
    });

    it('lists failed and pending questions in insertion order', () => {
        let states = markUploadPending({}, 'q1');
        states = markUploadFailed(states, 'q2', 'offline');
        states = markUploadFailed(states, 'q3', 'timeout');

        expect(failedUploadIds(states)).toEqual(['q2', 'q3']);
        expect(pendingUploadIds(states)).toEqual(['q1']);
    });

    it('warns before unload while an upload or the final submit is pending', () => {
        expect(shouldWarnBeforeUnload({ states: {}, submitting: false })).toBe(false);
        expect(
            shouldWarnBeforeUnload({
                states: markUploadPending({}, 'q1'),
                submitting: false,
            })
        ).toBe(true);
        expect(shouldWarnBeforeUnload({ states: {}, submitting: true })).toBe(true);
        expect(
            shouldWarnBeforeUnload({
                states: markUploadSaved({}, 'q1'),
                submitting: false,
            })
        ).toBe(false);
        expect(
            shouldWarnBeforeUnload({
                states: {},
                submitting: false,
                hasQueuedCaptures: true,
            })
        ).toBe(true);
    });

    it('backs off retries with a cap and only retries transient upload errors', () => {
        expect(uploadRetryDelayMs(0)).toBe(UPLOAD_RETRY_BASE_MS);
        expect(uploadRetryDelayMs(1)).toBe(UPLOAD_RETRY_BASE_MS * 2);
        expect(uploadRetryDelayMs(2)).toBe(UPLOAD_RETRY_BASE_MS * 4);
        expect(uploadRetryDelayMs(50)).toBe(UPLOAD_RETRY_MAX_MS);
        expect(uploadRetryDelayMs(-3)).toBe(UPLOAD_RETRY_BASE_MS);

        expect(isRetryableUploadError({ status: 0 })).toBe(true);
        expect(isRetryableUploadError({ status: 408 })).toBe(true);
        expect(isRetryableUploadError({ status: 425 })).toBe(true);
        expect(isRetryableUploadError({ status: 429 })).toBe(true);
        expect(isRetryableUploadError({ status: 500 })).toBe(true);
        expect(isRetryableUploadError({ status: 503 })).toBe(true);
        expect(isRetryableUploadError(new Error('offline'))).toBe(true);

        expect(isRetryableUploadError({ status: 400 })).toBe(false);
        expect(isRetryableUploadError({ status: 401 })).toBe(false);
        expect(isRetryableUploadError({ status: 409 })).toBe(false);
        expect(isRetryableUploadError({ status: 413 })).toBe(false);
        expect(isRetryableUploadError({ status: 422 })).toBe(false);
    });
});

describe('Round 3 re-score eligibility', () => {
    it('allows a manual-review answer with a saved recording', () => {
        expect(
            canRescoreAnswer({
                question_category: 'behavioral',
                evaluation_status: 'manual_review',
                scores: {},
                transcript: '',
                audio_storage_path: 'attempt-1/audio/q2.webm',
            })
        ).toBe(true);
    });

    it('allows a transcript-only server failure to be re-scored', () => {
        expect(
            canRescoreAnswer({
                question_category: 'intro',
                evaluation_status: 'unavailable',
                reason_code: 'evaluator_unavailable',
                scores: {},
                transcript: 'I led the migration.',
                audio_storage_path: '',
            })
        ).toBe(true);
    });

    it('does not offer a re-score for a completed or practice answer', () => {
        expect(
            canRescoreAnswer({
                question_category: 'behavioral',
                evaluation_status: 'completed',
                scores: { overall: 82 },
                transcript: 'I led the migration.',
            })
        ).toBe(false);

        expect(
            canRescoreAnswer({
                question_category: 'practice',
                is_practice: true,
                evaluation_status: 'practice',
                scores: {},
                transcript: 'Testing the microphone.',
            })
        ).toBe(false);
    });

    it('requires either a transcript or a reviewable recording', () => {
        expect(
            canRescoreAnswer({
                question_category: 'behavioral',
                evaluation_status: 'manual_review',
                scores: {},
                transcript: '',
                audio_storage_path: '',
            })
        ).toBe(false);

        expect(
            canRescoreAnswer({
                question_category: 'behavioral',
                evaluation_status: 'manual_review',
                scores: {},
                transcript: '',
                audio_storage_path: 'emergency/q2.webm',
            })
        ).toBe(false);
    });
});

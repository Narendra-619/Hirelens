import { describe, it, expect, vi } from 'vitest';
import {
    formatRound3AnswerScores,
    formatRound3OverallScore,
    isAnsweredAnswer,
    syncMediaRecorderPause,
} from '../lib/round3Interview';

describe('Prompt 9 Round 3 UI & durability fixes (R3-07, R3-09)', () => {
    it('R3-07: preserves saved non-practice no_speech answers on refresh without saving empty/practice ones', () => {
        expect(
            isAnsweredAnswer({
                question_id: 'q2',
                evaluation_status: 'no_speech',
                audio_storage_path: 'attempt-1/audio/q2.mp4',
                scores: {},
            })
        ).toBe(true);

        // Practice no_speech must remain re-recordable even with stored audio
        expect(
            isAnsweredAnswer({
                question_id: 'q0',
                is_practice: true,
                evaluation_status: 'no_speech',
                audio_storage_path: 'attempt-1/audio/q0.webm',
                scores: {},
            })
        ).toBe(false);

        // Legacy/unsaved no_speech without durable audio stays unanswered
        expect(
            isAnsweredAnswer({
                question_id: 'q2',
                evaluation_status: 'no_speech',
                scores: {},
            })
        ).toBe(false);
    });

    it('R3-09: never fabricates 80 or 0% for unscored Round 3 answers or missing overall scores', () => {
        const unscored = formatRound3AnswerScores({});
        expect(unscored.overall).toBeNull();
        expect(unscored.relevance).toBeNull();
        expect(unscored.clarity).toBeNull();
        expect(unscored.behavioral).toBeNull();
        expect(unscored.overallLabel).toBe('Pending');

        const scored = formatRound3AnswerScores({
            overall: 74.4,
            relevance: 70,
            clarity: 76,
            behavioral: 78,
        });
        expect(scored.overall).toBe(74);
        expect(scored.overallLabel).toBe('AI Score: 74/100');

        expect(formatRound3OverallScore(null)).toBe('Pending');
        expect(formatRound3OverallScore(undefined)).toBe('Pending');
        expect(formatRound3OverallScore(0)).toBe('0%');
        expect(formatRound3OverallScore(80.6)).toBe('80.6%');
    });

    it('R3-06: pauses and resumes MediaRecorder synchronously with mic/permission interruptions', () => {
        const recorder = {
            state: 'recording',
            pause: vi.fn(() => {
                recorder.state = 'paused';
            }),
            resume: vi.fn(() => {
                recorder.state = 'recording';
            }),
        };

        syncMediaRecorderPause(recorder, true);
        expect(recorder.pause).toHaveBeenCalledTimes(1);
        expect(recorder.state).toBe('paused');

        syncMediaRecorderPause(recorder, false);
        expect(recorder.resume).toHaveBeenCalledTimes(1);
        expect(recorder.state).toBe('recording');
    });
});

import { describe, expect, it, vi } from 'vitest';
import {
    canManualScoreAnswer,
    canRescoreAnswer,
    classifyPracticeEvaluation,
    describeAnswerUploadError,
    findFirstUnansweredIndex,
    isAcceptedAnswerResponse,
    isAnsweredAnswer,
    isFinalAnswer,
    isManualReviewAnswer,
    isManualReviewEvaluation,
    isManualScoredAnswer,
    isPracticeQuestion,
    isRound3Evaluating,
    loadRound3Interview,
    reconcileAnswerAfterTimeout,
    resolveRecordedDuration,
    shouldAutoAdvanceOnTimer,
    shouldAutoRecordQuestion,
} from '../round3Interview';

const QUESTIONS = [
    { id: 'q0', prompt: 'Practice', category: 'practice' },
    { id: 'q1', prompt: 'Intro', category: 'intro' },
    { id: 'q2', prompt: 'Behavioral', category: 'behavioral' },
    { id: 'q3', prompt: 'Situational', category: 'situational' },
    { id: 'q4', prompt: 'Culture', category: 'culture' },
    { id: 'q5', prompt: 'Goals', category: 'goals' },
];

const finalScored = (questionId, overall = 80) => ({
    question_id: questionId,
    evaluation_status: 'completed',
    scores: { overall },
    transcript: `transcript for ${questionId}`,
});

const finalPractice = {
    question_id: 'q0',
    evaluation_status: 'practice',
    audible: true,
    scores: {},
    transcript: 'practice transcript',
};

const manualReview = {
    question_id: 'q2',
    evaluation_status: 'manual_review',
    reason_code: 'evaluator_unavailable',
    needs_human_review: true,
    retryable: false,
    scores: {},
    transcript: '',
    audio_storage_path: 'attempt-1/audio/q2.webm',
};

function detail(roundOverrides = {}) {
    return {
        application: {
            id: 'app-1',
            job_role_id: 'role-1',
        },
        rounds: [
            {
                round_number: 3,
                round_status: 'Pending',
                completed_at: null,
                details: {},
                ...roundOverrides,
            },
        ],
    };
}

function loadArgs(overrides = {}) {
    const calls = [];
    const fetchApplicationDetail = vi.fn(async () => {
        calls.push('detail');
        return overrides.detail || detail();
    });
    const startAttempt = vi.fn(async () => {
        calls.push('start');
        return overrides.attempt || { id: 'attempt-1', status: 'in_progress' };
    });
    const fetchQuestions = vi.fn(async () => {
        calls.push('questions');
        return overrides.questions || QUESTIONS;
    });
    const fetchAnswers = vi.fn(async () => {
        calls.push('answers');
        return overrides.answers || [];
    });

    return {
        calls,
        args: {
            applicationId: 'app-1',
            fetchApplicationDetail,
            startAttempt,
            fetchQuestions,
            fetchAnswers,
        },
    };
}

describe('Round 3 interview loading', () => {
    it('does not start a new attempt when Round 3 is already complete', async () => {
        const { calls, args } = loadArgs({
            detail: detail({ round_status: 'Under Review' }),
        });

        const result = await loadRound3Interview(args);

        expect(result.completed).toBe(true);
        expect(calls).toEqual(['detail']);
        expect(args.startAttempt).not.toHaveBeenCalled();
        expect(args.fetchQuestions).not.toHaveBeenCalled();
    });

    it('reads a completion status stored on the round details', async () => {
        const { calls, args } = loadArgs({
            detail: detail({
                round_status: 'In Progress',
                details: { round_status: 'Under Review' },
            }),
        });

        const result = await loadRound3Interview(args);

        expect(result.completed).toBe(true);
        expect(calls).toEqual(['detail']);
    });

    it('does not fetch questions when /start fails', async () => {
        const { args } = loadArgs();
        args.startAttempt.mockRejectedValueOnce(new Error('start failed'));

        await expect(loadRound3Interview(args)).rejects.toThrow('start failed');
        expect(args.fetchQuestions).not.toHaveBeenCalled();
        expect(args.fetchAnswers).not.toHaveBeenCalled();
    });

    it('does not fetch questions when /start returns a completed attempt', async () => {
        const { calls, args } = loadArgs({
            attempt: { id: 'app-1', status: 'completed' },
        });

        const result = await loadRound3Interview(args);

        expect(result.completed).toBe(true);
        expect(calls).toEqual(['detail', 'start']);
        expect(args.fetchQuestions).not.toHaveBeenCalled();
    });

    it('fetches questions and answers only after /start succeeds', async () => {
        const { calls, args } = loadArgs();

        const result = await loadRound3Interview(args);

        expect(result.completed).toBe(false);
        expect(result.attemptId).toBe('attempt-1');
        expect(calls).toEqual(['detail', 'start', 'questions', 'answers']);
        expect(args.fetchQuestions).toHaveBeenCalledWith('role-1', 'app-1');
        expect(args.fetchAnswers).toHaveBeenCalledWith('attempt-1');
    });

    it('does not fetch questions when /start returns no attempt id', async () => {
        const { args } = loadArgs({ attempt: { status: 'in_progress' } });

        await expect(loadRound3Interview(args)).rejects.toThrow(/could not start/i);
        expect(args.fetchQuestions).not.toHaveBeenCalled();
        expect(args.fetchAnswers).not.toHaveBeenCalled();
    });

    it('resumes at the first unanswered question', async () => {
        const { args } = loadArgs({
            answers: [
                finalPractice,
                finalScored('q1'),
                {
                    question_id: 'q2',
                    evaluation_status: 'no_speech',
                    scores: {},
                    transcript: '',
                },
            ],
        });

        const result = await loadRound3Interview(args);

        expect(result.currentIndex).toBe(2);
        expect(result.answeredQuestionIds).toEqual(['q0', 'q1']);
    });

    it('keeps the first unanswered question even when later ones are final', async () => {
        const { args } = loadArgs({
            answers: [finalPractice, finalScored('q1'), finalScored('q4'), finalScored('q5')],
        });

        const result = await loadRound3Interview(args);

        expect(result.currentIndex).toBe(2);
    });

    it('resumes after a manual-review answer without reopening it', async () => {
        const { args } = loadArgs({
            answers: [finalPractice, finalScored('q1'), manualReview],
        });

        const result = await loadRound3Interview(args);

        expect(result.currentIndex).toBe(3);
        expect(result.answeredQuestionIds).toEqual(['q0', 'q1', 'q2']);
    });

    it('returns the last question when every answer is final', async () => {
        const { args } = loadArgs({
            answers: [
                finalPractice,
                finalScored('q1'),
                finalScored('q2'),
                finalScored('q3'),
                finalScored('q4'),
                finalScored('q5'),
            ],
        });

        const result = await loadRound3Interview(args);

        expect(result.currentIndex).toBe(5);
        expect(result.answeredQuestionIds).toHaveLength(6);
    });

    it('rejects when the server returns no questions', async () => {
        const { args } = loadArgs({ questions: [] });

        await expect(loadRound3Interview(args)).rejects.toThrow(/questions/i);
        expect(args.fetchAnswers).not.toHaveBeenCalled();
    });

    it('surfaces answer-loading failures instead of silently restarting', async () => {
        const { args } = loadArgs();
        args.fetchAnswers.mockRejectedValueOnce(new Error('answers unavailable'));

        await expect(loadRound3Interview(args)).rejects.toThrow('answers unavailable');
    });
});

describe('Round 3 answer finality', () => {
    it('accepts a completed scored answer with an overall score', () => {
        expect(isFinalAnswer(finalScored('q1', 81.5))).toBe(true);
    });

    it('rejects no_speech and unscored answers', () => {
        expect(
            isFinalAnswer({
                question_id: 'q2',
                evaluation_status: 'no_speech',
                scores: {},
                transcript: '',
            })
        ).toBe(false);
        expect(
            isFinalAnswer({
                question_id: 'q2',
                evaluation_status: 'completed',
                scores: {},
                transcript: 'text',
            })
        ).toBe(false);
    });

    it('accepts the legacy shape with a transcript and overall score', () => {
        expect(
            isFinalAnswer({
                question_id: 'q3',
                scores: { overall: 75 },
                transcript: 'legacy answer',
            })
        ).toBe(true);
        expect(
            isFinalAnswer({
                question_id: 'q3',
                scores: { overall: 75 },
                transcript: '',
            })
        ).toBe(false);
    });

    it('accepts an audible practice answer and rejects an inaudible one', () => {
        expect(isFinalAnswer(finalPractice)).toBe(true);
        expect(isFinalAnswer({ ...finalPractice, audible: false })).toBe(false);
    });
});

describe('findFirstUnansweredIndex', () => {
    it('uses the first question when nothing has been answered', () => {
        expect(findFirstUnansweredIndex(QUESTIONS, [])).toBe(0);
    });

    it('uses the last question when all are answered', () => {
        const answers = QUESTIONS.map((q) =>
            q.isPractice || q.category === 'practice'
                ? { ...finalPractice, question_id: q.id }
                : finalScored(q.id)
        );
        expect(findFirstUnansweredIndex(QUESTIONS, answers)).toBe(QUESTIONS.length - 1);
    });
});

describe('manual review answers', () => {
    it('counts a saved manual-review answer as answered but not scored', () => {
        expect(isFinalAnswer(manualReview)).toBe(false);
        expect(isManualReviewAnswer(manualReview)).toBe(true);
        expect(isAnsweredAnswer(manualReview)).toBe(true);
    });

    it('does not reopen a manual-review answer when resuming', () => {
        const answers = [finalPractice, finalScored('q1'), manualReview];

        expect(findFirstUnansweredIndex(QUESTIONS, answers)).toBe(3);
    });

    it('requires a real saved audio path before accepting manual review', () => {
        expect(
            isManualReviewAnswer({ ...manualReview, audio_storage_path: '' })
        ).toBe(false);
        expect(
            isManualReviewAnswer({
                ...manualReview,
                audio_storage_path: 'emergency/q2.webm',
            })
        ).toBe(false);
    });

    it('accepts a manual-review upload response so the candidate can continue', () => {
        expect(isAcceptedAnswerResponse(manualReview)).toBe(true);
        expect(
            isAcceptedAnswerResponse({
                ...manualReview,
                evaluation_status: 'no_speech',
                reason_code: 'no_speech',
            })
        ).toBe(false);
        expect(
            isAcceptedAnswerResponse({
                ...manualReview,
                evaluation_status: 'unavailable',
                reason_code: 'too_short',
            })
        ).toBe(false);
    });

    it('treats a submitted round whose evaluation is still processing as evaluating', () => {
        expect(isRound3Evaluating(null)).toBe(false);
        expect(isRound3Evaluating({ round_status: 'Under Review', details: {} })).toBe(false);
        expect(
            isRound3Evaluating({
                round_status: 'Under Review',
                completed_at: '2026-01-01T00:00:00Z',
                details: { evaluation_status: 'processing' },
            })
        ).toBe(true);
        expect(
            isRound3Evaluating({
                round_status: 'Under Review',
                details: { evaluation_status: 'received' },
            })
        ).toBe(true);
        expect(isRound3Evaluating({ details: { evaluating: true } })).toBe(true);
        expect(
            isRound3Evaluating({
                round_status: 'Under Review',
                details: { evaluation_status: 'completed' },
            })
        ).toBe(false);
    });

    it('keeps legacy server failures reviewable and candidate failures re-recordable', () => {
        expect(
            isManualReviewEvaluation({
                evaluation_status: 'unavailable',
                reason_code: 'stt_unavailable',
            })
        ).toBe(true);
        expect(
            isManualReviewEvaluation({
                evaluation_status: 'unavailable',
                reason_code: 'no_speech',
            })
        ).toBe(false);
    });

    it('rejects a server failure when the recording was not durably saved', () => {
        const unsaved = {
            evaluation_status: 'unavailable',
            reason_code: 'evaluator_unavailable',
            recording_saved: false,
        };
        expect(isManualReviewEvaluation(unsaved)).toBe(false);
        expect(
            isManualReviewEvaluation({ ...unsaved, evaluation_status: 'manual_review' })
        ).toBe(false);
        expect(isAcceptedAnswerResponse(unsaved)).toBe(false);
        expect(
            isManualReviewEvaluation({
                ...unsaved,
                recording_saved: true,
            })
        ).toBe(true);
        expect(
            isManualReviewEvaluation({
                evaluation_status: 'manual_review',
                recording_saved: true,
            })
        ).toBe(true);
        expect(isAcceptedAnswerResponse({ ...unsaved, recording_saved: true })).toBe(true);
    });

    it('rejects a null overall score even when the status is completed', () => {
        expect(
            isFinalAnswer({ ...finalScored('q1'), scores: { overall: null } })
        ).toBe(false);
    });
});

describe('answer upload retry helpers', () => {
    it('turns a closed attempt into a refresh instruction instead of a silent failure', () => {
        const message = describeAnswerUploadError({
            status: 409,
            message: 'This interview attempt has already been submitted.',
        });
        expect(message).toBe(
            'This interview session is no longer active. Refresh the page to start a new attempt.'
        );
    });

    it('keeps a retryable server error visible', () => {
        expect(
            describeAnswerUploadError({
                status: 503,
                message: 'Evaluator unavailable. Please retry.',
            })
        ).toBe('Evaluator unavailable. Please retry.');
    });

    it('always returns a visible message for unknown failures', () => {
        expect(describeAnswerUploadError(null)).toMatch(/could not save your answer/i);
        expect(describeAnswerUploadError({})).toMatch(/could not save your answer/i);
    });

    it('freezes the measured duration across upload retries', () => {
        const first = resolveRecordedDuration({
            frozen: null,
            startedAt: 1000,
            now: 41000,
            timerSeconds: 50,
        });
        expect(first).toBe(40);

        const retriedLater = resolveRecordedDuration({
            frozen: first,
            startedAt: 1000,
            now: 91000,
            timerSeconds: 0,
        });
        expect(retriedLater).toBe(40);
    });

    it('falls back to the countdown when no stop timestamp was captured', () => {
        expect(
            resolveRecordedDuration({
                frozen: null,
                startedAt: null,
                now: null,
                timerSeconds: 30,
            })
        ).toBe(60);
    });
});

describe('answer timeout reconciliation', () => {
    it('returns a practice answer the server saved after the browser timed out', async () => {
        const fetchAnswers = vi
            .fn()
            .mockResolvedValueOnce([])
            .mockResolvedValueOnce([finalPractice]);
        const wait = vi.fn(async () => {});

        const result = await reconcileAnswerAfterTimeout({
            fetchAnswers,
            attemptId: 'attempt-1',
            questionId: 'q0',
            attempts: 2,
            wait,
        });

        expect(result).toEqual(finalPractice);
        expect(fetchAnswers).toHaveBeenCalledTimes(2);
        expect(wait).toHaveBeenCalledTimes(1);
    });

    it('does not treat an unscored answer as saved', async () => {
        const fetchAnswers = vi.fn(async () => [
            {
                question_id: 'q2',
                evaluation_status: 'no_speech',
                scores: {},
                transcript: '',
            },
        ]);

        const result = await reconcileAnswerAfterTimeout({
            fetchAnswers,
            attemptId: 'attempt-1',
            questionId: 'q2',
            attempts: 1,
        });

        expect(result).toBeNull();
    });

    it('treats a saved manual-review answer as saved after a timeout', async () => {
        const fetchAnswers = vi.fn(async () => [manualReview]);

        const result = await reconcileAnswerAfterTimeout({
            fetchAnswers,
            attemptId: 'attempt-1',
            questionId: 'q2',
            attempts: 1,
        });

        expect(result).toEqual(manualReview);
    });

    it('returns null when every lookup fails and keeps retrying', async () => {
        const fetchAnswers = vi.fn(async () => {
            throw new Error('offline');
        });
        const wait = vi.fn(async () => {});

        const result = await reconcileAnswerAfterTimeout({
            fetchAnswers,
            attemptId: 'attempt-1',
            questionId: 'q1',
            attempts: 2,
            wait,
        });

        expect(result).toBeNull();
        expect(fetchAnswers).toHaveBeenCalledTimes(2);
        expect(wait).toHaveBeenCalledTimes(1);
    });

    it('does not wait after the final lookup', async () => {
        const fetchAnswers = vi.fn(async () => []);
        const wait = vi.fn(async () => {});

        await reconcileAnswerAfterTimeout({
            fetchAnswers,
            attemptId: 'attempt-1',
            questionId: 'q1',
            attempts: 2,
            wait,
        });

        expect(wait).toHaveBeenCalledTimes(1);
    });

    it('treats a processing answer with saved audio as answered on reload', () => {
        expect(
            isAnsweredAnswer({
                question_id: 'q2',
                evaluation_status: 'processing',
                audio_storage_path: 'attempt-1/audio/q2.mp4',
            })
        ).toBe(true);

        expect(
            isAnsweredAnswer({
                question_id: 'q2',
                evaluation_status: 'processing',
                audio_storage_path: 'emergency/q2.webm',
            })
        ).toBe(false);

        expect(
            isAnsweredAnswer({
                question_id: 'q2',
                evaluation_status: 'received',
                audio_storage_path: 'attempt-1/audio/q2.mp4',
            })
        ).toBe(true);
    });

    it('accepts queued ingest responses for scored answers but not for practice', () => {
        expect(
            isAcceptedAnswerResponse({
                evaluation_status: 'received',
                is_practice: false,
                recording_saved: true,
            })
        ).toBe(true);
        expect(
            isAcceptedAnswerResponse({
                evaluation_status: 'processing',
                is_practice: false,
                recording_saved: true,
            })
        ).toBe(true);
        expect(
            isAcceptedAnswerResponse({
                evaluation_status: 'received',
                is_practice: false,
                recording_saved: false,
            })
        ).toBe(false);
        expect(
            isAcceptedAnswerResponse({
                evaluation_status: 'received',
                is_practice: true,
                recording_saved: true,
            })
        ).toBe(false);
    });

    it('counts pending practice questions with durable audio as answered on reload', () => {
        expect(
            isAnsweredAnswer({
                question_id: 'q0',
                is_practice: true,
                evaluation_status: 'received',
                audio_storage_path: 'attempt-1/audio/q0.webm',
            })
        ).toBe(true);
        expect(
            isAnsweredAnswer({
                question_id: 'q0',
                is_practice: true,
                evaluation_status: 'received',
                audio_storage_path: '',
            })
        ).toBe(false);
    });

    it('gives a clear sign-in prompt when an answer upload fails with 401', () => {
        expect(describeAnswerUploadError({ status: 401, message: 'Unauthorized' })).toMatch(
            /session expired.*sign in again/i
        );
    });
});

describe('Round 3 practice classification and timer auto-advance guards', () => {
    it('does not misclassify a scored question containing the word practice in its prompt', () => {
        expect(
            isPracticeQuestion(
                {
                    id: 'q2_custom',
                    category: 'behavioral',
                    prompt: 'Describe the code review practices your team used.',
                    isPractice: false,
                },
                2
            )
        ).toBe(false);

        expect(isPracticeQuestion({ id: 'q0', category: 'practice', isPractice: true }, 0)).toBe(true);
        expect(isPracticeQuestion({ id: 'custom', category: 'intro' }, 0)).toBe(true);
        expect(isPracticeQuestion({ id: 'practice_1', category: 'intro' }, 2)).toBe(true);
    });

    it('fires timer auto-advance once per expired question and guards overlapping transitions', () => {
        expect(
            shouldAutoAdvanceOnTimer({
                step: 'interview',
                timerSeconds: 0,
                currentQuestionIndex: 2,
                lastTriggeredIndex: null,
                submittingAnswer: false,
                isTransitioning: false,
            })
        ).toBe(true);

        expect(
            shouldAutoAdvanceOnTimer({
                step: 'interview',
                timerSeconds: 0,
                currentQuestionIndex: 2,
                lastTriggeredIndex: 2,
                submittingAnswer: false,
                isTransitioning: false,
            })
        ).toBe(false);

        expect(
            shouldAutoAdvanceOnTimer({
                step: 'interview',
                timerSeconds: 0,
                currentQuestionIndex: 2,
                lastTriggeredIndex: null,
                submittingAnswer: true,
                isTransitioning: false,
            })
        ).toBe(false);

        expect(
            shouldAutoAdvanceOnTimer({
                step: 'interview',
                timerSeconds: 0,
                currentQuestionIndex: 2,
                lastTriggeredIndex: null,
                submittingAnswer: false,
                isTransitioning: true,
            })
        ).toBe(false);

        expect(
            shouldAutoAdvanceOnTimer({
                step: 'interview',
                timerSeconds: 1,
                currentQuestionIndex: 2,
                lastTriggeredIndex: null,
                submittingAnswer: false,
                isTransitioning: false,
            })
        ).toBe(false);

        expect(
            shouldAutoAdvanceOnTimer({
                step: 'precheck',
                timerSeconds: 0,
                currentQuestionIndex: 2,
                lastTriggeredIndex: null,
                submittingAnswer: false,
                isTransitioning: false,
            })
        ).toBe(false);
    });
});

describe('Round 3 practice verification outcomes', () => {
    it('passes an audible practice clip even though it is unscored', () => {
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'practice',
                audible: true,
                recording_saved: true,
            })
        ).toBe('passed');
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'completed',
                is_practice: true,
                audible: true,
            })
        ).toBe('passed');
    });

    it('distinguishes silence from a speech-provider outage', () => {
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'no_speech',
                reason_code: 'no_speech',
                audible: false,
            })
        ).toBe('no_speech');
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'practice',
                audible: false,
            })
        ).toBe('no_speech');
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'unavailable',
                reason_code: 'stt_unavailable',
                recording_saved: true,
            })
        ).toBe('unavailable');
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'processing',
                is_practice: true,
                recording_saved: true,
            })
        ).toBe('unavailable');
        expect(
            classifyPracticeEvaluation({
                evaluation_status: 'received',
                is_practice: true,
                recording_saved: true,
            })
        ).toBe('unavailable');
        expect(classifyPracticeEvaluation(null)).toBe('unavailable');
        expect(classifyPracticeEvaluation({})).toBe('unavailable');
    });
});

describe('automatic recording guards', () => {
    it('treats manual_scored answers as final and editable by HR', () => {
        const manuallyScored = {
            question_id: 'q2',
            evaluation_status: 'manual_scored',
            scores: { overall: 78 },
            transcript: '',
            audio_storage_path: 'att-1/q2.webm',
        };
        expect(isManualScoredAnswer(manuallyScored)).toBe(true);
        expect(isFinalAnswer(manuallyScored)).toBe(true);
        expect(canManualScoreAnswer(manuallyScored)).toBe(true);
        expect(canRescoreAnswer(manuallyScored)).toBe(false);

        expect(canManualScoreAnswer(finalScored('q1', 84))).toBe(false);
        expect(canManualScoreAnswer(finalPractice)).toBe(false);
        expect(canManualScoreAnswer(manualReview)).toBe(true);
    });

    it('records a fresh question but never overwrites an answered one', () => {
        const answered = new Set(['q0', 'q1']);
        expect(shouldAutoRecordQuestion(QUESTIONS[2], 2, answered)).toBe(true);
        expect(shouldAutoRecordQuestion(QUESTIONS[1], 1, answered)).toBe(false);
        expect(shouldAutoRecordQuestion({ id: 'q2' }, 2, ['q0'])).toBe(true);
        expect(shouldAutoRecordQuestion({ question_id: 'q1' }, 1, ['q1'])).toBe(false);
        expect(shouldAutoRecordQuestion(null, 0, answered)).toBe(false);
    });
});

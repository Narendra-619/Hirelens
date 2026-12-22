const ROUND3_DONE_STATUSES = new Set(['Completed', 'Under Review', 'Passed', 'Failed']);

export function isRound3Complete(round) {
    if (!round) return false;
    const statuses = [round.round_status, round.details?.round_status].map((value) =>
        String(value || '')
    );
    return Boolean(
        round.completed_at ||
        round.details?.completed_at ||
        statuses.some((status) => ROUND3_DONE_STATUSES.has(status))
    );
}

/**
 * True while the submitted attempt is locked but the background worker is
 * still evaluating queued answers. The round row may already carry
 * ``completed_at`` so this must be checked before completion UI.
 */
export function isRound3Evaluating(round) {
    if (!round) return false;
    const details = round.details || {};
    const status = String(
        details.evaluation_status ?? round.evaluation_status ?? ''
    )
        .trim()
        .toLowerCase();
    if (status === 'processing' || status === 'received') return true;
    return details.evaluating === true;
}

const SERVER_FAILURE_REASON_CODES = new Set([
    'stt_unavailable',
    'evaluator_unavailable',
    'ai_unavailable',
    'not_configured',
]);

function isDurableAudioPath(path) {
    const cleaned = String(path || '').trim();
    return Boolean(cleaned) && !cleaned.startsWith('emergency/') && !cleaned.startsWith('practice/');
}

function hasOverallScore(answer) {
    const raw = answer?.scores?.overall;
    if (raw === null || raw === undefined) return false;
    return Number.isFinite(Number(raw));
}

export function isFinalAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;

    const status = String(answer.evaluation_status || '').trim().toLowerCase();
    const isPractice = Boolean(
        answer.is_practice === true ||
        String(answer.question_category || '').toLowerCase() === 'practice' ||
        status === 'practice'
    );

    if (isPractice) {
        return status === 'practice' && answer.audible !== false;
    }

    const hasOverall = hasOverallScore(answer);
    if (status) {
        return (status === 'completed' || status === 'manual_scored') && hasOverall;
    }
    return hasOverall && Boolean(String(answer.transcript || '').trim());
}

export function isManualReviewEvaluation(evaluation) {
    if (!evaluation || typeof evaluation !== 'object') return false;
    // The upload response says whether the recording was actually persisted.
    // A server-side failure with no durable recording is not reviewable.
    if (evaluation.recording_saved === false) return false;

    const status = String(evaluation.evaluation_status || '')
        .trim()
        .toLowerCase();
    if (status === 'manual_review') return true;
    if (status !== 'unavailable') return false;

    const reason = String(evaluation.reason_code || '').trim().toLowerCase();
    return SERVER_FAILURE_REASON_CODES.has(reason);
}

export function isManualReviewAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    if (answer.is_practice === true) return false;
    if (String(answer.question_category || '').toLowerCase() === 'practice') {
        return false;
    }

    if (!isDurableAudioPath(answer.audio_storage_path)) return false;
    return isManualReviewEvaluation(answer);
}

/**
 * Classifies a practice (unscored microphone check) response so the UI can
 * tell silence apart from a speech-verification service outage. Silence is
 * re-recordable; a provider outage must not trigger an automatic re-record
 * loop or be presented as if the candidate stayed silent.
 */
export function classifyPracticeEvaluation(evaluation) {
    if (!evaluation || typeof evaluation !== 'object') return 'unavailable';

    const status = String(evaluation.evaluation_status || '').trim().toLowerCase();
    const reason = String(evaluation.reason_code || '').trim().toLowerCase();
    if (
        evaluation.audible !== false &&
        (status === 'practice' ||
            (evaluation.is_practice === true && status === 'completed'))
    ) {
        return 'passed';
    }
    if (
        status === 'unavailable' ||
        status === 'manual_review' ||
        status === 'processing' ||
        status === 'received' ||
        SERVER_FAILURE_REASON_CODES.has(reason)
    ) {
        return 'unavailable';
    }
    if (status === 'no_speech' || reason === 'no_speech' || evaluation.audible === false) {
        return 'no_speech';
    }
    return 'unavailable';
}

/**
 * Automatic recording must never start over a question that already has a
 * saved answer (for example when returning from a re-record detour or
 * resuming). Capture and advance still work for answered questions.
 */
export function shouldAutoRecordQuestion(question, questionIndex = 0, answeredIds = null) {
    if (!question) return false;
    const id = String(question.id ?? question.question_id ?? `q${questionIndex}`);
    if (!id) return false;
    if (answeredIds instanceof Set) {
        return !answeredIds.has(id);
    }
    const answered = new Set(
        Array.isArray(answeredIds) ? answeredIds.map((value) => String(value)) : []
    );
    return !answered.has(id);
}

export function isProcessingAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    if (answer.is_practice === true) return false;
    if (String(answer.question_category || '').toLowerCase() === 'practice') {
        return false;
    }
    const status = String(answer.evaluation_status || '').trim().toLowerCase();
    if (status !== 'processing' && status !== 'received') return false;
    return isDurableAudioPath(answer.audio_storage_path);
}

function isPendingPracticeAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    const isPractice = Boolean(
        answer.is_practice === true ||
        String(answer.question_category || '').toLowerCase() === 'practice'
    );
    if (!isPractice) return false;
    const status = String(answer.evaluation_status || '').trim().toLowerCase();
    if (!['received', 'processing', 'unavailable'].includes(status)) return false;
    return isDurableAudioPath(answer.audio_storage_path);
}

function isSavedNoSpeechScoredAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    if (answer.is_practice === true) return false;
    if (String(answer.question_category || '').toLowerCase() === 'practice') {
        return false;
    }
    const status = String(answer.evaluation_status || '').trim().toLowerCase();
    const reason = String(answer.reason_code || '').trim().toLowerCase();
    if (status !== 'no_speech' && reason !== 'no_speech') return false;
    return isDurableAudioPath(answer.audio_storage_path);
}

export function isAnsweredAnswer(answer) {
    return (
        isFinalAnswer(answer) ||
        isManualReviewAnswer(answer) ||
        isProcessingAnswer(answer) ||
        isPendingPracticeAnswer(answer) ||
        isSavedNoSpeechScoredAnswer(answer)
    );
}

export function isAcceptedAnswerResponse(evaluation) {
    if (!evaluation || typeof evaluation !== 'object') return false;
    // The upload response says whether the recording was actually persisted.
    // A server-side failure with no durable recording is not reviewable.
    if (evaluation.recording_saved === false) return false;
    if (isManualReviewEvaluation(evaluation)) return true;

    const status = String(evaluation.evaluation_status || '')
        .trim()
        .toLowerCase();
    if (status === 'received' || status === 'processing') {
        // The answer clip is durably queued for the background worker.
        return evaluation.is_practice !== true;
    }
    return status === 'completed' && hasOverallScore(evaluation);
}

export function isManualScoredAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    const status = String(answer.evaluation_status || '').trim().toLowerCase();
    return status === 'manual_scored' && hasOverallScore(answer);
}

export function canManualScoreAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    if (answer.is_practice === true) return false;
    if (String(answer.question_category || '').toLowerCase() === 'practice') {
        return false;
    }
    if (isManualScoredAnswer(answer)) return true;
    return !isFinalAnswer(answer);
}

export function canRescoreAnswer(answer) {
    if (!answer || typeof answer !== 'object') return false;
    if (answer.is_practice === true) return false;
    if (String(answer.question_category || '').toLowerCase() === 'practice') {
        return false;
    }
    if (isFinalAnswer(answer)) return false;

    const hasReviewableAudio = isDurableAudioPath(answer.audio_storage_path);
    const hasTranscript = Boolean(String(answer.transcript || '').trim());
    return hasReviewableAudio || hasTranscript;
}

export function findFirstUnansweredIndex(questions, answers) {
    const answered = new Set(
        (Array.isArray(answers) ? answers : [])
            .filter(isAnsweredAnswer)
            .map((answer) => String(answer.question_id))
    );

    const firstUnanswered = questions.findIndex(
        (question) => !answered.has(String(question.id))
    );
    if (firstUnanswered === -1) {
        return Math.max(0, questions.length - 1);
    }
    return firstUnanswered;
}

function normalizeQuestion(question, index) {
    return {
        id: question?.id || `q${index}`,
        prompt: question?.prompt || '',
        isPractice:
            question?.category === 'practice' || question?.is_practice === true,
        category: question?.category || 'behavioral',
    };
}

export function describeAnswerUploadError(error) {
    if (error?.status === 401) {
        return 'Your sign-in session expired. Please sign in again and refresh this page to continue.';
    }
    const message = String(error?.message || '');
    const sessionClosed =
        error?.status === 409 ||
        /already been submitted|no longer active|session is no longer/i.test(message);
    if (sessionClosed) {
        return 'This interview session is no longer active. Refresh the page to start a new attempt.';
    }
    return (
        message ||
        'Could not save your answer. Please check your connection and try again.'
    );
}

const waitForRetry = (delayMs) =>
    new Promise((resolve) => {
        setTimeout(resolve, delayMs);
    });

/**
 * Reconciles a timed-out answer POST with the server's stored answers.
 *
 * The server can finish saving an answer after the browser has already
 * aborted the request. Returning the stored final answer lets the UI advance
 * instead of asking the candidate to record the same answer again.
 */
export async function reconcileAnswerAfterTimeout({
    fetchAnswers,
    attemptId,
    questionId,
    attempts = 3,
    delayMs = 2000,
    wait = waitForRetry,
} = {}) {
    if (typeof fetchAnswers !== 'function' || !attemptId || !questionId) {
        return null;
    }

    const maxAttempts = Math.max(1, Number(attempts) || 1);
    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
        try {
            const answers = await fetchAnswers(attemptId);
            const match = (Array.isArray(answers) ? answers : []).find(
                (answer) => String(answer?.question_id) === String(questionId)
            );
            if (match && isAnsweredAnswer(match)) {
                return match;
            }
        } catch {
            // Keep the original upload error visible; a failed status check
            // must not replace it with a second, less useful message.
        }

        if (attempt < maxAttempts - 1) {
            await wait(delayMs);
        }
    }
    return null;
}

export function resolveRecordedDuration({ frozen, startedAt, now, timerSeconds }) {
    if (Number.isFinite(frozen)) return frozen;
    if (Number.isFinite(startedAt) && startedAt > 0 && Number.isFinite(now)) {
        return Math.max(1, Math.round((now - startedAt) / 1000));
    }
    const remaining = Number.isFinite(timerSeconds) ? timerSeconds : 0;
    return Math.max(5, 90 - remaining);
}

/**
 * Determines whether a Round 3 prompt is an unscored practice question
 * using structured metadata rather than substring matching on prompt wording.
 */
export function isPracticeQuestion(question, questionIndex) {
    if (question?.isPractice === true || question?.is_practice === true) {
        return true;
    }
    if (String(question?.category || '').trim().toLowerCase() === 'practice') {
        return true;
    }
    const qId = String(question?.id || '');
    return questionIndex === 0 || qId === 'q0' || qId === 'practice_1';
}

/**
 * Guards automatic advancement on timer expiry so it fires at most once per
 * active question countdown and never overlaps an in-flight submission.
 */
export function shouldAutoAdvanceOnTimer({
    step,
    timerSeconds,
    currentQuestionIndex,
    lastTriggeredIndex,
    submittingAnswer,
    isTransitioning,
}) {
    if (step !== 'interview') return false;
    if (timerSeconds !== 0) return false;
    if (submittingAnswer || isTransitioning) return false;
    return lastTriggeredIndex !== currentQuestionIndex;
}

export async function loadRound3Interview({
    applicationId,
    fetchApplicationDetail,
    startAttempt,
    fetchQuestions,
    fetchAnswers,
}) {
    const detail = await fetchApplicationDetail(applicationId);
    const rounds = detail?.rounds || detail?.application?.rounds || [];
    const round3 = rounds.find((round) => Number(round.round_number) === 3);
    const application = detail?.application || null;

    if (isRound3Complete(round3)) {
        return { completed: true, application };
    }

    // /start is the single source of truth for the active attempt. It resumes
    // an in-progress row, creates a new row after a reconduct, and refuses a
    // disqualified round. Never reuse a stale attempt from applicationDetail.
    const attempt = await startAttempt(applicationId);
    if (attempt?.status === 'completed') {
        return { completed: true, application };
    }
    if (!attempt?.id) {
        throw new Error(
            'Could not start your interview session. Please refresh the page or return to your dashboard.'
        );
    }

    const roleId =
        detail?.application?.job_role_id || detail?.application?.role_id || null;
    const rawQuestions = await fetchQuestions(roleId, applicationId);
    if (!Array.isArray(rawQuestions) || rawQuestions.length === 0) {
        throw new Error(
            'Could not load the interview questions. Please refresh the page and try again.'
        );
    }
    const questions = rawQuestions.map(normalizeQuestion);

    const rawAnswers = await fetchAnswers(attempt.id);
    if (!Array.isArray(rawAnswers)) {
        throw new Error(
            'Could not load your saved interview answers. Please refresh the page and try again.'
        );
    }

    return {
        completed: false,
        application,
        attemptId: attempt.id,
        reconductedAt: round3?.details?.reconducted_at || null,
        questions,
        answers: rawAnswers,
        answeredQuestionIds: rawAnswers
            .filter(isAnsweredAnswer)
            .map((answer) => String(answer.question_id)),
        currentIndex: findFirstUnansweredIndex(questions, rawAnswers),
    };
}

function parseFiniteRoundedScore(raw) {
    if (raw === null || raw === undefined || raw === '' || typeof raw === 'boolean') {
        return null;
    }
    const num = Number(raw);
    return Number.isFinite(num) ? Math.round(num) : null;
}

/**
 * Formats per-answer Round 3 dimensions without fabricating defaults (R3-09).
 */
export function formatRound3AnswerScores(scores) {
    const src = scores && typeof scores === 'object' ? scores : {};
    const overall = parseFiniteRoundedScore(src.overall);
    const relevance = parseFiniteRoundedScore(src.relevance);
    const clarity = parseFiniteRoundedScore(src.clarity);
    const behavioral = parseFiniteRoundedScore(src.behavioral);
    return {
        overall,
        relevance,
        clarity,
        behavioral,
        overallLabel: overall !== null ? `AI Score: ${overall}/100` : 'Pending',
    };
}

/**
 * Formats Round 3 overall score without masking missing scores as 0% (R3-09).
 */
export function formatRound3OverallScore(score) {
    if (score === null || score === undefined || score === '' || typeof score === 'boolean') {
        return 'Pending';
    }
    const num = Number(score);
    return Number.isFinite(num) ? `${num}%` : 'Pending';
}

/**
 * Keeps MediaRecorder pause/resume synchronized with mic-warning / device-loss pauses (R3-06).
 */
export function syncMediaRecorderPause(recorder, shouldPause) {
    if (!recorder || typeof recorder !== 'object') return;
    try {
        if (shouldPause && recorder.state === 'recording' && typeof recorder.pause === 'function') {
            recorder.pause();
        } else if (!shouldPause && recorder.state === 'paused' && typeof recorder.resume === 'function') {
            recorder.resume();
        }
    } catch {
        // Ignore browser-specific pause/resume errors on inactive recorders.
    }
}

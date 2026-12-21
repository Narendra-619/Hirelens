/**
 * Tracks background answer uploads for the Round 3 interview.
 *
 * Scored questions advance as soon as the clip is captured; the upload and AI
 * evaluation finish while the candidate answers the next question. These pure
 * helpers keep the UI state deterministic and make the queue testable without
 * a browser.
 */

export const UPLOAD_PENDING = 'pending';
export const UPLOAD_SAVED = 'saved';
export const UPLOAD_FAILED = 'failed';

function withEntry(states, questionId, entry) {
    return {
        ...(states || {}),
        [String(questionId)]: entry,
    };
}

export function markUploadPending(states, questionId) {
    return withEntry(states, questionId, { status: UPLOAD_PENDING });
}

export function markUploadSaved(states, questionId) {
    return withEntry(states, questionId, { status: UPLOAD_SAVED });
}

export function markUploadFailed(states, questionId, error, options = {}) {
    return withEntry(states, questionId, {
        status: UPLOAD_FAILED,
        error: String(error?.message || error || 'Upload failed'),
        // A silent clip must be recorded again; a network/server failure can
        // safely re-send the same captured clip.
        needsRerecord: Boolean(options?.needsRerecord),
        durable: Boolean(options?.durable),
    });
}

export function summarizeUploads(states) {
    const entries = Object.values(states || {});
    return {
        pending: entries.filter((entry) => entry?.status === UPLOAD_PENDING).length,
        saved: entries.filter((entry) => entry?.status === UPLOAD_SAVED).length,
        failed: entries.filter((entry) => entry?.status === UPLOAD_FAILED).length,
        total: entries.length,
    };
}

export function formatUploadStatus(states) {
    const entries = Object.values(states || {});
    const failedEntries = entries.filter((entry) => entry?.status === UPLOAD_FAILED);
    const failed = failedEntries.length;
    const pending = entries.filter((entry) => entry?.status === UPLOAD_PENDING).length;
    if (failed > 0) {
        const allDurable = failedEntries.every((entry) => Boolean(entry?.durable));
        if (allDurable) {
            return `${failed} answer${failed === 1 ? '' : 's'} had no speech detected`;
        }
        return `${failed} answer${failed === 1 ? '' : 's'} not saved`;
    }
    if (pending > 0) {
        return `Saving answers… (${pending} pending)`;
    }
    return '';
}

export function formatQuestionSavingChip(states, questions = []) {
    const { pending, failed } = summarizeUploads(states);
    if (failed > 0 || pending === 0) {
        return formatUploadStatus(states);
    }
    const pendingIds = pendingUploadIds(states);
    const labels = pendingIds.map((qId) => {
        const idx = Array.isArray(questions)
            ? questions.findIndex((q) => String(q?.id) === String(qId))
            : -1;
        return idx > 0 ? `Q${idx}` : String(qId).toUpperCase();
    });
    if (labels.length === 1) {
        return `Saving ${labels[0]}…`;
    }
    return `Saving ${labels.join(', ')}…`;
}

export function formatFinalSavingProgress(states, totalScored = 0) {
    const { pending, saved, failed } = summarizeUploads(states);
    const total = Math.max(Number(totalScored) || 0, saved + pending + failed);
    if (total <= 0) {
        return 'Saving answers…';
    }
    const doneCount = Math.min(total, saved);
    return `Saving answers… ${doneCount} of ${total}`;
}

export function failedUploadIds(states) {
    return Object.entries(states || {})
        .filter(([, entry]) => entry?.status === UPLOAD_FAILED)
        .map(([questionId]) => questionId);
}

export function pendingUploadIds(states) {
    return Object.entries(states || {})
        .filter(([, entry]) => entry?.status === UPLOAD_PENDING)
        .map(([questionId]) => questionId);
}

export function shouldWarnBeforeUnload({ states, submitting, hasQueuedCaptures = false } = {}) {
    return Boolean(submitting) || hasQueuedCaptures || summarizeUploads(states).pending > 0;
}

// The practice microphone check is bounded on the client as well as the server
// so a stalled speech provider can never trap the candidate on question 0.
export const PRACTICE_CHECK_WAIT_MS = 10000;
export const UPLOAD_RETRY_BASE_MS = 1000;
export const UPLOAD_RETRY_MAX_MS = 30000;

export function uploadRetryDelayMs(failedAttempts = 0) {
    const safeAttempts = Math.max(0, Math.floor(Number(failedAttempts) || 0));
    const exponent = Math.min(safeAttempts, 5);
    return Math.min(UPLOAD_RETRY_MAX_MS, UPLOAD_RETRY_BASE_MS * 2 ** exponent);
}

export function isRetryableUploadError(error) {
    if (!error) return true;
    const status = Number(error.status);
    if (!Number.isFinite(status)) return true;
    if (status === 0 || status === 408 || status === 425 || status === 429) return true;
    return status >= 500;
}

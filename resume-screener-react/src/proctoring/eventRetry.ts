/**
 * Decides what to do with a failed proctoring event batch.
 *
 * A 4xx is not automatically terminal. The backend now returns 503 when it
 * cannot verify the attempt, so a transient lookup failure must keep the
 * buffered events. On 404, the client checks the authoritative attempt status
 * first and only stops when the attempt is genuinely terminal (or confirmed
 * missing on a second check).
 */
export type ProctoringFailureAction = 'retry' | 'refresh' | 'terminal';

export const MAX_PROCTOR_BUFFER_SIZE = 200;

const TERMINAL_ATTEMPT_STATUSES = new Set([
    'completed',
    'abandoned',
    'disqualified',
]);

export function classifyProctoringFailure(
    status: number,
    confirmedNotFoundCount = 0,
    attemptStatus?: string | null
): ProctoringFailureAction {
    if (status === 401) {
        return 'refresh';
    }
    if (status === 403 || status === 409) {
        return 'terminal';
    }
    if (status === 404) {
        const normalized = String(attemptStatus || '').trim().toLowerCase();
        if (normalized === 'in_progress') {
            return 'retry';
        }
        if (TERMINAL_ATTEMPT_STATUSES.has(normalized)) {
            return 'terminal';
        }
        return confirmedNotFoundCount >= 1 ? 'terminal' : 'retry';
    }
    return 'retry';
}

export function capProctoringBuffer<T extends { kind?: string }>(
    events: T[],
    maxSize = MAX_PROCTOR_BUFFER_SIZE
): { events: T[]; droppedCount: number } {
    if (!Array.isArray(events) || maxSize <= 0) {
        return { events: [], droppedCount: Array.isArray(events) ? events.length : 0 };
    }
    if (events.length <= maxSize) {
        return { events: [...events], droppedCount: 0 };
    }

    // Drop oldest routine interval/system telemetry first so confirmed
    // behavioral violations survive a prolonged outage.
    const next = [...events];
    let toDrop = next.length - maxSize;
    for (let i = 0; i < next.length && toDrop > 0; ) {
        const kind = String(next[i]?.kind || '').toLowerCase();
        if (kind === 'interval' || kind === 'system') {
            next.splice(i, 1);
            toDrop -= 1;
        } else {
            i += 1;
        }
    }

    if (next.length > maxSize) {
        next.splice(0, next.length - maxSize);
    }

    return {
        events: next,
        droppedCount: events.length - next.length,
    };
}

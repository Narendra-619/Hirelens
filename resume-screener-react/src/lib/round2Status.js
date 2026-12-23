/**
 * Derives the Round 2 card state for candidate dashboard and application views.
 *
 * The "Start Round 2 assessment" action must stay hidden until all questions
 * have passed backend quality/sandbox gates (`generation_status === 'ready'`
 * and `is_ready !== false`).
 */
export function getRound2CardState(round2, { isCompleted = false, now = new Date() } = {}) {
    const details = round2?.details || {};
    const genStatus = String(details.generation_status || '')
        .trim()
        .toLowerCase();

    const expiresAt = details.expires_at ? new Date(details.expires_at) : null;
    const isExpired = Boolean(
        !isCompleted &&
        (round2?.is_expired ||
            (expiresAt && !Number.isNaN(expiresAt.getTime()) && expiresAt < now))
    );

    const isRunnerUnavailable = !isCompleted && genStatus === 'runner_unavailable';
    const isGenerationFailed = !isCompleted && genStatus === 'generation_failed';
    const isReady = Boolean(
        !isCompleted &&
        !isExpired &&
        !isRunnerUnavailable &&
        !isGenerationFailed &&
        (details.is_ready === true ||
            (genStatus === 'ready' && details.is_ready !== false))
    );
    const isGenerating = Boolean(
        !isCompleted &&
        !isExpired &&
        !isRunnerUnavailable &&
        !isGenerationFailed &&
        !isReady
    );

    return {
        isExpired,
        isRunnerUnavailable,
        isGenerationFailed,
        isReady,
        isGenerating,
    };
}

/**
 * Anchors Round 2 countdown deadline to server-provided remaining_seconds so
 * client OS clock skew cannot expire the assessment early (R2-08).
 */
export function computeClientDeadlineMs(data, nowMs = Date.now()) {
    if (!data?.is_started) return null;
    const remaining = Number(data?.remaining_seconds);
    if (Number.isFinite(remaining)) {
        return nowMs + Math.max(0, remaining) * 1000;
    }
    if (data?.assessment_expires_at) {
        const parsed = new Date(data.assessment_expires_at).getTime();
        if (!Number.isNaN(parsed)) return parsed;
    }
    return null;
}

/**
 * Attempt-scoped localStorage key so tab-switch strikes persist across tabs
 * without bleeding across reconducts (R2-08).
 */
export function tabStrikesStorageKey(applicationId, startedAt = '') {
    const cleanId = String(applicationId || '').trim();
    const cleanStart = String(startedAt || '').trim();
    return cleanStart
        ? `hirelens_r2_tabs_${cleanId}_${cleanStart}`
        : `hirelens_r2_tabs_${cleanId}`;
}

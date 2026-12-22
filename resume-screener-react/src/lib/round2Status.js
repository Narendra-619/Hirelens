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

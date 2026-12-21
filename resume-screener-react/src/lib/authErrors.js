/**
 * Formats Supabase / API authentication errors so transient network failures
 * or paused Supabase projects show actionable guidance instead of raw
 * browser "Failed to fetch" messages.
 */
export function describeAuthError(error, fallback = 'Authentication request failed.') {
    const raw = typeof error === 'string' ? error : error?.message || '';
    const message = String(raw).trim();
    const errorName = String(error?.name || '').trim();
    const status = Number(error?.status);

    const isTransportFailure =
        errorName === 'AuthRetryableFetchError' ||
        status === 503 ||
        status === 502 ||
        status === 504 ||
        /^(failed to fetch|load failed|networkerror|the internet connection appears to be offline)/i.test(
            message
        ) ||
        /network\s*request\s*failed|cors|service unavailable/i.test(message);

    if (isTransportFailure) {
        return 'Unable to reach the authentication service. If your Supabase project is paused or restarting, restore it in the Supabase Dashboard and try again.';
    }

    return message || fallback;
}

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const getSessionMock = vi.fn();
const refreshSessionMock = vi.fn();

vi.mock('../../lib/supabase', () => ({
    supabase: {
        auth: {
            getSession: (...args: any[]) => getSessionMock(...args),
            refreshSession: (...args: any[]) => refreshSessionMock(...args),
        },
    },
}));

import { uploadSnapshotBlob } from '../evidence/evidenceCapture';

describe('uploadSnapshotBlob', () => {
    const blob = new Blob(['jpeg-bytes'], { type: 'image/jpeg' });
    const originalFetch = globalThis.fetch;

    beforeEach(() => {
        getSessionMock.mockResolvedValue({
            data: { session: { access_token: 'tok-1' } },
        });
        refreshSessionMock.mockResolvedValue({
            data: { session: { access_token: 'tok-2' } },
        });
    });

    afterEach(() => {
        globalThis.fetch = originalFetch;
        vi.clearAllMocks();
    });

    it('retries transient 503 failures and reports success', async () => {
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce({ status: 503, ok: false })
            .mockResolvedValueOnce({
                status: 200,
                ok: true,
                json: async () => ({ storage_path: 'att-1/snapshots/snap.jpg' }),
            });
        globalThis.fetch = fetchMock as any;

        const onSuccess = vi.fn();
        const onError = vi.fn();

        const path = await uploadSnapshotBlob(blob, 'att-1', 'interval', 'http://api', {
            maxAttempts: 2,
            retryDelayMs: 0,
            onSuccess,
            onError,
        });

        expect(path).toBe('att-1/snapshots/snap.jpg');
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(onSuccess).toHaveBeenCalledTimes(1);
        expect(onError).not.toHaveBeenCalled();
    });

    it('refreshes the session and retries once on 401', async () => {
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce({ status: 401, ok: false })
            .mockResolvedValueOnce({
                status: 200,
                ok: true,
                json: async () => ({ storage_path: 'att-1/snapshots/refreshed.jpg' }),
            });
        globalThis.fetch = fetchMock as any;

        const path = await uploadSnapshotBlob(blob, 'att-1', 'FACE_MISSING', 'http://api', {
            maxAttempts: 2,
            retryDelayMs: 0,
        });

        expect(path).toBe('att-1/snapshots/refreshed.jpg');
        expect(refreshSessionMock).toHaveBeenCalledTimes(1);
        expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it('reports failure via onError instead of silently dropping after retries', async () => {
        const fetchMock = vi
            .fn()
            .mockRejectedValue(new Error('network down'));
        globalThis.fetch = fetchMock as any;

        const onError = vi.fn();
        const path = await uploadSnapshotBlob(blob, 'att-1', 'interval', 'http://api', {
            maxAttempts: 2,
            retryDelayMs: 0,
            onError,
        });

        expect(path).toBeNull();
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(onError).toHaveBeenCalledWith({
            status: undefined,
            error: 'network down',
            eventType: 'interval',
        });
    });

    it('does not retry terminal 403/409 responses and invokes onTerminal', async () => {
        const fetchMock = vi.fn().mockResolvedValue({ status: 409, ok: false });
        globalThis.fetch = fetchMock as any;

        const onTerminal = vi.fn();
        const onError = vi.fn();

        const path = await uploadSnapshotBlob(blob, 'att-1', 'interval', 'http://api', {
            maxAttempts: 3,
            retryDelayMs: 0,
            onTerminal,
            onError,
        });

        expect(path).toBeNull();
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(onTerminal).toHaveBeenCalledWith(409);
        expect(onError).toHaveBeenCalledTimes(1);
    });
});

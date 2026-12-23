import { describe, expect, it } from 'vitest';
import {
    computeClientDeadlineMs,
    getRound2CardState,
    tabStrikesStorageKey,
} from '../round2Status';

describe('getRound2CardState', () => {
    it('shows ready only when generation_status is ready and questions exist', () => {
        expect(
            getRound2CardState({
                round_number: 2,
                details: { generation_status: 'ready', is_ready: true },
            }).isReady
        ).toBe(true);

        expect(
            getRound2CardState({
                round_number: 2,
                details: { generation_status: 'ready', is_ready: false },
            })
        ).toMatchObject({
            isReady: false,
            isGenerating: true,
        });
    });

    it('keeps the start button hidden while queued, generating, or failed', () => {
        for (const generation_status of ['queued', 'generating', 'not_started', '']) {
            const state = getRound2CardState({
                round_number: 2,
                details: { generation_status },
            });
            expect(state.isReady).toBe(false);
            expect(state.isGenerating).toBe(true);
        }

        const failed = getRound2CardState({
            round_number: 2,
            details: { generation_status: 'generation_failed' },
        });
        expect(failed.isReady).toBe(false);
        expect(failed.isGenerationFailed).toBe(true);
    });

    it('reports expired or runner_unavailable without enabling start', () => {
        const expired = getRound2CardState(
            {
                round_number: 2,
                details: {
                    generation_status: 'ready',
                    is_ready: true,
                    expires_at: '2026-01-01T00:00:00.000Z',
                },
            },
            { now: new Date('2026-01-02T00:00:00.000Z') }
        );
        expect(expired.isExpired).toBe(true);
        expect(expired.isReady).toBe(false);

        const runnerDown = getRound2CardState({
            round_number: 2,
            details: { generation_status: 'runner_unavailable' },
        });
        expect(runnerDown.isRunnerUnavailable).toBe(true);
        expect(runnerDown.isReady).toBe(false);
    });
});

describe('Round 2 clock skew & cross-tab strike persistence helpers (R2-08)', () => {
    it('anchors client deadline to remaining_seconds rather than skewed local OS clock', () => {
        // Server created deadline 60m from true UTC 12:00:00Z (= 13:00:00Z), but client OS clock is skewed +1h (13:05:00Z)
        const skewedNowMs = Date.parse('2026-12-22T13:05:00.000Z');
        const deadlineMs = computeClientDeadlineMs(
            {
                is_started: true,
                assessment_expires_at: '2026-12-22T13:00:00.000Z',
                remaining_seconds: 3500,
            },
            skewedNowMs
        );
        expect(deadlineMs).toBe(skewedNowMs + 3500 * 1000);
    });

    it('builds an attempt-scoped localStorage key so tab strikes persist across tabs without leaking across reconducts', () => {
        const keyA = tabStrikesStorageKey('app-1', '2026-12-22T12:00:00Z');
        const keyB = tabStrikesStorageKey('app-1', '2026-12-22T12:00:00Z');
        const keyReconduct = tabStrikesStorageKey('app-1', '2026-12-22T14:00:00Z');
        expect(keyA).toBe(keyB);
        expect(keyA).not.toBe(keyReconduct);
    });
});

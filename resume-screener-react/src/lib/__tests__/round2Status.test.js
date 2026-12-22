import { describe, expect, it } from 'vitest';
import { getRound2CardState } from '../round2Status';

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

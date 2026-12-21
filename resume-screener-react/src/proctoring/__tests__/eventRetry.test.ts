import { describe, expect, it } from 'vitest';

import {
    capProctoringBuffer,
    classifyProctoringFailure,
} from '../eventRetry';

describe('proctoring event retry policy', () => {
    it('keeps buffered events on a transient 503', () => {
        expect(classifyProctoringFailure(503)).toBe('retry');
    });

    it('refreshes the session and retries on 401', () => {
        expect(classifyProctoringFailure(401)).toBe('refresh');
    });

    it('treats a completed or forbidden attempt as terminal', () => {
        expect(classifyProctoringFailure(409)).toBe('terminal');
        expect(classifyProctoringFailure(403)).toBe('terminal');
    });

    it('only treats 404 as terminal after it is confirmed or attempt is terminal', () => {
        expect(classifyProctoringFailure(404, 0)).toBe('retry');
        expect(classifyProctoringFailure(404, 1)).toBe('terminal');
        expect(classifyProctoringFailure(404, 3, 'in_progress')).toBe('retry');
        expect(classifyProctoringFailure(404, 0, 'completed')).toBe('terminal');
        expect(classifyProctoringFailure(404, 0, 'disqualified')).toBe('terminal');
    });

    it('does not discard events on an unknown 4xx', () => {
        expect(classifyProctoringFailure(422)).toBe('retry');
        expect(classifyProctoringFailure(400)).toBe('retry');
        expect(classifyProctoringFailure(429)).toBe('retry');
    });

    it('caps the proctoring buffer by dropping oldest interval/system events first', () => {
        const events = [
            { kind: 'interval', id: 1 },
            { kind: 'violation', id: 2 },
            { kind: 'system', id: 3 },
            { kind: 'violation', id: 4 },
            { kind: 'violation', id: 5 },
        ];

        const capped = capProctoringBuffer(events, 3);
        expect(capped.droppedCount).toBe(2);
        expect(capped.events.map((e) => e.id)).toEqual([2, 4, 5]);
    });
});

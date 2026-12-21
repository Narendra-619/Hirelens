import { describe, expect, it } from 'vitest';
import { describeAuthError } from '../authErrors';

describe('describeAuthError', () => {
    it('turns browser fetch/CORS failures into actionable Supabase guidance', () => {
        expect(describeAuthError(new TypeError('Failed to fetch'), 'Could not sign in.')).toMatch(
            /Supabase project is paused or restarting/i
        );
        expect(
            describeAuthError({ name: 'AuthRetryableFetchError', message: 'Failed to fetch' })
        ).toMatch(/Supabase project is paused or restarting/i);
        expect(describeAuthError({ status: 503, message: 'Service Unavailable' })).toMatch(
            /Supabase project is paused or restarting/i
        );
    });

    it('preserves normal auth messages and falls back when empty', () => {
        expect(describeAuthError({ message: 'Invalid login credentials' }, 'Could not sign in.')).toBe(
            'Invalid login credentials'
        );
        expect(describeAuthError(null, 'Could not sign in.')).toBe('Could not sign in.');
    });
});

import { describe, it, expect } from 'vitest';
import { validateResumeFile } from '../lib/resumeUpload';

describe('resumeUpload client validation (R1-11)', () => {
    it('accepts valid PDF/DOCX/TXT files up to 10 MB', () => {
        expect(validateResumeFile({ name: 'cv.pdf', size: 1024 })).toEqual({ ok: true, error: '' });
        expect(validateResumeFile({ name: 'CV.DOCX', size: 10 * 1024 * 1024 })).toEqual({
            ok: true,
            error: '',
        });
        expect(validateResumeFile({ name: 'notes.txt', size: 512 })).toEqual({ ok: true, error: '' });
    });

    it('rejects unsupported extensions and files over 10 MB before upload', () => {
        const wrongType = validateResumeFile({ name: 'malware.exe', size: 1024 });
        expect(wrongType.ok).toBe(false);
        expect(wrongType.error).toMatch(/pdf|docx|txt/i);

        const oversized = validateResumeFile({ name: 'huge.pdf', size: 11 * 1024 * 1024 });
        expect(oversized.ok).toBe(false);
        expect(oversized.error).toMatch(/10\s*mb/i);

        const empty = validateResumeFile({ name: 'empty.pdf', size: 0 });
        expect(empty.ok).toBe(false);
    });
});

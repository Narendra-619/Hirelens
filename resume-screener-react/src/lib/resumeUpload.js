export const MAX_RESUME_BYTES = 10 * 1024 * 1024;
export const ALLOWED_RESUME_EXTENSIONS = ['.pdf', '.docx', '.txt'];

/**
 * Validate resume file size and extension on the client before upload (R1-11).
 * Returns `{ ok: boolean, error: string }`.
 */
export function validateResumeFile(file) {
    if (!file) {
        return { ok: false, error: 'Attach a resume file first.' };
    }
    const name = String(file.name || '').trim().toLowerCase();
    const hasAllowedExt = ALLOWED_RESUME_EXTENSIONS.some((ext) => name.endsWith(ext));
    if (!hasAllowedExt) {
        return {
            ok: false,
            error: 'Unsupported file type. Upload a PDF, DOCX, or TXT resume.',
        };
    }
    if (typeof file.size === 'number' && file.size <= 0) {
        return { ok: false, error: 'The selected resume file is empty.' };
    }
    if (typeof file.size === 'number' && file.size > MAX_RESUME_BYTES) {
        return {
            ok: false,
            error: 'Resume exceeds the 10 MB limit. Upload a smaller PDF, DOCX, or TXT file.',
        };
    }
    return { ok: true, error: '' };
}

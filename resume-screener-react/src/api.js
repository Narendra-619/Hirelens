import { supabase } from './lib/supabase';
import { API_URL } from './lib/apiUrl';

export class ApiError extends Error {
    constructor(message, status) {
        super(message);
        this.name = 'ApiError';
        this.status = status;
    }
}

export function audioFileExtension(audioBlob) {
    const mime = String(audioBlob?.type || '')
        .split(';')[0]
        .trim()
        .toLowerCase();
    if (mime === 'audio/x-m4a' || mime === 'audio/m4a') return 'm4a';
    if (mime === 'audio/mp4' || mime === 'audio/mp4a-latm' || mime === 'audio/aac') return 'mp4';
    if (mime === 'audio/mpeg' || mime === 'audio/mp3') return 'mp3';
    if (mime === 'audio/wav' || mime === 'audio/x-wav' || mime === 'audio/wave') return 'wav';
    if (mime === 'audio/ogg' || mime === 'application/ogg') return 'ogg';
    return 'webm';
}

const withTimeout = (promise, timeoutMs, message) =>
    new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
            if (settled) return;
            settled = true;
            reject(new ApiError(message, 0));
        }, timeoutMs);
        Promise.resolve(promise).then(
            (value) => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                resolve(value);
            },
            (error) => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                reject(error);
            }
        );
    });

const executeFetchWithTimeout = async (path, { method, headers, body, timeout }) => {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeout);
    try {
        return await fetch(`${API_URL}${path}`, {
            method,
            headers,
            body,
            signal: controller.signal,
        });
    } finally {
        clearTimeout(timeoutId);
    }
};

const request = async (path, { method = 'GET', body, headers = {}, timeout = 30000 } = {}) => {
    let sessionData;
    try {
        ({ data: sessionData } = await withTimeout(
            supabase.auth.getSession(),
            15000,
            'Could not verify your sign-in session. Please refresh the page and sign in again.'
        ));
    } catch (sessionErr) {
        if (sessionErr instanceof ApiError) throw sessionErr;
        throw new ApiError(
            'Could not verify your sign-in session. Please refresh the page and sign in again.',
            0
        );
    }
    const requestHeaders = { ...headers };
    if (sessionData?.session?.access_token) {
        requestHeaders.Authorization = `Bearer ${sessionData.session.access_token}`;
    }

    const isFormData = body instanceof FormData;
    if (body && !isFormData) {
        requestHeaders['Content-Type'] = 'application/json';
    }
    const serializedBody = isFormData ? body : body ? JSON.stringify(body) : undefined;

    let response;
    try {
        response = await executeFetchWithTimeout(path, {
            method,
            headers: requestHeaders,
            body: serializedBody,
            timeout,
        });

        // If an access token expired mid-interview, refresh once and replay.
        if (
            response.status === 401 &&
            !String(path).startsWith('/auth/') &&
            typeof supabase.auth?.refreshSession === 'function'
        ) {
            try {
                const { data: refreshed } = await withTimeout(
                    supabase.auth.refreshSession(),
                    15000,
                    'Could not refresh your sign-in session.'
                );
                const freshToken = refreshed?.session?.access_token;
                if (freshToken) {
                    const retryHeaders = {
                        ...requestHeaders,
                        Authorization: `Bearer ${freshToken}`,
                    };
                    response = await executeFetchWithTimeout(path, {
                        method,
                        headers: retryHeaders,
                        body: serializedBody,
                        timeout,
                    });
                }
            } catch {
                // Keep the original 401 response below.
            }
        }
    } catch (err) {
        if (err?.name === 'AbortError') {
            throw new ApiError('Request timed out. The server is taking longer than expected. Please try again.', 0);
        }
        const offline =
            typeof navigator !== 'undefined' && navigator.onLine === false;
        if (offline) {
            throw new ApiError(
                'You appear to be offline. Check your internet connection and try again.',
                0
            );
        }
        throw new ApiError(
            `Cannot reach the API at ${API_URL}. Make sure the backend server is running and its CORS settings allow this site.`,
            0
        );
    }

    const text = await response.text();
    let payload = null;
    if (text) {
        try {
            payload = JSON.parse(text);
        } catch {
            payload = { detail: text };
        }
    }

    if (!response.ok) {
        if (response.status === 401 && !String(path).startsWith('/auth/')) {
            throw new ApiError(
                'Your session has expired. Please sign in again to continue.',
                401
            );
        }
        const detail = payload?.detail;
        const message = Array.isArray(detail)
            ? detail.map((item) => item.msg || item.message).join(', ')
            : typeof detail === 'string'
              ? detail
              : detail?.message || detail?.code || 'Something went wrong. Please try again.';
        throw new ApiError(message, response.status);
    }

    return payload;
};

export const authMe = () => request('/auth/me');
export const sendAuthOtp = (email, fullName = '') =>
    request('/auth/send-otp', {
        method: 'POST',
        body: { email, full_name: fullName },
    });
export const verifyAuthOtp = (email, otp, password = '', fullName = '') =>
    request('/auth/verify-otp', {
        method: 'POST',
        body: { email, otp, password, full_name: fullName },
    });
export const fetchJobs = () => request('/jobs');
export const healthCheck = () => request('/health/ready');

export const myApplications = () => request('/applications/me');
export const applicationDetail = (id) => request(`/applications/${id}`);
export const applicationAnalysis = (id) => request(`/applications/${id}/analysis`);
export const applicationResumeUrl = (id) => request(`/applications/${id}/resume-url`);
export const withdrawApplication = (id) => request(`/applications/${id}/withdraw`, { method: 'POST' });
export const deleteApplication = (id) => request(`/applications/${id}`, { method: 'DELETE' });

export const fetchRound2Quiz = (id) => request(`/applications/${id}/round-2`);
export const fetchRound2QuizStatus = (id) => request(`/applications/${id}/round-2/status`);
export const startRound2Quiz = (id) =>
    request(`/applications/${id}/round-2/start`, { method: 'POST' });
export const submitRound2Quiz = (id, answers, proctoringLog = null, packageId = null) =>
    request(`/applications/${id}/round-2/submit`, {
        method: 'POST',
        body: { answers, proctoring_log: proctoringLog, package_id: packageId },
        // Scoring executes both coding submissions against hidden test cases.
        // A slow sandbox run must not surface as a client timeout.
        timeout: 180000,
    });
export const runRound2Code = (id, questionId, language, code, packageId = null) =>
    request(`/applications/${id}/round-2/run-code`, {
        method: 'POST',
        body: { question_id: questionId, language, code, package_id: packageId },
        timeout: 60000,
    });

export const submitApplication = (roleId, file) => {
    const formData = new FormData();
    formData.append('role_id', roleId);
    formData.append('file', file);
    return request('/applications', {
        method: 'POST',
        body: formData,
        timeout: 90000,
    });
};

const buildQuery = (params = {}) => {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
        if (value !== undefined && value !== null && value !== '') {
            query.set(key, value);
        }
    });
    const value = query.toString();
    return value ? `?${value}` : '';
};

export const recruiterApplications = (filters = {}) =>
    request(`/recruiter/applications${buildQuery(filters)}`);
export const recruiterDetail = (id) => request(`/recruiter/applications/${id}`);
export const updateApplicationStatus = (id, status, reason = null, stage = null) =>
    request(`/recruiter/applications/${id}/status`, {
        method: 'PATCH',
        body: { status, reason, stage },
    });
export const advanceCandidateToRound3 = (id, reason = null) =>
    request(`/recruiter/applications/${id}/advance-to-round-3`, {
        method: 'POST',
        body: { reason },
    });
export const extendCandidateOffer = (id, reason = null) =>
    request(`/recruiter/applications/${id}/extend-offer`, {
        method: 'POST',
        body: { reason },
    });
export const recordRound3Decision = (id, decision, reason = null, overrideReason = null) =>
    request(`/recruiter/applications/${id}/round3-decision`, {
        method: 'PATCH',
        body: { decision, reason, override_reason: overrideReason },
    });
export const inviteToFinalInterview = (id, payload) =>
    request(`/recruiter/applications/${id}/final-interview`, {
        method: 'POST',
        body: payload,
    });
export const fetchRejectionFeedbackPreview = (id) =>
    request(`/recruiter/applications/${id}/rejection-feedback-preview`);
export const rejectWithFeedback = (id, payload) =>
    request(`/recruiter/applications/${id}/reject-with-feedback`, {
        method: 'POST',
        body: payload,
    });
export const recruiterResumeUrl = (id) =>
    request(`/recruiter/applications/${id}/resume-url`);
export const addRecruiterNote = (id, note) =>
    request(`/recruiter/applications/${id}/notes`, {
        method: 'POST',
        body: { note },
    });
export const recruiterStats = () => request('/recruiter/stats');
export const recruiterComplaints = () => request('/recruiter/complaints');

export const adminStats = () => request('/admin/stats');
export const adminUsers = (page = 1, pageSize = 25) =>
    request(`/admin/users${buildQuery({ page, page_size: pageSize })}`);
export const createRecruiter = (payload) =>
    request('/admin/recruiters', { method: 'POST', body: payload });
export const updateAdminUser = (id, payload) =>
    request(`/admin/users/${id}`, { method: 'PATCH', body: payload });
export const adminPurgeApplication = (id) =>
    request(`/admin/applications/${id}`, { method: 'DELETE' });
export const adminPurgeApplicationsRange = (payload) =>
    request('/admin/applications/purge-range', { method: 'POST', body: payload });

// The audit panel and the snapshots modal request the same heavy report.
// Short-lived caching + in-flight dedupe keeps tab switches instant.
const proctoringCache = new Map();
const PROCTORING_CACHE_MS = 60000;

export const fetchAttemptProctoring = (attemptId) => {
    const cached = proctoringCache.get(attemptId);
    if (cached && Date.now() - cached.at < PROCTORING_CACHE_MS) {
        return cached.promise;
    }
    // Completed sessions list and sign dozens of snapshots server-side.
    const promise = request(`/round3/attempts/${attemptId}/proctoring`, { timeout: 120000 })
        .catch((err) => {
            proctoringCache.delete(attemptId);
            throw err;
        });
    proctoringCache.set(attemptId, { at: Date.now(), promise });
    return promise;
};

export const clearProctoringCache = (attemptId) => {
    if (attemptId) {
        proctoringCache.delete(attemptId);
    } else {
        proctoringCache.clear();
    }
};

export const startHRAttempt = (applicationId, payload = null) =>
    request(`/round3/applications/${applicationId}/start`, {
        method: 'POST',
        ...(payload ? { body: payload } : {}),
    });

export const fetchHRQuestions = (roleId = null, applicationId = null) => {
    const params = new URLSearchParams();
    if (roleId) params.append('role_id', roleId);
    if (applicationId) params.append('application_id', applicationId);
    const qs = params.toString();
    return request(qs ? `/round3/questions?${qs}` : '/round3/questions');
};

export const verifyAudioCalibration = (audioBlob, expectedSentence = '') => {
    const formData = new FormData();
    const ext = audioFileExtension(audioBlob);
    formData.append('audio_file', audioBlob, `calibration_sample.${ext}`);
    if (expectedSentence) {
        formData.append('expected_sentence', expectedSentence);
    }
    return request('/round3/verify-audio-calibration', {
        method: 'POST',
        body: formData,
        // Backend STT is bounded by round3_stt_timeout_seconds * attempts plus
        // upload overhead; leave enough headroom for a slow provider tail.
        timeout: 60000,
    });
};

export const submitHRAnswer = (
    attemptId,
    questionId,
    audioBlob,
    durationSec = 0,
    clientAnswerId = null
) => {
    const formData = new FormData();
    const ext = audioFileExtension(audioBlob);
    formData.append('audio', audioBlob, `answer_${questionId}.${ext}`);
    formData.append('question_id', questionId);
    if (durationSec) formData.append('duration_sec', String(durationSec));
    if (clientAnswerId) formData.append('client_answer_id', String(clientAnswerId));
    return request(`/round3/attempts/${attemptId}/answers`, {
        method: 'POST',
        body: formData,
        // The endpoint only stores the clip and returns 202; transcription and
        // AI evaluation run in the background worker. Keep headroom for slow
        // mobile uploads, but never hold the browser for the old 4 minute
        // synchronous evaluation budget.
        timeout: 60000,
    });
};

export const fetchAttemptAnswers = (attemptId) =>
    request(`/round3/attempts/${attemptId}/answers`);

export const submitProctoringEvents = (attemptId, events) =>
    request(`/round3/attempts/${attemptId}/events`, {
        method: 'POST',
        body: { events },
    });

export const submitHRAttempt = (attemptId, payload = {}) => {
    const body = payload.precheck_data ? payload : { precheck_data: payload };
    return request(`/round3/attempts/${attemptId}/submit`, {
        method: 'POST',
        body,
        timeout: 90000,
    });
};

export const fetchHRReport = (applicationId) =>
    // Same snapshot/audio signing cost as the proctoring report.
    request(`/round3/applications/${applicationId}/report`, { timeout: 120000 });

export const rescoreHRAnswer = (attemptId, questionId) =>
    // Re-running STT and the evaluator can take up to the answer budget.
    request(
        `/round3/attempts/${attemptId}/answers/${encodeURIComponent(questionId)}/rescore`,
        { method: 'POST', timeout: 120000 }
    );

export const manualScoreHRAnswer = (attemptId, questionId, { score, reason = '' }) =>
    request(
        `/round3/attempts/${attemptId}/answers/${encodeURIComponent(questionId)}/manual-score`,
        {
            method: 'POST',
            body: { score, reason },
        }
    );

export const reportApplicationIssue = (applicationId, payload) =>
    request(`/applications/${applicationId}/report-issue`, {
        method: 'POST',
        body: payload,
    });

export const reconductRound = (applicationId, payload) =>
    request(`/applications/${applicationId}/reconduct-round`, {
        method: 'POST',
        body: payload,
    });

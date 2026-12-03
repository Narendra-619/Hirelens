import { supabase } from './lib/supabase';
import { API_URL } from './lib/apiUrl';

export class ApiError extends Error {
    constructor(message, status) {
        super(message);
        this.name = 'ApiError';
        this.status = status;
    }
}

const request = async (path, { method = 'GET', body, headers = {}, timeout = 30000 } = {}) => {
    const { data } = await supabase.auth.getSession();
    const requestHeaders = { ...headers };
    if (data.session?.access_token) {
        requestHeaders.Authorization = `Bearer ${data.session.access_token}`;
    }

    const isFormData = body instanceof FormData;
    if (body && !isFormData) {
        requestHeaders['Content-Type'] = 'application/json';
    }

    let response;
    try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), timeout);
        response = await fetch(`${API_URL}${path}`, {
            method,
            headers: requestHeaders,
            body: isFormData ? body : body ? JSON.stringify(body) : undefined,
            signal: controller.signal,
        });
        clearTimeout(timeoutId);
    } catch (err) {
        if (err.name === 'AbortError') {
            throw new ApiError('Request timed out. The server is taking longer than expected. Please try again.', 0);
        }
        throw new ApiError('Cannot reach the API. Make sure the backend server is running on port 8000.', 0);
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

export const startHRAttempt = (applicationId) =>
    request(`/round3/applications/${applicationId}/start`, { method: 'POST' });

export const fetchHRQuestions = (roleId = null, applicationId = null) => {
    const params = new URLSearchParams();
    if (roleId) params.append('role_id', roleId);
    if (applicationId) params.append('application_id', applicationId);
    const qs = params.toString();
    return request(qs ? `/round3/questions?${qs}` : '/round3/questions');
};

export const verifyAudioCalibration = (audioBlob, expectedSentence = '') => {
    const formData = new FormData();
    const ext = audioBlob?.type?.includes('mp4') ? 'mp4' : 'webm';
    formData.append('audio_file', audioBlob, `calibration_sample.${ext}`);
    if (expectedSentence) {
        formData.append('expected_sentence', expectedSentence);
    }
    return request('/round3/verify-audio-calibration', {
        method: 'POST',
        body: formData,
        timeout: 30000,
    });
};

export const submitHRAnswer = (attemptId, questionId, audioBlob, durationSec = 0) => {
    const formData = new FormData();
    const ext = audioBlob?.type?.includes('mp4') ? 'mp4' : 'webm';
    formData.append('audio', audioBlob, `answer_${questionId}.${ext}`);
    formData.append('question_id', questionId);
    if (durationSec) formData.append('duration_sec', String(durationSec));
    return request(`/round3/attempts/${attemptId}/answers`, {
        method: 'POST',
        body: formData,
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

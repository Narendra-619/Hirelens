import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
    fetchRound2Quiz,
    reportApplicationIssue,
    runRound2Code,
    startRound2Quiz,
    submitRound2Quiz,
} from '../api';
import { useToast } from '../context/ToastContext';
import { ConfirmModal } from '../components/Modal';
import { Alert, ScoreCircle, Skeleton } from '../components/Shared';
import { useDocumentTitle } from '../lib/useDocumentTitle';
import { useProctoring } from '../proctoring';
import { CandidateProctorIndicator } from '../components/CandidateProctorIndicator';
import {
    computeClientDeadlineMs,
    tabStrikesStorageKey,
} from '../lib/round2Status';

const DEFAULT_TIME_SECONDS = 60 * 60;
const STATE_KEY_PREFIX = 'hirelens_round2_state_';
const TABS_KEY_PREFIX = 'hirelens_tab_switches_';

const CAMERA_ERROR_MAP = {
    NotAllowedError: {
        state: 'blocked',
        message:
            'Camera permission is blocked for this site. Click the camera icon in the address bar, set Camera to Allow, then reload the page.',
    },
    PermissionDeniedError: {
        state: 'blocked',
        message:
            'Camera permission is blocked for this site. Click the camera icon in the address bar, set Camera to Allow, then reload the page.',
    },
    SecurityError: {
        state: 'blocked',
        message:
            'The browser blocked camera access for this page. Open the assessment in a full browser tab on localhost or HTTPS.',
    },
    NotFoundError: {
        state: 'no-device',
        message:
            'No camera was found. Connect or enable a camera, then check Windows Settings > Privacy & security > Camera.',
    },
    DevicesNotFoundError: {
        state: 'no-device',
        message:
            'No camera was found. Connect or enable a camera, then check Windows Settings > Privacy & security > Camera.',
    },
    NotReadableError: {
        state: 'in-use',
        message:
            'The camera is in use by another app. Close Zoom, Teams, or any other camera app, then try again.',
    },
    TrackStartError: {
        state: 'in-use',
        message:
            'The camera is in use by another app. Close Zoom, Teams, or any other camera app, then try again.',
    },
    OverconstrainedError: {
        state: 'error',
        message: 'The camera does not support the requested video settings. Try again to use the default settings.',
    },
    AbortError: {
        state: 'error',
        message: 'The camera did not start. Please try again.',
    },
};

const describeCameraError = (err) =>
    CAMERA_ERROR_MAP[err?.name] || {
        state: 'error',
        message: err?.message || 'Could not start the camera. Please try again.',
    };

const readCameraPermission = async () => {
    try {
        if (!navigator.permissions?.query) return null;
        const status = await navigator.permissions.query({ name: 'camera' });
        return status.state;
    } catch {
        return null;
    }
};

const formatTimer = (seconds) => {
    const safe = Math.max(0, Number(seconds) || 0);
    const mins = Math.floor(safe / 60);
    const secs = safe % 60;
    return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
};

const readSavedState = (id) => {
    try {
        const raw = localStorage.getItem(`${STATE_KEY_PREFIX}${id}`);
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        return parsed && typeof parsed === 'object' ? parsed : null;
    } catch {
        return null;
    }
};

const buildCodingState = (questions) => {
    const state = {};
    (questions || []).forEach((question) => {
        if (question.type !== 'coding') return;
        const starter = question.starter_code || {};
        const language = starter.javascript !== undefined ? 'javascript' : (starter.python !== undefined ? 'python' : Object.keys(starter)[0] || 'javascript');
        state[question.id] = {
            code: starter[language] || '',
            language,
            languages: {
                javascript: starter.javascript || '',
                python: starter.python || '',
                java: starter.java || '',
                cpp: starter.cpp || '',
                c: starter.c || '',
            },
            tests_passed: 0,
            total_tests: 0,
        };
    });
    return state;
};

const isStarterCode = (question, language, code) => {
    const trimmed = String(code || '').trim();
    if (!trimmed) return true;
    const starter = String(question?.starter_code?.[language] || '').trim();
    return Boolean(starter) && trimmed === starter;
};

const pickCodingAnswer = (question, submission) => {
    if (!submission) return { code: '', language: 'javascript' };
    const languages = submission.languages || {};
    const currentLanguage = submission.language || 'javascript';
    const currentCode = submission.code ?? languages[currentLanguage] ?? '';

    if (!isStarterCode(question, currentLanguage, currentCode)) {
        return { code: currentCode, language: currentLanguage };
    }

    const preferred = submission.lastEditedLang;
    if (
        preferred &&
        languages[preferred] !== undefined &&
        !isStarterCode(question, preferred, languages[preferred])
    ) {
        return { code: languages[preferred], language: preferred };
    }

    const written = Object.entries(languages).find(
        ([language, code]) => !isStarterCode(question, language, code)
    );
    if (written) return { code: written[1], language: written[0] };

    return { code: currentCode || '', language: currentLanguage };
};

const formatTestCaseInput = (testCase, question) => {
    const input = testCase?.input;
    const params = question?.parameters;
    if (!Array.isArray(input) || !Array.isArray(params) || params.length !== input.length) {
        return JSON.stringify(input);
    }
    return input
        .map(
            (value, index) =>
                `${params[index]?.name || `arg${index + 1}`} = ${JSON.stringify(value)}`
        )
        .join(', ');
};

const hasWrittenCode = (question, submission) => {
    if (!submission) return false;
    const answer = pickCodingAnswer(question, submission);
    return Boolean(answer.code?.trim()) && !isStarterCode(question, answer.language, answer.code);
};

const beforeLineIsWhitespace = (value) => value.trim() === '';

/**
 * A plain textarea with the small ergonomics a timed code test needs:
 * auto-indent on Enter, block indent on Tab, and indent-aware Backspace.
 */
function CodeEditor({ value, onChange, disabled, onPaste }) {
    const handleKeyDown = (event) => {
        const textarea = event.currentTarget;
        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        const currentValue = textarea.value;

        if (event.key === 'Enter') {
            event.preventDefault();
            const lineStart = currentValue.lastIndexOf('\n', start - 1) + 1;
            const currentLine = currentValue.substring(lineStart, start);
            const indentMatch = currentLine.match(/^(\s*)/);
            let indent = indentMatch ? indentMatch[1] : '';
            const trimmed = currentLine.trimEnd();
            if (trimmed.endsWith(':') || trimmed.endsWith('{') || trimmed.endsWith('(')) {
                indent += '    ';
            }
            const insert = `\n${indent}`;
            onChange(currentValue.substring(0, start) + insert + currentValue.substring(end));
            setTimeout(() => {
                textarea.selectionStart = textarea.selectionEnd = start + insert.length;
            }, 0);
            return;
        }

        if (event.key === 'Tab') {
            event.preventDefault();

            if (start === end) {
                if (event.shiftKey) {
                    const lineStart = currentValue.lastIndexOf('\n', start - 1) + 1;
                    const lineEnd = currentValue.indexOf('\n', start);
                    const actualLineEnd = lineEnd === -1 ? currentValue.length : lineEnd;
                    const line = currentValue.substring(lineStart, actualLineEnd);
                    let removeCount = 0;
                    if (line.startsWith('    ')) removeCount = 4;
                    else if (line.startsWith('\t')) removeCount = 1;
                    else {
                        const spaces = line.match(/^ +/);
                        if (spaces) removeCount = Math.min(spaces[0].length, 4);
                    }
                    if (removeCount > 0) {
                        onChange(
                            currentValue.substring(0, lineStart) +
                                line.substring(removeCount) +
                                currentValue.substring(actualLineEnd)
                        );
                        setTimeout(() => {
                            const nextPosition = Math.max(lineStart, start - removeCount);
                            textarea.selectionStart = textarea.selectionEnd = nextPosition;
                        }, 0);
                    }
                } else {
                    onChange(currentValue.substring(0, start) + '    ' + currentValue.substring(end));
                    setTimeout(() => {
                        textarea.selectionStart = textarea.selectionEnd = start + 4;
                    }, 0);
                }
                return;
            }

            const lineStart = currentValue.lastIndexOf('\n', start - 1) + 1;
            const lineEnd = currentValue.indexOf('\n', end);
            const actualLineEnd = lineEnd === -1 ? currentValue.length : lineEnd;
            const lines = currentValue.substring(lineStart, actualLineEnd).split('\n');
            let firstLineDelta = 0;
            let totalDelta = 0;

            const modified = lines.map((line, index) => {
                if (event.shiftKey) {
                    let removeCount = 0;
                    if (line.startsWith('    ')) removeCount = 4;
                    else if (line.startsWith('\t')) removeCount = 1;
                    else {
                        const spaces = line.match(/^ +/);
                        if (spaces) removeCount = Math.min(spaces[0].length, 4);
                    }
                    if (index === 0) firstLineDelta = -removeCount;
                    totalDelta -= removeCount;
                    return line.substring(removeCount);
                }
                if (index === 0) firstLineDelta = 4;
                totalDelta += 4;
                return `    ${line}`;
            });

            onChange(
                currentValue.substring(0, lineStart) +
                    modified.join('\n') +
                    currentValue.substring(actualLineEnd)
            );
            setTimeout(() => {
                textarea.selectionStart = Math.max(lineStart, start + firstLineDelta);
                textarea.selectionEnd = Math.max(lineStart, end + totalDelta);
            }, 0);
            return;
        }

        if (event.key === 'Backspace' && start === end && start >= 4) {
            const preceding = currentValue.substring(start - 4, start);
            const lineStart = currentValue.lastIndexOf('\n', start - 1) + 1;
            const beforeCursor = currentValue.substring(lineStart, start);
            if (preceding === '    ' && beforeLineIsWhitespace(beforeCursor)) {
                event.preventDefault();
                onChange(currentValue.substring(0, start - 4) + currentValue.substring(end));
                setTimeout(() => {
                    textarea.selectionStart = textarea.selectionEnd = start - 4;
                }, 0);
            }
        }
    };

    return (
        <textarea
            value={value}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            onPaste={onPaste}
            disabled={disabled}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            className="min-h-[320px] w-full flex-1 resize-none border-0 bg-[#fbfaf7] p-4 font-mono text-[13px] leading-relaxed text-slate-900 outline-none lg:min-h-[420px]"
        />
    );
}

export default function TechnicalAssessmentPage() {
    useDocumentTitle('Technical assessment');
    const { id } = useParams();
    const navigate = useNavigate();
    const toast = useToast();
    const toastRef = useRef(toast);
    toastRef.current = toast;

    const [loading, setLoading] = useState(true);
    const [quizData, setQuizData] = useState(null);
    const [loadError, setLoadError] = useState('');
    const [starting, setStarting] = useState(false);
    const [startError, setStartError] = useState('');
    const [submitting, setSubmitting] = useState(false);
    const [submitError, setSubmitError] = useState('');
    const [serverExpired, setServerExpired] = useState(false);
    const [auditResult, setAuditResult] = useState(null);
    const [deadline, setDeadline] = useState(null);
    const [timeLeft, setTimeLeft] = useState(DEFAULT_TIME_SECONDS);
    const [hydrated, setHydrated] = useState(false);

    const [currentIndex, setCurrentIndex] = useState(0);
    const [mcqAnswers, setMcqAnswers] = useState({});
    const [codingSubmissions, setCodingSubmissions] = useState({});
    const [flagged, setFlagged] = useState({});
    const [selectedLanguage, setSelectedLanguage] = useState('javascript');
    const [activeTestCaseTab, setActiveTestCaseTab] = useState(0);
    const [testCaseResults, setTestCaseResults] = useState({});
    const [runningTests, setRunningTests] = useState({});

    const [precheckConsent, setPrecheckConsent] = useState(false);
    const [mediaStream, setMediaStream] = useState(null);
    const [permissionError, setPermissionError] = useState('');
    const [cameraState, setCameraState] = useState('idle');
    const [lightingQuality, setLightingQuality] = useState('Checking...');
    const cameraStreamRef = useRef(null);
    const cameraRequestIdRef = useRef(0);
    const mediaStreamRef = useRef(null);

    const phoneCountRef = useRef(0);
    const personCountRef = useRef(0);
    const faceMissingCountRef = useRef(0);
    const webcamEventsLogRef = useRef([]);
    const [latestAnomaly, setLatestAnomaly] = useState(null);
    const anomalyTimerRef = useRef(null);
    const [isPipCollapsed, setIsPipCollapsed] = useState(
        () => typeof window !== 'undefined' && window.innerWidth < 768
    );

    const readStoredTabStrikes = (appId, startedAt = '') => {
        const legacyKey = `${TABS_KEY_PREFIX}${appId}`;
        const scopedRaw = startedAt
            ? localStorage.getItem(tabStrikesStorageKey(appId, startedAt))
            : null;
        if (scopedRaw !== null) {
            const val = parseInt(scopedRaw, 10);
            return Number.isFinite(val) ? val : 0;
        }
        const unscopedPrefix = tabStrikesStorageKey(appId, '');
        let maxLocal = 0;
        try {
            for (let i = 0; i < localStorage.length; i += 1) {
                const k = localStorage.key(i);
                if (k && k.startsWith(unscopedPrefix)) {
                    const v = parseInt(localStorage.getItem(k) || '0', 10);
                    if (Number.isFinite(v) && v > maxLocal) maxLocal = v;
                }
            }
        } catch {
            /* storage unavailable */
        }
        const legacyVal = parseInt(sessionStorage.getItem(legacyKey) || '0', 10);
        return Math.max(maxLocal, Number.isFinite(legacyVal) ? legacyVal : 0);
    };

    const savedSwitches = readStoredTabStrikes(id);
    const [tabSwitches, setTabSwitches] = useState(Number.isFinite(savedSwitches) ? savedSwitches : 0);
    const [showTabWarningModal, setShowTabWarningModal] = useState(false);
    const tabSwitchesRef = useRef(Number.isFinite(savedSwitches) ? savedSwitches : 0);
    const pasteCountRef = useRef(0);
    const fullscreenExitsRef = useRef(0);
    const tabSwitchLogRef = useRef([]);
    const pasteLogRef = useRef([]);
    const lastSwitchTimeRef = useRef(0);
    const wasFullscreenRef = useRef(false);

    const [showSubmitModal, setShowSubmitModal] = useState(false);
    const [showLeaveModal, setShowLeaveModal] = useState(false);

    const isSubmittingRef = useRef(false);
    const autoSubmitFiredRef = useRef(false);
    const hasHydratedRef = useRef(false);
    const packageIdRef = useRef('');
    const pollTimeoutRef = useRef(null);
    const loadQuizRef = useRef(() => {});
    const saveStateRef = useRef(() => {});
    const submitRef = useRef(() => {});
    const auditResultRef = useRef(null);
    const isStartedRef = useRef(false);
    const mcqAnswersRef = useRef(mcqAnswers);
    const codingSubmissionsRef = useRef(codingSubmissions);

    useEffect(() => {
        mcqAnswersRef.current = mcqAnswers;
    }, [mcqAnswers]);

    useEffect(() => {
        codingSubmissionsRef.current = codingSubmissions;
    }, [codingSubmissions]);

    const questions = quizData?.questions || [];
    const questionsById = useMemo(() => {
        const map = {};
        questions.forEach((question) => {
            map[question.id] = question;
        });
        return map;
    }, [questions]);

    const mcqTotal = questions.filter((question) => question.type === 'mcq').length;
    const codingTotal = questions.filter((question) => question.type === 'coding').length;

    const mcqAnswered = useMemo(
        () =>
            questions.reduce(
                (count, question) =>
                    question.type === 'mcq' && mcqAnswers[question.id] !== undefined
                        ? count + 1
                        : count,
                0
            ),
        [questions, mcqAnswers]
    );

    const codingAnswered = useMemo(
        () =>
            questions.reduce(
                (count, question) =>
                    question.type === 'coding' &&
                    hasWrittenCode(question, codingSubmissions[question.id])
                        ? count + 1
                        : count,
                0
            ),
        [questions, codingSubmissions]
    );

    const answeredCount = mcqAnswered + codingAnswered;
    const currentQ = questions[currentIndex] || null;

    const report = auditResult || quizData?.details || {};
    const scoreValue = report?.score ?? quizData?.score ?? null;
    const isCompleted = Boolean(
        auditResult ||
            quizData?.is_completed ||
            ['Passed', 'Failed', 'Under Review'].includes(quizData?.round_status)
    );
    const isExpired = Boolean(serverExpired || quizData?.is_expired);
    const isInvitationExpired = Boolean(quizData?.invitation_expired) && !quizData?.is_started;
    const isStarted = Boolean(quizData?.is_started) && !isCompleted && !isExpired;

    auditResultRef.current = auditResult;
    isStartedRef.current = isStarted;

    const showAnomaly = useCallback((message) => {
        setLatestAnomaly(message);
        if (anomalyTimerRef.current) clearTimeout(anomalyTimerRef.current);
        anomalyTimerRef.current = setTimeout(() => setLatestAnomaly(null), 8000);
    }, []);

    const proctorEngineConfig = useMemo(
        () => ({
            fps: 4,
            objectDetectionCycleInterval: 1,
            phoneConfidenceThreshold: 0.55,
            laptopConfidenceThreshold: 0.9,
            personConfidenceThreshold: 0.6,
            bookConfidenceThreshold: 0.9,
            rules: {
                PHONE_DETECTED: {
                    // A brief phone flash must be caught. The detector keeps a
                    // phone visible for a short sticky window, so a 2s exposure
                    // survives long enough to confirm with these timings while
                    // still requiring sustained evidence (not one frame).
                    thresholdSeconds: 0.75,
                    windowSeconds: 2.0,
                    smoothingRatio: 0.6,
                    clearSeconds: 2.0,
                    cooldownSeconds: 30.0,
                    severity: 'CRITICAL',
                },
                MULTIPLE_PERSONS: {
                    thresholdSeconds: 4.0,
                    windowSeconds: 6.0,
                    smoothingRatio: 0.8,
                    clearSeconds: 3.0,
                    cooldownSeconds: 60.0,
                    severity: 'HIGH',
                },
                FACE_MISSING: {
                    thresholdSeconds: 25.0,
                    windowSeconds: 25.0,
                    smoothingRatio: 0.8,
                    clearSeconds: 3.0,
                    cooldownSeconds: 60.0,
                    severity: 'MEDIUM',
                },
                GAZE_AWAY: {
                    thresholdSeconds: 6.0,
                    windowSeconds: 10.0,
                    smoothingRatio: 0.9,
                    clearSeconds: 3.0,
                    cooldownSeconds: 45.0,
                    severity: 'LOW',
                },
                LAPTOP_DETECTED: {
                    thresholdSeconds: 3.5,
                    windowSeconds: 10.0,
                    smoothingRatio: 0.9,
                    clearSeconds: 3.0,
                    cooldownSeconds: 45.0,
                    severity: 'MEDIUM',
                },
                SUSPICIOUS_OBJECT: {
                    thresholdSeconds: 4.0,
                    windowSeconds: 10.0,
                    smoothingRatio: 0.9,
                    clearSeconds: 3.0,
                    cooldownSeconds: 45.0,
                    severity: 'MEDIUM',
                },
            },
        }),
        []
    );

    const {
        videoRef,
        canvasRef,
        debugInfo,
        proctorDegraded,
        proctorDegradedReason,
        emitDirectEvent,
    } = useProctoring(id ? `tech_${id}` : null, {
        isActive: isStarted,
        currentQuestionId: currentQ?.id || null,
        fps: 4,
        engineConfig: proctorEngineConfig,
        onViolation: (event) => {
            // The rule engine emits a second event when an episode ends.
            // Only the confirmed start of an episode is a violation.
            if (event.kind !== 'violation' || event.is_update) return;

            const timestamp = new Date().toISOString();
            if (webcamEventsLogRef.current.length > 200) {
                webcamEventsLogRef.current.shift();
            }
            webcamEventsLogRef.current.push({
                type: event.type,
                event_type: event.type,
                severity: event.severity,
                timestamp,
                started_at: event.started_at || timestamp,
                offset_seconds: event.offset_seconds ?? null,
                question_id: event.question_id ?? currentQ?.id ?? null,
                confidence: event.confidence ?? null,
                duration_seconds: event.duration_seconds || 0,
                meta: event.meta || null,
                snapshot_path: event.snapshot_path || null,
                snapshot_storage_path: event.snapshot_path || null,
            });

            if (event.type === 'PHONE_DETECTED') {
                phoneCountRef.current += 1;
                showAnomaly('Phone detected in camera view');
                toastRef.current.error(
                    'Please put your phone away and keep it outside the camera view.',
                    'Phone detected'
                );
            } else if (event.type === 'LAPTOP_DETECTED') {
                showAnomaly('Secondary screen or laptop detected in camera view');
                toastRef.current.error(
                    'Please remove secondary laptops or screens from the camera view.',
                    'Secondary Screen Detected'
                );
            } else if (event.type === 'GAZE_AWAY') {
                showAnomaly('Head turned / looking away');
                toastRef.current.warning(
                    'Please keep your gaze centered on the assessment screen.',
                    'Focus Warning'
                );
            } else if (event.type === 'MULTIPLE_PERSONS' || event.type === 'MULTIPLE_FACES') {
                personCountRef.current += 1;
                showAnomaly('More than one person in frame');
                toastRef.current.error(
                    'Complete the assessment alone. A second person was detected in the camera view.',
                    'Second person detected'
                );
            } else if (event.type === 'FACE_MISSING' || event.type === 'FACE_NOT_FOUND') {
                faceMissingCountRef.current += 1;
                showAnomaly('Face not visible');
                toastRef.current.warning(
                    'Please return to the camera view so proctoring can continue.',
                    'Camera check'
                );
            }
        },
    });

    const bindVideoRef = useCallback(
        (element) => {
            videoRef.current = element;
            if (element && mediaStreamRef.current && element.srcObject !== mediaStreamRef.current) {
                element.srcObject = mediaStreamRef.current;
                element.play?.().catch(() => {});
            }
        },
        [videoRef]
    );

    const stopCameraStream = useCallback(() => {
        if (cameraStreamRef.current) {
            cameraStreamRef.current.getTracks().forEach((track) => track.stop());
            cameraStreamRef.current = null;
        }
        mediaStreamRef.current = null;
    }, []);

    const requestCamera = useCallback(async () => {
        const requestId = ++cameraRequestIdRef.current;

        if (!window.isSecureContext) {
            setCameraState('unavailable');
            setPermissionError(
                'Camera access requires a secure connection. Open the app at http://localhost:3000 on this machine, or use HTTPS.'
            );
            return;
        }

        if (!navigator.mediaDevices?.getUserMedia) {
            setCameraState('unavailable');
            setPermissionError(
                'This browser does not expose camera access. Open the assessment in a full browser tab on localhost or HTTPS.'
            );
            return;
        }

        stopCameraStream();
        setCameraState('requesting');
        setPermissionError('');

        try {
            let stream;
            try {
                stream = await navigator.mediaDevices.getUserMedia({
                    video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' },
                    audio: false,
                });
            } catch (err) {
                if (err?.name !== 'OverconstrainedError') throw err;
                stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
            }

            if (requestId !== cameraRequestIdRef.current) {
                stream.getTracks().forEach((track) => track.stop());
                return;
            }

            cameraStreamRef.current = stream;
            mediaStreamRef.current = stream;
            stream.getVideoTracks().forEach((track) => {
                track.onended = () => {
                    cameraStreamRef.current = null;
                    mediaStreamRef.current = null;
                    setMediaStream(null);
                    setCameraState('blocked');
                    setPermissionError(
                        'Your camera disconnected or permission was revoked. Reconnect your camera and click Retry.'
                    );
                    emitDirectEvent('PERMISSION_LOST', {
                        device: 'camera',
                        reason: 'video_track_ended',
                    });
                };
            });
            setMediaStream(stream);
            setCameraState('granted');
            setPermissionError('');
        } catch (err) {
            if (requestId !== cameraRequestIdRef.current) return;

            const info = describeCameraError(err);
            if (info.state === 'blocked') {
                const permission = await readCameraPermission();
                if (requestId !== cameraRequestIdRef.current) return;
                if (permission === 'denied') {
                    setCameraState('blocked');
                    setPermissionError(
                        'Camera is blocked for this site. Click the camera icon in the address bar > Site settings > Camera > Allow, then reload the page. You can also reset it at chrome://settings/content/camera.'
                    );
                    return;
                }
            }

            setCameraState(info.state);
            setPermissionError(info.message);
        }
    }, [stopCameraStream]);

    const shouldRunCamera = Boolean(quizData?.is_ready) && !isCompleted && !isExpired && !isInvitationExpired;

    useEffect(() => {
        if (!shouldRunCamera) {
            cameraRequestIdRef.current += 1;
            stopCameraStream();
            setMediaStream(null);
            return undefined;
        }

        requestCamera();

        return () => {
            cameraRequestIdRef.current += 1;
            stopCameraStream();
        };
    }, [shouldRunCamera, requestCamera, stopCameraStream]);

    useEffect(() => {
        const video = videoRef.current;
        if (video && mediaStream) {
            if (video.srcObject !== mediaStream) {
                video.srcObject = mediaStream;
            }
            video.onloadedmetadata = () => {
                video.play?.().catch(() => {});
            };
            video.play?.().catch(() => {});
        }
    }, [mediaStream, videoRef, isStarted]);

    useEffect(() => {
        if (!mediaStream || isStarted) return undefined;
        const interval = setInterval(() => {
            const video = videoRef.current;
            if (!video || video.readyState < 2 || video.paused) return;
            try {
                const canvas = document.createElement('canvas');
                canvas.width = 32;
                canvas.height = 32;
                const ctx = canvas.getContext('2d');
                if (!ctx) return;
                ctx.drawImage(video, 0, 0, 32, 32);
                const image = ctx.getImageData(0, 0, 32, 32).data;
                let brightness = 0;
                for (let index = 0; index < image.length; index += 4) {
                    brightness += image[index] * 0.299 + image[index + 1] * 0.587 + image[index + 2] * 0.114;
                }
                const average = brightness / (image.length / 4);
                if (average < 40) setLightingQuality('Dim');
                else if (average > 220) setLightingQuality('Overexposed');
                else setLightingQuality('Good');
            } catch {
                // Lighting analysis is advisory only.
            }
        }, 1500);
        return () => clearInterval(interval);
    }, [mediaStream, isStarted, videoRef]);

    const applyDeadline = useCallback((data) => {
        const nextDeadline = computeClientDeadlineMs(data);
        setDeadline(nextDeadline);
        setTimeLeft(
            nextDeadline
                ? Math.max(0, Math.ceil((nextDeadline - Date.now()) / 1000))
                : Math.max(0, Number(data?.remaining_seconds) || 0)
        );
    }, []);

    const hydrateFromServer = useCallback(
        (data) => {
            const serverQuestions = data.questions || [];
            const servedPackageId = data.package_id || '';
            if (servedPackageId) {
                packageIdRef.current = servedPackageId;
            }
            const nextCoding = buildCodingState(serverQuestions);
            let nextMcq = {};
            let nextFlagged = {};
            let nextIndex = 0;
            let nextTests = {};

            const saved = readSavedState(id);
            const startedAt = data.assessment_started_at;
            const canRestore = Boolean(
                saved &&
                    startedAt &&
                    saved.startedAt === startedAt &&
                    (!saved.packageId || !servedPackageId || saved.packageId === servedPackageId)
            );

            if (canRestore) {
                const validIds = new Set(serverQuestions.map((question) => question.id));

                Object.entries(saved.mcqAnswers || {}).forEach(([questionId, answer]) => {
                    if (validIds.has(questionId) && Number.isInteger(answer)) {
                        nextMcq[questionId] = answer;
                    }
                });

                Object.entries(saved.flagged || {}).forEach(([questionId, value]) => {
                    if (validIds.has(questionId) && value) {
                        nextFlagged[questionId] = true;
                    }
                });

                Object.keys(nextCoding).forEach((questionId) => {
                    const stored = saved.codingSubmissions?.[questionId];
                    if (!stored || typeof stored !== 'object') return;
                    nextCoding[questionId] = {
                        ...nextCoding[questionId],
                        code: typeof stored.code === 'string' ? stored.code : nextCoding[questionId].code,
                        language: stored.language || nextCoding[questionId].language,
                        languages: {
                            ...nextCoding[questionId].languages,
                            ...(stored.languages && typeof stored.languages === 'object'
                                ? stored.languages
                                : {}),
                        },
                        tests_passed: Number(stored.tests_passed) || 0,
                        total_tests: Number(stored.total_tests) || 0,
                        lastEditedLang: stored.lastEditedLang,
                    };
                });

                if (Number.isInteger(saved.currentIndex)) {
                    nextIndex = Math.min(
                        Math.max(0, saved.currentIndex),
                        Math.max(0, serverQuestions.length - 1)
                    );
                }

                if (saved.testCaseResults && typeof saved.testCaseResults === 'object') {
                    nextTests = saved.testCaseResults;
                }

                pasteCountRef.current = Number(saved.pasteEvents) || 0;
                fullscreenExitsRef.current = Number(saved.fullscreenExits) || 0;
                phoneCountRef.current = Number(saved.phoneDetectedCount) || 0;
                personCountRef.current = Number(saved.multiplePersonsCount) || 0;
                faceMissingCountRef.current = Number(saved.faceMissingCount) || 0;
                if (Array.isArray(saved.webcamEvents)) {
                    webcamEventsLogRef.current = saved.webcamEvents.slice(-200);
                }
            } else if (saved) {
                localStorage.removeItem(`${STATE_KEY_PREFIX}${id}`);
            }

            const serverStartedAt = data?.assessment_started_at || '';
            if (serverStartedAt) {
                const scopedKey = tabStrikesStorageKey(id, serverStartedAt);
                const legacyKey = `${TABS_KEY_PREFIX}${id}`;
                const storedTabs = parseInt(
                    localStorage.getItem(scopedKey) ||
                        sessionStorage.getItem(legacyKey) ||
                        '0',
                    10
                );
                const safeTabs = Number.isFinite(storedTabs) ? storedTabs : 0;
                const mergedTabs = Math.max(tabSwitchesRef.current, safeTabs);
                tabSwitchesRef.current = mergedTabs;
                setTabSwitches(mergedTabs);
                localStorage.setItem(scopedKey, String(mergedTabs));
            }

            setMcqAnswers(nextMcq);
            setFlagged(nextFlagged);
            setCodingSubmissions(nextCoding);
            setCurrentIndex(nextIndex);
            setTestCaseResults(nextTests);
            setActiveTestCaseTab(0);

            const firstQuestion = serverQuestions[nextIndex];
            if (firstQuestion?.type === 'coding') {
                setSelectedLanguage(nextCoding[firstQuestion.id]?.language || 'javascript');
            }
        },
        [id]
    );

    const loadQuiz = useCallback(
        async (showLoading = true) => {
            if (showLoading) setLoading(true);
            setLoadError('');
            try {
                const data = await fetchRound2Quiz(id);
                setQuizData(data);
                applyDeadline(data);

                const done = Boolean(
                    data.is_completed ||
                        ['Passed', 'Failed', 'Under Review'].includes(data.round_status)
                );

                if (done) {
                    setAuditResult({
                        ...(data.details || {}),
                        score: data.score ?? data.details?.score ?? null,
                        round_status: data.round_status,
                        passed: data.details?.passed,
                        review_needed: data.details?.review_needed,
                    });
                    setHydrated(true);
                    return;
                }

                if (!data.is_ready || !data.questions?.length) {
                    if (pollTimeoutRef.current) clearTimeout(pollTimeoutRef.current);
                    // Do not poll a runner that is known to be offline or a
                    // failed generation. The assessment stays unavailable
                    // until the candidate explicitly retries or the status is
                    // refreshed; the server enforces its own retry cooldown.
                    if (
                        data.generation_status !== 'runner_unavailable' &&
                        data.generation_status !== 'generation_failed'
                    ) {
                        pollTimeoutRef.current = setTimeout(() => {
                            loadQuizRef.current(false);
                        }, 2500);
                    }
                    return;
                }

                if (!hasHydratedRef.current) {
                    hydrateFromServer(data);
                    hasHydratedRef.current = true;
                }
                setHydrated(true);
            } catch (err) {
                setLoadError(err.message || 'Failed to load the technical assessment.');
            } finally {
                if (showLoading) setLoading(false);
            }
        },
        [applyDeadline, hydrateFromServer, id]
    );
    loadQuizRef.current = loadQuiz;

    useEffect(() => {
        hasHydratedRef.current = false;
        autoSubmitFiredRef.current = false;
        isSubmittingRef.current = false;
        setQuizData(null);
        setAuditResult(null);
        setLoadError('');
        setSubmitError('');
        setServerExpired(false);
        setStarting(false);
        setStartError('');
        setLoading(true);
        setHydrated(false);
        setCurrentIndex(0);
        setMcqAnswers({});
        setCodingSubmissions({});
        setFlagged({});
        setTestCaseResults({});
        pasteCountRef.current = 0;
        fullscreenExitsRef.current = 0;
        phoneCountRef.current = 0;
        personCountRef.current = 0;
        faceMissingCountRef.current = 0;
        webcamEventsLogRef.current = [];
        tabSwitchLogRef.current = [];
        pasteLogRef.current = [];
        lastSwitchTimeRef.current = 0;
        wasFullscreenRef.current = false;
        setLatestAnomaly(null);

        const restoredSwitches = readStoredTabStrikes(id);
        const safeSwitches = Number.isFinite(restoredSwitches) ? restoredSwitches : 0;
        tabSwitchesRef.current = safeSwitches;
        setTabSwitches(safeSwitches);

        loadQuizRef.current(true);

        return () => {
            if (pollTimeoutRef.current) clearTimeout(pollTimeoutRef.current);
        };
    }, [id]);

    useEffect(() => {
        if (currentQ?.type === 'coding') {
            setSelectedLanguage(codingSubmissions[currentQ.id]?.language || 'javascript');
        }
        setActiveTestCaseTab(0);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [currentQ?.id]);

    const saveState = useCallback(() => {
        if (!isStarted || isCompleted || !quizData?.assessment_started_at) return;
        try {
            localStorage.setItem(
                `${STATE_KEY_PREFIX}${id}`,
                JSON.stringify({
                    startedAt: quizData.assessment_started_at,
                    packageId: packageIdRef.current,
                    mcqAnswers,
                    codingSubmissions,
                    flagged,
                    currentIndex,
                    testCaseResults,
                    pasteEvents: pasteCountRef.current,
                    fullscreenExits: fullscreenExitsRef.current,
                    phoneDetectedCount: phoneCountRef.current,
                    multiplePersonsCount: personCountRef.current,
                    faceMissingCount: faceMissingCountRef.current,
                    webcamEvents: webcamEventsLogRef.current.slice(-200),
                })
            );
        } catch {
            // Storage can be unavailable in private browsing. Answers still live in memory.
        }
    }, [
        codingSubmissions,
        currentIndex,
        flagged,
        id,
        isCompleted,
        isStarted,
        mcqAnswers,
        quizData?.assessment_started_at,
        testCaseResults,
    ]);
    saveStateRef.current = saveState;

    useEffect(() => {
        if (!isStarted || isCompleted || !hydrated) return undefined;
        const timer = setTimeout(() => saveStateRef.current(), 400);
        return () => clearTimeout(timer);
    }, [isStarted, isCompleted, hydrated, mcqAnswers, codingSubmissions, flagged, currentIndex, testCaseResults]);

    const triggerAutoSubmit = useCallback((reason) => {
        if (autoSubmitFiredRef.current || isSubmittingRef.current || auditResultRef.current) return;
        autoSubmitFiredRef.current = true;
        if (reason === 'tab_switch_limit_exceeded') {
            toastRef.current.error(
                'The three-warning limit was reached. Your current answers are being submitted.',
                'Assessment closed'
            );
        } else {
            toastRef.current.warning(
                'Time is up. Your saved answers are being submitted now.',
                'Time expired'
            );
        }
        submitRef.current(reason);
    }, []);

    const recordTabSwitch = useCallback(
        (reason) => {
            if (!isStartedRef.current || isSubmittingRef.current || auditResultRef.current) return;
            const now = Date.now();
            if (now - lastSwitchTimeRef.current < 1200) return;
            lastSwitchTimeRef.current = now;

            const nextCount = tabSwitchesRef.current + 1;
            tabSwitchesRef.current = nextCount;
            setTabSwitches(nextCount);
            const scopedTabKey = tabStrikesStorageKey(id, quizData?.assessment_started_at);
            localStorage.setItem(scopedTabKey, String(nextCount));
            sessionStorage.setItem(`${TABS_KEY_PREFIX}${id}`, String(nextCount));
            tabSwitchLogRef.current.push({
                timestamp: new Date().toISOString(),
                reason,
                violation_number: nextCount,
            });
            saveStateRef.current();

            if (nextCount >= 3) {
                setShowTabWarningModal(false);
                triggerAutoSubmit('tab_switch_limit_exceeded');
            } else {
                setShowTabWarningModal(true);
            }
        },
        [id, triggerAutoSubmit]
    );

    useEffect(() => {
        if (!isStarted || isCompleted) return undefined;

        const handleVisibilityChange = () => {
            if (document.visibilityState === 'hidden') {
                recordTabSwitch('Tab hidden or minimised');
            }
        };

        document.addEventListener('visibilitychange', handleVisibilityChange);
        return () => {
            document.removeEventListener('visibilitychange', handleVisibilityChange);
        };
    }, [isStarted, isCompleted, recordTabSwitch]);

    useEffect(() => {
        if (!isStarted || isCompleted) return undefined;

        const handleKeyDown = (event) => {
            const blocked =
                event.key === 'F12' ||
                (event.ctrlKey &&
                    event.shiftKey &&
                    ['I', 'i', 'J', 'j', 'C', 'c'].includes(event.key)) ||
                (event.ctrlKey && ['u', 'U'].includes(event.key));
            if (blocked) {
                event.preventDefault();
                toastRef.current.warning('Developer tools are disabled during the assessment.');
            }
        };

        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [isStarted, isCompleted]);

    useEffect(() => {
        if (!isStarted || isCompleted) return undefined;

        const handleFullscreenChange = () => {
            const inFullscreen = Boolean(document.fullscreenElement);
            if (!inFullscreen && wasFullscreenRef.current) {
                fullscreenExitsRef.current += 1;
            }
            wasFullscreenRef.current = inFullscreen;
        };

        document.addEventListener('fullscreenchange', handleFullscreenChange);
        return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
    }, [isStarted, isCompleted]);

    // Prevent accidental tab close / browser back navigation once Round 2 has started.
    useEffect(() => {
        if (!isStarted || isCompleted || autoSubmitFiredRef.current) return undefined;

        const handleBeforeUnload = (event) => {
            if (isSubmittingRef.current || auditResultRef.current) return;
            event.preventDefault();
            event.returnValue = '';
        };

        window.history.pushState({ round2Lock: true }, '', window.location.href);
        const handlePopState = () => {
            if (isSubmittingRef.current || auditResultRef.current) return;
            window.history.pushState({ round2Lock: true }, '', window.location.href);
            setShowLeaveModal(true);
        };

        window.addEventListener('beforeunload', handleBeforeUnload);
        window.addEventListener('popstate', handlePopState);
        return () => {
            window.removeEventListener('beforeunload', handleBeforeUnload);
            window.removeEventListener('popstate', handlePopState);
        };
    }, [isStarted, isCompleted]);

    useEffect(() => {
        if (!isStarted || isCompleted || !deadline) return undefined;

        const tick = () => {
            const next = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
            setTimeLeft(next);
            if (next <= 0) {
                triggerAutoSubmit('time_expired');
            }
        };

        tick();
        const interval = setInterval(tick, 1000);
        return () => clearInterval(interval);
    }, [isStarted, isCompleted, deadline, triggerAutoSubmit]);

    useEffect(
        () => () => {
            if (anomalyTimerRef.current) clearTimeout(anomalyTimerRef.current);
        },
        []
    );

    const handleStartAssessment = async () => {
        if (starting || !mediaStream) return;
        if (debugInfo?.phoneDetected) {
            setStartError('Mobile phone detected in camera view. Please remove your phone before beginning.');
            return;
        }
        if (debugInfo?.faceCount > 1 || debugInfo?.personCount > 1) {
            setStartError('Multiple persons detected in camera view. Please ensure you are alone before beginning.');
            return;
        }
        setStarting(true);
        setStartError('');
        try {
            const data = await startRound2Quiz(id);
            if (data.is_completed) {
                await loadQuizRef.current(false);
                return;
            }
            if (
                data.package_id &&
                packageIdRef.current &&
                data.package_id !== packageIdRef.current
            ) {
                // The server locked a different package than the one this tab
                // hydrated. Reload instead of submitting answers against
                // questions the candidate never saw.
                hasHydratedRef.current = false;
                await loadQuizRef.current(false);
                return;
            }

            setQuizData((previous) => ({
                ...(previous || {}),
                ...data,
                is_started: true,
                is_completed: false,
                is_expired: false,
                invitation_expired: false,
            }));
            applyDeadline(data);
            autoSubmitFiredRef.current = false;

            if (!data.resumed) {
                tabSwitchesRef.current = 0;
                setTabSwitches(0);
                sessionStorage.removeItem(`${TABS_KEY_PREFIX}${id}`);
                tabSwitchLogRef.current = [];
                pasteCountRef.current = 0;
                pasteLogRef.current = [];
                fullscreenExitsRef.current = 0;
                webcamEventsLogRef.current = [];
                lastSwitchTimeRef.current = 0;
            }

            try {
                if (document.documentElement.requestFullscreen) {
                    await document.documentElement.requestFullscreen();
                }
            } catch {
                // Fullscreen is a convenience, not a requirement.
            }

            toastRef.current.info(
                'The 60-minute clock is running. Your answers save automatically.',
                'Assessment started'
            );
        } catch (err) {
            setStartError(err.message || 'Could not start the assessment. Please try again.');
        } finally {
            setStarting(false);
        }
    };

    const handleSelectOption = (questionId, optionIndex) => {
        if (isCompleted) return;
        setMcqAnswers((previous) => ({ ...previous, [questionId]: optionIndex }));
    };

    const toggleFlag = (questionId) => {
        setFlagged((previous) => ({ ...previous, [questionId]: !previous[questionId] }));
    };

    const handleCodeChange = (questionId, code) => {
        setCodingSubmissions((previous) => {
            const current = previous[questionId] || {};
            const languages = current.languages || {};
            return {
                ...previous,
                [questionId]: {
                    ...current,
                    code,
                    language: selectedLanguage,
                    lastEditedLang: selectedLanguage,
                    languages: {
                        ...languages,
                        [selectedLanguage]: code,
                    },
                },
            };
        });
    };

    const handleLanguageChange = (questionId, newLanguage) => {
        const question = questionsById[questionId];
        setSelectedLanguage(newLanguage);
        setCodingSubmissions((previous) => {
            const current = previous[questionId] || {};
            const languages = { ...(current.languages || {}) };
            const currentLanguage = current.language || selectedLanguage;
            languages[currentLanguage] = current.code ?? '';
            const nextCode =
                languages[newLanguage] !== undefined
                    ? languages[newLanguage]
                    : question?.starter_code?.[newLanguage] || '';
            return {
                ...previous,
                [questionId]: {
                    ...current,
                    language: newLanguage,
                    code: nextCode,
                    languages: {
                        ...languages,
                        [newLanguage]: nextCode,
                    },
                },
            };
        });
    };

    const handleResetCode = (questionId) => {
        const question = questionsById[questionId];
        const starter = question?.starter_code?.[selectedLanguage] || '';
        handleCodeChange(questionId, starter);
        toastRef.current.info('Code reset to the starter template.');
    };

    const handleFormatCode = (questionId) => {
        const raw =
            codingSubmissions[questionId]?.code ??
            questionsById[questionId]?.starter_code?.[selectedLanguage] ??
            '';
        const formatted = raw
            .split('\n')
            .map((line) => line.replace(/\t/g, '    ').trimEnd())
            .join('\n');
        handleCodeChange(questionId, formatted);
        toastRef.current.success('Indentation cleaned up.');
    };

    const handleCodePaste = (event) => {
        const text = event.clipboardData?.getData('text') || '';
        if (text.length <= 80) return;
        pasteCountRef.current += 1;
        pasteLogRef.current.push({
            timestamp: new Date().toISOString(),
            char_count: text.length,
            line_count: text.split('\n').length,
        });
        toastRef.current.info('Large paste recorded for assessment review.');
    };

    const runCodeTests = async (question) => {
        const questionId = question.id;
        const submission = codingSubmissions[questionId] || {};
        const code = submission.code || '';
        const language = submission.language || selectedLanguage;

        setRunningTests((previous) => ({ ...previous, [questionId]: true }));
        try {
            const data = await runRound2Code(
                id,
                questionId,
                language,
                code,
                packageIdRef.current
            );
            const results = data.results || [];
            setTestCaseResults((previous) => ({ ...previous, [questionId]: results }));
            setCodingSubmissions((previous) => ({
                ...previous,
                [questionId]: {
                    ...(previous[questionId] || {}),
                    tests_passed: data.tests_passed || 0,
                    total_tests: data.total_tests || question.test_cases?.length || 0,
                },
            }));

            if (data.all_passed) {
                toastRef.current.success(
                    `All ${data.total_tests} sample tests passed.`,
                    'Tests passed'
                );
            } else {
                toastRef.current.warning(
                    `${data.tests_passed || 0} of ${data.total_tests || 0} sample tests passed.`,
                    'Test results'
                );
            }
        } catch (err) {
            toastRef.current.error(err.message || 'Could not run the tests.');
            setTestCaseResults((previous) => ({
                ...previous,
                [questionId]: (question.test_cases || []).map((testCase) => ({
                    id: testCase.id,
                    description: testCase.description,
                    input: testCase.input,
                    expected: testCase.expected,
                    actual: null,
                    error: err.message || 'Execution error',
                    passed: false,
                })),
            }));
        } finally {
            setRunningTests((previous) => ({ ...previous, [questionId]: false }));
        }
    };

    const buildSubmissionPayload = () => {
        const coding = {};
        Object.entries(codingSubmissionsRef.current).forEach(([questionId, submission]) => {
            const question = questionsById[questionId];
            const answer = pickCodingAnswer(question, submission);
            coding[questionId] = {
                code: answer.code,
                language: answer.language,
                tests_passed: submission.tests_passed || 0,
                total_tests: submission.total_tests || 0,
            };
        });
        return {
            mcq: mcqAnswersRef.current || {},
            coding,
        };
    };

    const handleSubmitAssessment = async (overrideReason = null) => {
        if (isSubmittingRef.current || auditResultRef.current) return;
        isSubmittingRef.current = true;
        setSubmitting(true);
        setSubmitError('');
        setShowSubmitModal(false);
        setShowLeaveModal(false);
        setShowTabWarningModal(false);
        saveStateRef.current();

        const proctoringLog = {
            tab_switches: tabSwitchesRef.current,
            paste_events: pasteCountRef.current,
            fullscreen_exits: fullscreenExitsRef.current,
            switch_timestamps: tabSwitchLogRef.current,
            paste_log: pasteLogRef.current,
            auto_submitted_reason: typeof overrideReason === 'string' ? overrideReason : null,
            webcam_proctored: Boolean(cameraStreamRef.current),
            phone_detected_count: phoneCountRef.current,
            multiple_persons_count: personCountRef.current,
            face_missing_count: faceMissingCountRef.current,
            webcam_events: webcamEventsLogRef.current,
        };

        try {
            const result = await submitRound2Quiz(
                id,
                buildSubmissionPayload(),
                proctoringLog,
                packageIdRef.current
            );
            const merged = {
                ...(result.details || {}),
                score: result.score ?? result.details?.score ?? null,
                passed: Boolean(result.passed ?? result.details?.passed),
                round_status: result.round_status || result.details?.round_status,
                review_needed: Boolean(result.review_needed ?? result.details?.review_needed),
                criteria_tags: result.criteria_tags || result.details?.criteria_tags || [],
                proctoring: result.details?.proctoring || proctoringLog,
            };
            setAuditResult(merged);
            setQuizData((previous) =>
                previous
                    ? {
                          ...previous,
                          is_completed: true,
                          round_status: merged.round_status,
                          score: merged.score,
                      }
                    : previous
            );
            autoSubmitFiredRef.current = true;
            localStorage.removeItem(`${STATE_KEY_PREFIX}${id}`);
            sessionStorage.removeItem(`${TABS_KEY_PREFIX}${id}`);

            if (overrideReason === 'candidate_left_round') {
                toastRef.current.warning(
                    `Assessment submitted on exit (${merged.score}%). Answered questions were scored and unanswered questions received 0.`,
                    'Round 2 finalized'
                );
            } else if (merged.passed) {
                toastRef.current.success(
                    `You scored ${merged.score}% and advanced to the interview stage.`,
                    'Round 2 passed'
                );
            } else if (merged.review_needed) {
                toastRef.current.info(
                    `You scored ${merged.score}%. A recruiter will review your code and answers.`,
                    'Under review'
                );
            } else {
                toastRef.current.warning(
                    `You scored ${merged.score}%. The pass mark is 80%.`,
                    'Assessment complete'
                );
            }
        } catch (err) {
            setSubmitError(err.message || 'Submission failed. Please try again.');
            toastRef.current.error(err.message || 'Submission failed.');
            if (err.status === 403) {
                setServerExpired(true);
            }
            if (err.status === 409) {
                loadQuizRef.current(false);
            }
        } finally {
            setSubmitting(false);
            isSubmittingRef.current = false;
        }
    };
    submitRef.current = handleSubmitAssessment;

    if (loading) {
        return (
            <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
                <Skeleton className="h-4 w-32 rounded" />
                <Skeleton className="mt-3 h-10 w-72 rounded" />
                <div className="mt-8 grid gap-4 lg:grid-cols-2">
                    <Skeleton className="h-80 rounded-[10px]" />
                    <Skeleton className="h-80 rounded-[10px]" />
                </div>
            </div>
        );
    }

    if (loadError && !quizData) {
        return (
            <div className="mx-auto max-w-xl px-4 py-16 sm:px-6">
                <div className="card">
                    <p className="eyebrow">Round 2</p>
                    <h1 className="font-display text-3xl text-slate-900">Assessment unavailable</h1>
                    <p className="mt-2 text-sm text-slate-600">{loadError}</p>
                    <div className="mt-6 flex flex-wrap gap-2">
                        <button
                            type="button"
                            className="btn btn-primary"
                            onClick={() => loadQuizRef.current(true)}
                        >
                            Try again
                        </button>
                        <Link to="/dashboard" className="btn btn-outline">
                            Return to dashboard
                        </Link>
                    </div>
                </div>
            </div>
        );
    }

    if (isCompleted) {
        return (
            <CompletedScorecard
                report={report}
                score={scoreValue}
                questions={questions}
                applicationId={id}
            />
        );
    }

    if (isInvitationExpired) {
        return (
            <StatusPage
                eyebrow="Round 2"
                title="This invitation has expired"
                body="The 24-hour window to begin the technical assessment has passed. Ask your recruiter for a new invitation if you would still like to be considered."
            />
        );
    }

    if (isExpired) {
        return (
            <StatusPage
                eyebrow="Round 2"
                title="The assessment window is closed"
                body={
                    submitError ||
                    'The 60-minute clock has run out and the server is no longer accepting work for this attempt. Your application remains with the recruiter.'
                }
            />
        );
    }

    if (!quizData?.is_ready || questions.length === 0) {
        const runnerUnavailable = quizData?.generation_status === 'runner_unavailable';
        const generationFailed = quizData?.generation_status === 'generation_failed';
        return (
            <div className="mx-auto max-w-xl px-4 py-16 sm:px-6">
                <div className="card text-center">
                    <p className="eyebrow">Round 2</p>
                    <h1 className="font-display text-3xl text-slate-900">
                        {runnerUnavailable
                            ? 'Assessment temporarily unavailable'
                            : generationFailed
                                ? 'Assessment generation needs a retry'
                                : 'Preparing your assessment'}
                    </h1>
                    <p className="mx-auto mt-2 max-w-md text-sm text-slate-600">
                        {runnerUnavailable
                            ? (quizData?.generation_error ||
                                'The coding runner is offline. Your application is safe; please check back shortly.')
                            : generationFailed
                                ? (quizData?.generation_error ||
                                    'The question set could not be fully verified. Your application is safe; please retry generation.')
                                : `The question set for ${quizData?.role_title || 'this role'} is being generated. This usually takes a few seconds.`}
                    </p>
                    {generationFailed ? (
                        <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                            No unapproved questions were served, so your timer has not started.
                            {Number(quizData?.generation_retry_after_seconds) > 0
                                ? ` Automatic retry unlocks in ${quizData.generation_retry_after_seconds}s.`
                                : ' Use Retry generation or Refresh status to try again.'}
                        </div>
                    ) : runnerUnavailable ? (
                        <div className="mt-5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                            Coding questions are verified in an isolated sandbox. They cannot be
                            served until that runner is available, so your timer has not started.
                        </div>
                    ) : (
                        <div className="mt-5 flex items-center justify-center gap-2 text-xs text-slate-500">
                            <span className="spinner-circle" />
                            <span>Building questions and test cases</span>
                        </div>
                    )}
                    <div className="mt-6 flex flex-wrap justify-center gap-2">
                        <button
                            type="button"
                            className="btn btn-outline"
                            onClick={() => loadQuizRef.current(true)}
                        >
                            {generationFailed ? 'Retry generation' : 'Refresh status'}
                        </button>
                        <Link to="/dashboard" className="btn btn-ghost">
                            Return to dashboard
                        </Link>
                    </div>
                </div>
            </div>
        );
    }

    if (!isStarted) {
        return (
            <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 sm:py-10">
                <div className="mb-6 max-w-2xl">
                    <p className="eyebrow">Round 2 · Technical assessment</p>
                    <h1 className="font-display text-4xl leading-tight text-slate-900 sm:text-5xl">
                        Before you begin
                    </h1>
                    <p className="mt-2 text-sm leading-relaxed text-slate-600">
                        A short hardware check, then {mcqTotal} multiple-choice questions and{' '}
                        {codingTotal} coding {codingTotal === 1 ? 'challenge' : 'challenges'}.
                        The 60-minute clock starts only when you choose to begin.
                    </p>
                </div>

                <div className="grid gap-4 lg:grid-cols-[1.05fr_0.95fr]">
                    <div className="flex flex-col gap-4">
                        <section className="card overflow-hidden p-0">
                            <div className="relative aspect-[4/3] w-full bg-slate-900 overflow-hidden">
                                <video
                                    ref={bindVideoRef}
                                    autoPlay
                                    playsInline
                                    muted
                                    className="h-full w-full object-cover -scale-x-100"
                                />
                                {/* Live AI Face Mesh Overlay */}
                                <canvas
                                    ref={canvasRef}
                                    className="absolute inset-0 w-full h-full pointer-events-none -scale-x-100"
                                />
                                {mediaStream && (
                                    <div className="absolute left-3 top-3 inline-flex items-center gap-1.5 rounded-md border border-white/20 bg-slate-950/80 px-2 py-1 text-[11px] font-medium text-white">
                                        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                                        Camera live
                                    </div>
                                )}
                                {debugInfo?.phoneDetected && (
                                    <div className="absolute top-3 inset-x-3 bg-rose-600/95 text-white text-xs font-bold px-3 py-2 rounded-lg flex items-center justify-center gap-2 shadow-lg animate-bounce z-20">
                                        <span className="text-sm">⚠</span>
                                        <span>PROCTORING ALERT: Mobile Phone Detected in Camera View!</span>
                                    </div>
                                )}
                                {debugInfo?.laptopDetected && !debugInfo?.phoneDetected && (
                                    <div className="absolute top-3 inset-x-3 bg-rose-600/95 text-white text-xs font-bold px-3 py-2 rounded-lg flex items-center justify-center gap-2 shadow-lg animate-bounce z-20">
                                        <span className="text-sm">⚠</span>
                                        <span>PROCTORING ALERT: Secondary Screen / Laptop Detected!</span>
                                    </div>
                                )}
                                {(debugInfo?.faceCount > 1 || debugInfo?.personCount > 1) && !debugInfo?.phoneDetected && !debugInfo?.laptopDetected && (
                                    <div className="absolute top-3 inset-x-3 bg-amber-600/95 text-white text-xs font-bold px-3 py-2 rounded-lg flex items-center justify-center gap-2 shadow-lg z-20">
                                        <span className="text-sm">⚠</span>
                                        <span>PROCTORING ALERT: Multiple Persons / Faces In Frame!</span>
                                    </div>
                                )}
                                {permissionError ? (
                                    <div className="absolute inset-0 flex flex-col items-center justify-center bg-slate-950/95 p-6 text-center">
                                        <div className="text-sm font-semibold text-white">
                                            {cameraState === 'blocked'
                                                ? 'Camera permission blocked'
                                                : cameraState === 'no-device'
                                                  ? 'No camera detected'
                                                  : cameraState === 'in-use'
                                                    ? 'Camera is in use'
                                                    : cameraState === 'unavailable'
                                                      ? 'Camera unavailable'
                                                      : 'Camera access required'}
                                        </div>
                                        <p className="mt-2 max-w-sm text-xs leading-relaxed text-slate-300">
                                            {permissionError}
                                        </p>
                                        <div className="mt-4 flex flex-wrap justify-center gap-2">
                                            <button
                                                type="button"
                                                onClick={requestCamera}
                                                className="btn btn-outline btn-sm"
                                            >
                                                {cameraState === 'blocked'
                                                    ? 'Retry after allowing'
                                                    : 'Try again'}
                                            </button>
                                            {cameraState === 'blocked' && (
                                                <button
                                                    type="button"
                                                    onClick={() => window.location.reload()}
                                                    className="btn btn-ghost btn-sm text-white"
                                                >
                                                    Reload page
                                                </button>
                                            )}
                                        </div>
                                    </div>
                                ) : !mediaStream ? (
                                    <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 text-center">
                                        <p className="text-xs text-slate-300">
                                            {cameraState === 'requesting'
                                                ? 'Requesting camera permission...'
                                                : 'Camera is off'}
                                        </p>
                                        {cameraState !== 'requesting' && (
                                            <button
                                                type="button"
                                                onClick={requestCamera}
                                                className="btn btn-outline btn-sm"
                                            >
                                                Enable camera
                                            </button>
                                        )}
                                    </div>
                                ) : null}
                            </div>
                            <div className="flex items-center justify-between gap-3 border-t border-slate-200 px-4 py-3 text-xs text-slate-600">
                                <span>
                                    Lighting <strong className="font-semibold text-slate-900">{lightingQuality}</strong>
                                </span>
                                <span>
                                    Sampling <strong className="font-semibold text-slate-900">4 FPS</strong>
                                </span>
                                <span>
                                    Face Detection <strong className={`font-semibold ${debugInfo?.faceCount === 1 ? 'text-emerald-700' : 'text-amber-700'}`}>
                                        {debugInfo?.faceCount ? `${debugInfo.faceCount} face${debugInfo.faceCount > 1 ? 's' : ''}` : 'Active'}
                                    </strong>
                                </span>
                                <span>
                                    Devices <strong className={`font-semibold ${debugInfo?.phoneDetected || debugInfo?.laptopDetected ? 'text-rose-600 font-bold' : 'text-emerald-700'}`}>
                                        {debugInfo?.phoneDetected ? '1 phone detected' : debugInfo?.laptopDetected ? '1 device detected' : 'None'}
                                    </strong>
                                </span>
                            </div>
                        </section>

                        {/* Proctoring Warning when Phone/Device is detected in camera view */}
                        {(debugInfo?.phoneDetected || debugInfo?.laptopDetected) && (
                            <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-300 text-rose-800 text-xs shadow-xs animate-pulse">
                                <div className="font-bold text-rose-700 text-sm flex items-center gap-1.5">
                                    <span>⚠</span> PROCTORING WARNING: Prohibited Device Detected!
                                </div>
                                <div className="mt-1 text-rose-600">
                                    Please remove your {debugInfo?.phoneDetected ? 'mobile phone' : 'secondary device'} from the camera view immediately. Assessment integrity monitoring requires a clear testing environment before starting.
                                </div>
                            </div>
                        )}

                        {/* Diagnostics: Camera & Detected Devices */}
                        <div className="card p-4 space-y-2 text-xs">
                            <div className="flex justify-between items-center">
                                <span className="font-semibold text-slate-900 text-sm">
                                    Camera &amp; Device Check
                                </span>
                                <span className={`font-semibold ${
                                    !mediaStream
                                        ? 'text-amber-600'
                                        : debugInfo?.phoneDetected
                                            ? 'text-rose-600'
                                            : debugInfo?.laptopDetected
                                                ? 'text-rose-600'
                                                : (debugInfo?.faceCount > 1 || debugInfo?.personCount > 1)
                                                    ? 'text-amber-600'
                                                    : debugInfo?.faceCount === 1
                                                        ? 'text-emerald-600'
                                                        : debugInfo?.faceCount === 0
                                                            ? 'text-rose-600'
                                                            : 'text-emerald-600'
                                }`}>
                                    {!mediaStream
                                        ? '○ Requesting...'
                                        : debugInfo?.phoneDetected
                                            ? '⚠ Mobile Phone Detected'
                                            : debugInfo?.laptopDetected
                                                ? '⚠ Secondary Screen Detected'
                                                : (debugInfo?.faceCount > 1 || debugInfo?.personCount > 1)
                                                    ? `⚠ Multiple Persons (${Math.max(debugInfo?.faceCount || 0, debugInfo?.personCount || 0)})`
                                                    : debugInfo?.faceCount === 1
                                                        ? '● 1 Face Centered'
                                                        : debugInfo?.faceCount === 0
                                                            ? '⚠ No Face Detected'
                                                            : '● Stream Ready'}
                                </span>
                            </div>
                            <div className="text-slate-500 text-xs">
                                {!mediaStream
                                    ? 'Waiting for camera permissions...'
                                    : debugInfo?.phoneDetected
                                        ? '⚠ Mobile phone detected in frame. Please remove phones and mobile devices from view before starting.'
                                        : debugInfo?.laptopDetected
                                            ? '⚠ Secondary screen or laptop detected in frame. Please keep external screens out of view.'
                                            : (debugInfo?.faceCount > 1 || debugInfo?.personCount > 1)
                                                ? `Multiple persons/faces in frame (${Math.max(debugInfo?.faceCount || 0, debugInfo?.personCount || 0)}). Ensure only you are visible.`
                                                : debugInfo?.faceCount === 0
                                                    ? `Please center your face in the preview box. Lighting: ${lightingQuality}`
                                                    : `Framing verified. Lighting: ${lightingQuality}`}
                            </div>
                        </div>

                        {/* In-Browser Integrity Status */}
                        <div className="card p-4 space-y-1.5 text-xs">
                            <div className="flex justify-between items-center">
                                <span className="font-semibold text-slate-900 text-sm">
                                    In-Browser Integrity
                                </span>
                                <span className={`font-semibold ${debugInfo?.detectorReady ? 'text-emerald-600' : 'text-amber-600'}`}>
                                    {debugInfo?.detectorReady ? '● AI Active' : '○ Initializing...'}
                                </span>
                            </div>
                            <div className="text-slate-500 text-xs">
                                {debugInfo?.detectorReady
                                    ? 'In-house AI vision detectors running locally in browser (MediaPipe Face Mesh + MobileNet Object Detection).'
                                    : 'Initializing local vision models...'}
                            </div>
                        </div>

                        {/* Telemetry Details Card */}
                        <div className="p-4 bg-slate-900 rounded-xl border border-slate-800 text-xs text-slate-300">
                            <div className="flex justify-between items-center mb-2.5">
                                <span className="font-semibold text-indigo-400">
                                    Integrity Telemetry
                                </span>
                                <span className={`font-mono text-[11px] ${debugInfo?.detectorReady ? 'text-emerald-400' : 'text-amber-400'}`}>
                                    {debugInfo?.detectorReady ? '● READY' : '○ INIT'}
                                </span>
                            </div>
                            <div className="grid grid-cols-2 gap-2 text-slate-400">
                                <div>Faces: <strong className={debugInfo?.faceCount === 1 ? 'text-emerald-400' : 'text-rose-400'}>{debugInfo?.faceCount ?? 0}</strong></div>
                                <div>Persons: <strong className={(debugInfo?.personCount ?? 0) <= 1 ? 'text-emerald-400' : 'text-rose-400'}>{debugInfo?.personCount ?? 0}</strong></div>
                                <div>Gaze: <strong className={debugInfo?.gaze === 'NORMAL' ? 'text-emerald-400' : 'text-amber-400'}>{debugInfo?.gaze || 'NORMAL'}</strong></div>
                                <div>Pose: <span className="font-mono text-slate-300">{debugInfo?.yaw || 0}°, {debugInfo?.pitch || 0}°</span></div>
                                <div>Phone: <strong className={debugInfo?.phoneDetected ? 'text-rose-400 font-bold' : 'text-emerald-400'}>{debugInfo?.phoneDetected ? 'DETECTED' : 'None'}</strong></div>
                                <div>Laptop: <strong className={debugInfo?.laptopDetected ? 'text-rose-400 font-bold' : 'text-emerald-400'}>{debugInfo?.laptopDetected ? 'DETECTED' : 'None'}</strong></div>
                            </div>
                        </div>
                    </div>

                    <section className="card flex flex-col">
                        <CandidateProctorIndicator
                            className="mb-3 self-start"
                            degraded={proctorDegraded}
                            degradedReason={proctorDegradedReason || ''}
                        />
                        <h2 className="text-base font-semibold text-slate-900">What to expect</h2>
                        <ul className="mt-3 space-y-2.5 text-sm leading-relaxed text-slate-600">
                            <li className="flex gap-2.5">
                                <span className="bullet-dot mt-2 text-indigo-600" />
                                <span>
                                    {mcqTotal} multiple-choice questions and {codingTotal} coding{' '}
                                    {codingTotal === 1 ? 'challenge' : 'challenges'}.
                                </span>
                            </li>
                            <li className="flex gap-2.5">
                                <span className="bullet-dot mt-2 text-indigo-600" />
                                <span>
                                    60 minutes total. Once you enter, you cannot leave and rejoin — exiting ends and submits your attempt (unanswered questions receive 0 marks).
                                </span>
                            </li>
                            <li className="flex gap-2.5">
                                <span className="bullet-dot mt-2 text-indigo-600" />
                                <span>
                                    80% or above advances automatically. 50–79% goes to recruiter review.
                                </span>
                            </li>
                        </ul>

                        <div className="mt-5 border-t border-slate-200 pt-4">
                            <h3 className="text-sm font-semibold text-slate-900">Session rules</h3>
                            <ul className="mt-2 space-y-2 text-xs leading-relaxed text-slate-600">
                                <li>Take the assessment alone, in a well-lit room.</li>
                                <li>Keep phones and other devices out of the camera view.</li>
                                <li>Once started, leaving the round ends your attempt and scores unanswered questions as 0.</li>
                                <li>
                                    Leaving this tab three times ends the attempt and submits your answers.
                                </li>
                            </ul>
                        </div>

                        <label className="mt-5 flex cursor-pointer items-start gap-2.5 border-t border-slate-200 pt-4 text-xs leading-relaxed text-slate-700">
                            <input
                                type="checkbox"
                                checked={precheckConsent}
                                onChange={(event) => setPrecheckConsent(event.target.checked)}
                                className="mt-0.5 h-4 w-4 rounded border-slate-300 text-slate-900 focus:ring-slate-900"
                            />
                            <span>
                                I will complete this assessment independently and consent to camera
                                monitoring during the attempt.
                            </span>
                        </label>

                        {startError && (
                            <div className="mt-4">
                                <Alert tone="error">{startError}</Alert>
                            </div>
                        )}

                        <div className="mt-auto flex flex-col gap-2 pt-5 sm:flex-row sm:justify-end">
                            <button
                                type="button"
                                className="btn btn-outline"
                                onClick={() => navigate('/dashboard')}
                            >
                                Return to dashboard
                            </button>
                            <button
                                type="button"
                                className="btn btn-primary"
                                onClick={handleStartAssessment}
                                disabled={
                                    !precheckConsent ||
                                    !mediaStream ||
                                    Boolean(permissionError) ||
                                    cameraState === 'requesting' ||
                                    starting ||
                                    !hydrated ||
                                    Boolean(debugInfo?.phoneDetected) ||
                                    Boolean(debugInfo?.laptopDetected)
                                }
                            >
                                {starting ? 'Starting...' : debugInfo?.phoneDetected ? 'Remove phone to begin' : 'Begin 60-minute assessment'}
                            </button>
                        </div>
                        {!mediaStream && !permissionError && (
                            <p className="mt-2 text-right text-xs text-slate-500">
                                Camera access is required before you can begin.
                            </p>
                        )}
                    </section>
                </div>
            </div>
        );
    }

    const timerTone =
        timeLeft <= 60
            ? 'border-rose-200 bg-rose-50 text-rose-700'
            : timeLeft <= 300
              ? 'border-amber-200 bg-amber-50 text-amber-800'
              : 'border-slate-200 bg-white text-slate-900';
    const focusLabel =
        tabSwitches === 0 ? 'Focus clean' : `${tabSwitches} of 3 tab warnings`;
    const focusTone =
        tabSwitches === 0
            ? 'pill good'
            : tabSwitches === 1
              ? 'pill warn'
              : 'pill bad';

    return (
        <div className="mx-auto max-w-7xl px-4 pb-16 pt-5 sm:px-6">
            <div className="mb-4 border-b border-slate-200 pb-4">
                <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-3">
                    <div className="flex min-w-0 items-center gap-3">
                        <button
                            type="button"
                            onClick={() => setShowLeaveModal(true)}
                            disabled={submitting}
                            className="btn btn-ghost btn-sm shrink-0 px-2"
                        >
                            &larr; Leave round
                        </button>
                        <span className="h-4 w-px bg-slate-200" />
                        <div className="min-w-0">
                            <div className="truncate text-xs text-slate-500">
                                Round 2 · {quizData?.role_title || 'Technical assessment'}
                            </div>
                            <div className="text-sm font-semibold text-slate-900">
                                Technical assessment
                            </div>
                        </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                        <CandidateProctorIndicator
                            degraded={proctorDegraded}
                            degradedReason={proctorDegradedReason || ''}
                        />
                        <span className={focusTone}>{focusLabel}</span>
                        <span
                            className={`inline-flex h-9 items-center rounded-md border px-3 font-mono text-sm font-semibold tabular-nums ${timerTone}`}
                            aria-live="polite"
                        >
                            {formatTimer(timeLeft)}
                        </span>
                        <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => setShowSubmitModal(true)}
                            disabled={submitting}
                        >
                            Submit assessment
                        </button>
                    </div>
                </div>

                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
                    <span>
                        Answered <strong className="font-semibold text-slate-800">{answeredCount}</strong> of{' '}
                        {questions.length}
                    </span>
                    <span>Pass mark 80% · review band 50–79%</span>
                </div>
                <div className="mt-2 h-1 w-full overflow-hidden rounded-full bg-slate-200">
                    <div
                        className="h-full rounded-full bg-indigo-600 transition-[width] duration-300"
                        style={{
                            width: `${questions.length ? (answeredCount / questions.length) * 100 : 0}%`,
                        }}
                    />
                </div>
            </div>

            {submitError && (
                <div className="mb-4 flex flex-col gap-3 rounded-[10px] border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-800 sm:flex-row sm:items-center sm:justify-between">
                    <span>{submitError}</span>
                    <button
                        type="button"
                        className="btn btn-outline btn-sm self-start border-rose-300 bg-white text-rose-700 sm:self-auto"
                        onClick={() => handleSubmitAssessment(null)}
                        disabled={submitting}
                    >
                        {submitting ? 'Submitting...' : 'Retry submission'}
                    </button>
                </div>
            )}

            {!mediaStream && (
                <div className="mb-4 flex flex-col gap-3 rounded-[10px] border border-amber-200 bg-amber-50 p-3.5 text-xs text-amber-900 sm:flex-row sm:items-center sm:justify-between">
                    <span>
                        {permissionError || 'Camera is off. Proctoring is paused until you allow access. Your timer keeps running.'}
                    </span>
                    <button
                        type="button"
                        className="btn btn-outline btn-sm self-start bg-white sm:self-auto"
                        onClick={requestCamera}
                        disabled={cameraState === 'requesting'}
                    >
                        {cameraState === 'requesting' ? 'Requesting...' : permissionError ? 'Retry camera' : 'Enable camera'}
                    </button>
                </div>
            )}

            {debugInfo?.phoneDetected && (
                <div className="mb-4 flex items-center justify-between gap-3 rounded-[10px] border border-rose-300 bg-rose-500/95 px-4 py-3 text-xs font-medium text-white shadow-md animate-bounce">
                    <div className="flex items-center gap-2">
                        <span className="text-base">⚠</span>
                        <span><strong>PROCTORING WARNING:</strong> Mobile phone detected in camera view! Keep your mobile outside the view.</span>
                    </div>
                </div>
            )}

            {(debugInfo?.faceCount > 1 || debugInfo?.personCount > 1) && (
                <div className="mb-4 flex items-center justify-between gap-3 rounded-[10px] border border-amber-300 bg-amber-600/95 px-4 py-3 text-xs font-medium text-white shadow-md">
                    <div className="flex items-center gap-2">
                        <span className="text-base">⚠</span>
                        <span><strong>PROCTORING WARNING:</strong> Multiple persons ({Math.max(debugInfo?.faceCount || 0, debugInfo?.personCount || 0)}) detected in frame! Ensure you are alone in the room.</span>
                    </div>
                </div>
            )}

            <div className="card mb-4 p-3">
                <div className="flex flex-wrap items-center gap-1.5">
                    <span className="mr-2 text-xs text-slate-500">Questions</span>
                    {questions.map((question, index) => {
                        const isCurrent = index === currentIndex;
                        const isAnswered =
                            question.type === 'mcq'
                                ? mcqAnswers[question.id] !== undefined
                                : hasWrittenCode(question, codingSubmissions[question.id]);
                        const breakdown = report?.breakdown?.find((item) => item.id === question.id);

                        let tone =
                            'border-slate-200 bg-white text-slate-600 hover:border-slate-300 hover:bg-slate-50';
                        if (isCurrent) {
                            tone = 'border-slate-900 bg-slate-900 text-white';
                        } else if (isAnswered) {
                            tone = 'border-indigo-200 bg-indigo-50 text-indigo-800';
                        }

                        return (
                            <button
                                key={question.id}
                                type="button"
                                onClick={() => setCurrentIndex(index)}
                                className={`relative flex h-8 w-8 items-center justify-center rounded-md border text-xs font-medium transition-colors ${tone}`}
                                title={`Question ${index + 1} · ${
                                    question.type === 'coding'
                                        ? 'Coding challenge'
                                        : question.difficulty || 'Multiple choice'
                                }`}
                            >
                                {index + 1}
                                {flagged[question.id] && (
                                    <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-amber-500 ring-2 ring-white" />
                                )}
                                {breakdown && (
                                    <span
                                        className={`absolute -bottom-0.5 -right-0.5 h-2 w-2 rounded-full ring-2 ring-white ${
                                            breakdown.is_correct ? 'bg-emerald-600' : 'bg-rose-600'
                                        }`}
                                    />
                                )}
                            </button>
                        );
                    })}
                </div>
            </div>

            {currentQ && currentQ.type === 'coding' ? (
                <div className="grid gap-4 lg:grid-cols-2">
                    <section className="card flex flex-col gap-4 lg:max-h-[calc(100vh-13rem)] lg:overflow-y-auto">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                            <span className="text-xs text-slate-500">
                                Coding challenge {currentIndex + 1} of {questions.length}
                            </span>
                            <span className="pill">
                                {currentQ.difficulty || 'medium'} · {currentQ.points} pts
                            </span>
                        </div>

                        <h2 className="font-display text-3xl leading-tight text-slate-900">
                            {currentQ.title}
                        </h2>

                        <p className="whitespace-pre-line text-sm leading-relaxed text-slate-600">
                            {currentQ.description}
                        </p>

                        {currentQ.examples?.length > 0 && (
                            <div>
                                <h3 className="text-xs font-medium text-slate-500">Examples</h3>
                                <div className="mt-2 space-y-2">
                                    {currentQ.examples.map((example, index) => (
                                        <div
                                            key={index}
                                            className="rounded-md border border-slate-200 bg-slate-50 p-3 font-mono text-xs leading-relaxed text-slate-700"
                                        >
                                            <div>
                                                <span className="font-sans text-slate-500">Input </span>
                                                <code>{example.input}</code>
                                            </div>
                                            <div>
                                                <span className="font-sans text-slate-500">Output </span>
                                                <code>{example.output}</code>
                                            </div>
                                            {example.explanation && (
                                                <p className="mt-1 font-sans text-xs text-slate-500">
                                                    {example.explanation}
                                                </p>
                                            )}
                                        </div>
                                    ))}
                                </div>
                            </div>
                        )}

                        {currentQ.constraints?.length > 0 && (
                            <div>
                                <h3 className="text-xs font-medium text-slate-500">Constraints</h3>
                                <ul className="mt-1.5 list-disc space-y-1 pl-5 font-mono text-xs text-slate-600">
                                    {currentQ.constraints.map((constraint, index) => (
                                        <li key={index}>
                                            <code>{constraint}</code>
                                        </li>
                                    ))}
                                </ul>
                            </div>
                        )}
                    </section>

                    <section className="flex min-w-0 flex-col overflow-hidden rounded-[10px] border border-slate-200 bg-white">
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-3 py-2.5">
                            <select
                                value={selectedLanguage}
                                onChange={(event) =>
                                    handleLanguageChange(currentQ.id, event.target.value)
                                }
                                disabled={runningTests[currentQ.id]}
                                className="h-9 min-w-[160px] rounded-lg border border-slate-300 bg-white px-3 py-1 text-xs font-semibold text-slate-800 shadow-sm focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 cursor-pointer"
                                aria-label="Programming language"
                            >
                                <option value="javascript">JavaScript (Node.js)</option>
                                <option value="python">Python 3</option>
                                <option value="java">Java 21+</option>
                                <option value="cpp">C++ (g++)</option>
                                <option value="c">C (gcc)</option>
                            </select>

                            <div className="flex flex-wrap items-center gap-1.5">
                                <button
                                    type="button"
                                    onClick={() => handleFormatCode(currentQ.id)}
                                    disabled={runningTests[currentQ.id]}
                                    className="btn btn-outline btn-sm"
                                >
                                    Clean indent
                                </button>
                                <button
                                    type="button"
                                    onClick={() => handleResetCode(currentQ.id)}
                                    disabled={runningTests[currentQ.id]}
                                    className="btn btn-outline btn-sm"
                                >
                                    Reset
                                </button>
                                <button
                                    type="button"
                                    onClick={() => runCodeTests(currentQ)}
                                    disabled={runningTests[currentQ.id]}
                                    className="btn btn-primary btn-sm"
                                >
                                    {runningTests[currentQ.id] ? 'Running...' : 'Run sample tests'}
                                </button>
                            </div>
                        </div>

                        <div className="flex min-h-[320px] flex-1 flex-col lg:min-h-[420px]">
                            <CodeEditor
                                value={
                                    codingSubmissions[currentQ.id]?.code ??
                                    currentQ.starter_code?.[selectedLanguage] ??
                                    ''
                                }
                                onChange={(code) => handleCodeChange(currentQ.id, code)}
                                onPaste={handleCodePaste}
                                disabled={false}
                            />
                        </div>

                        <div className="border-t border-slate-200 bg-white p-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="mr-1 text-xs text-slate-500">Sample cases</span>
                                    {(currentQ.test_cases || []).map((testCase, index) => {
                                        const result = testCaseResults[currentQ.id]?.[index];
                                        const hasRun = result !== undefined;
                                        let tone =
                                            'border-slate-200 bg-white text-slate-600 hover:bg-slate-50';
                                        if (activeTestCaseTab === index) {
                                            tone = 'border-slate-900 bg-slate-900 text-white';
                                        }
                                        if (hasRun) {
                                            tone = result?.passed
                                                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                                                : 'border-rose-200 bg-rose-50 text-rose-800';
                                        }
                                        return (
                                            <button
                                                key={testCase.id || index}
                                                type="button"
                                                onClick={() => setActiveTestCaseTab(index)}
                                                className={`rounded-md border px-2 py-1 text-xs transition-colors ${tone}`}
                                            >
                                                Case {index + 1}
                                            </button>
                                        );
                                    })}
                                </div>
                                <span className="text-xs text-slate-500">
                                    Hidden tests run on submit
                                </span>
                            </div>

                            {currentQ.test_cases?.[activeTestCaseTab] && (
                                <div className="mt-2.5 space-y-1 rounded-md border border-slate-200 bg-slate-50 p-3 font-mono text-xs leading-relaxed text-slate-700">
                                    <div>
                                        <span className="font-sans text-slate-500">Input </span>
                                        <code>
                                            {formatTestCaseInput(
                                                currentQ.test_cases[activeTestCaseTab],
                                                currentQ
                                            )}
                                        </code>
                                    </div>
                                    <div>
                                        <span className="font-sans text-slate-500">Expected </span>
                                        <code>
                                            {JSON.stringify(
                                                currentQ.test_cases[activeTestCaseTab].expected
                                            )}
                                        </code>
                                    </div>
                                    {testCaseResults[currentQ.id]?.[activeTestCaseTab] && (
                                        <>
                                            <div>
                                                <span className="font-sans text-slate-500">
                                                    Your output{' '}
                                                </span>
                                                <code
                                                    className={
                                                        testCaseResults[currentQ.id][
                                                            activeTestCaseTab
                                                        ].passed
                                                            ? 'font-semibold text-emerald-700'
                                                            : 'font-semibold text-rose-700'
                                                    }
                                                >
                                                    {testCaseResults[currentQ.id][
                                                        activeTestCaseTab
                                                    ].actual !== null &&
                                                    testCaseResults[currentQ.id][
                                                        activeTestCaseTab
                                                    ].actual !== undefined
                                                        ? JSON.stringify(
                                                              testCaseResults[currentQ.id][
                                                                  activeTestCaseTab
                                                              ].actual
                                                          )
                                                        : 'None'}
                                                </code>
                                            </div>
                                            {testCaseResults[currentQ.id][activeTestCaseTab]
                                                .error && (
                                                <p className="whitespace-pre-wrap font-sans text-xs text-rose-700">
                                                    {
                                                        testCaseResults[currentQ.id][
                                                            activeTestCaseTab
                                                        ].error
                                                    }
                                                </p>
                                            )}
                                        </>
                                    )}
                                </div>
                            )}

                            {codingSubmissions[currentQ.id]?.total_tests > 0 && (
                                <p className="mt-2 text-xs text-slate-500">
                                    Last run: {codingSubmissions[currentQ.id]?.tests_passed} of{' '}
                                    {codingSubmissions[currentQ.id]?.total_tests} sample tests passed.
                                </p>
                            )}
                        </div>
                    </section>
                </div>
            ) : currentQ ? (
                <section className="card p-5 sm:p-7">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs text-slate-500">
                            Question {currentIndex + 1} of {questions.length} · {currentQ.topic}
                        </span>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                onClick={() => toggleFlag(currentQ.id)}
                                className={`text-xs font-medium transition-colors ${
                                    flagged[currentQ.id]
                                        ? 'text-amber-700'
                                        : 'text-slate-500 hover:text-slate-800'
                                }`}
                            >
                                {flagged[currentQ.id] ? 'Flagged for review' : 'Flag for review'}
                            </button>
                            <span className="pill">
                                {currentQ.difficulty} · {currentQ.points} pts
                            </span>
                        </div>
                    </div>

                    <h2 className="mt-4 max-w-3xl text-lg font-medium leading-relaxed text-slate-900 sm:text-xl">
                        {currentQ.description}
                    </h2>

                    <div className="mt-5 grid gap-2.5" role="radiogroup" aria-label="Answer options">
                        {(currentQ.options || []).map((option, optionIndex) => {
                            const selected = mcqAnswers[currentQ.id] === optionIndex;
                            const breakdown = report?.breakdown?.find(
                                (item) => item.id === currentQ.id
                            );
                            const isCorrectOption =
                                isCompleted && breakdown?.correct_index === optionIndex;
                            const isWrongChoice =
                                isCompleted && selected && !isCorrectOption;

                            let tone =
                                'border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50';
                            let marker = 'border-slate-300 text-slate-500';
                            if (isCompleted) {
                                if (isCorrectOption) {
                                    tone = 'border-emerald-300 bg-emerald-50';
                                    marker = 'border-emerald-600 bg-emerald-600 text-white';
                                } else if (isWrongChoice) {
                                    tone = 'border-rose-300 bg-rose-50';
                                    marker = 'border-rose-600 bg-rose-600 text-white';
                                }
                            } else if (selected) {
                                tone = 'border-indigo-500 bg-indigo-50';
                                marker = 'border-indigo-600 bg-indigo-600 text-white';
                            }

                            return (
                                <button
                                    key={optionIndex}
                                    type="button"
                                    role="radio"
                                    aria-checked={selected}
                                    onClick={() => handleSelectOption(currentQ.id, optionIndex)}
                                    className={`flex w-full items-start gap-3 rounded-[10px] border p-3.5 text-left transition-colors ${tone}`}
                                >
                                    <span
                                        className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-[11px] font-semibold ${marker}`}
                                    >
                                        {String.fromCharCode(65 + optionIndex)}
                                    </span>
                                    <span className="text-sm leading-relaxed text-slate-800">
                                        {option}
                                    </span>
                                </button>
                            );
                        })}
                    </div>

                    {isCompleted &&
                        (() => {
                            const breakdown = report?.breakdown?.find(
                                (item) => item.id === currentQ.id
                            );
                            return breakdown?.explanation ? (
                                <div className="mt-4 rounded-[10px] border border-slate-200 bg-slate-50 p-4 text-xs leading-relaxed text-slate-600">
                                    <strong className="font-semibold text-slate-900">
                                        Explanation{' '}
                                    </strong>
                                    {breakdown.explanation}
                                </div>
                            ) : null;
                        })()}
                </section>
            ) : null}

            <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:items-center sm:justify-between">
                <button
                    type="button"
                    onClick={() => setCurrentIndex((previous) => Math.max(0, previous - 1))}
                    disabled={currentIndex === 0}
                    className="btn btn-outline"
                >
                    &larr; Previous
                </button>

                <div className="flex gap-2">
                    {currentIndex < questions.length - 1 ? (
                        <button
                            type="button"
                            onClick={() =>
                                setCurrentIndex((previous) =>
                                    Math.min(questions.length - 1, previous + 1)
                                )
                            }
                            className="btn btn-primary flex-1 sm:flex-none"
                        >
                            Next question &rarr;
                        </button>
                    ) : (
                        <button
                            type="button"
                            onClick={() => setShowSubmitModal(true)}
                            className="btn btn-primary flex-1 sm:flex-none"
                        >
                            Review and submit
                        </button>
                    )}
                </div>
            </div>

            {mediaStream && (
                <div
                    className={`fixed bottom-4 left-4 z-30 overflow-hidden rounded-[10px] border border-slate-300 bg-white shadow-lg ${
                        isPipCollapsed ? 'w-auto' : 'w-48 sm:w-56 max-w-[calc(100vw-2rem)]'
                    }`}
                >
                    <div className="flex items-center justify-between gap-2 border-b border-slate-200 px-2.5 py-1.5">
                        <span className="flex items-center gap-1.5 text-[11px] font-medium text-slate-700">
                            <span className="h-1.5 w-1.5 rounded-full bg-emerald-600" />
                            AI Camera ({debugInfo?.faceCount ? `${debugInfo.faceCount} face` : 'Active'})
                        </span>
                        <button
                            type="button"
                            onClick={() => setIsPipCollapsed((previous) => !previous)}
                            className="text-[11px] font-medium text-slate-500 hover:text-slate-900"
                        >
                            {isPipCollapsed ? 'Show' : 'Hide'}
                        </button>
                    </div>
                    {!isPipCollapsed && (
                        <div className="relative aspect-[4/3] bg-slate-900 overflow-hidden">
                            <video
                                ref={bindVideoRef}
                                autoPlay
                                playsInline
                                muted
                                className="h-full w-full object-cover -scale-x-100"
                            />
                            {/* Live AI Face Mesh Overlay */}
                            <canvas
                                ref={canvasRef}
                                className="absolute inset-0 w-full h-full pointer-events-none -scale-x-100"
                            />
                            {debugInfo?.phoneDetected && (
                                <div className="absolute top-1 inset-x-1 bg-rose-600/95 text-white text-[10px] font-bold px-1.5 py-0.5 rounded flex items-center justify-center gap-1 shadow animate-pulse">
                                    <span>⚠ MOBILE PHONE</span>
                                </div>
                            )}
                            {(debugInfo?.faceCount > 1 || debugInfo?.personCount > 1) && !debugInfo?.phoneDetected && (
                                <div className="absolute top-1 inset-x-1 bg-amber-600/95 text-white text-[10px] font-bold px-1.5 py-0.5 rounded flex items-center justify-center gap-1 shadow">
                                    <span>⚠ MULTIPLE PEOPLE</span>
                                </div>
                            )}
                            {latestAnomaly && !debugInfo?.phoneDetected && (debugInfo?.faceCount <= 1 && debugInfo?.personCount <= 1) && (
                                <div className="absolute inset-x-0 bottom-0 bg-rose-700 px-2 py-1 text-[10px] font-medium leading-tight text-white">
                                    {latestAnomaly}
                                </div>
                            )}
                        </div>
                    )}
                </div>
            )}

            <ConfirmModal
                isOpen={showSubmitModal}
                onClose={() => setShowSubmitModal(false)}
                onConfirm={() => handleSubmitAssessment(null)}
                title="Submit the technical assessment?"
                subtitle="Round 2"
                confirmText={submitting ? 'Submitting and scoring...' : 'Submit assessment'}
                cancelText="Keep working"
                tone="primary"
                busy={submitting}
                maxWidth={560}
            >
                <div className="flex flex-col gap-4">
                    <div className="grid grid-cols-3 gap-2 rounded-[10px] border border-slate-200 bg-slate-50 p-3 text-center">
                        <div>
                            <span className="label">Answered</span>
                            <div
                                className={`mt-1 text-lg font-semibold tabular-nums ${
                                    answeredCount === questions.length
                                        ? 'text-emerald-700'
                                        : 'text-amber-700'
                                }`}
                            >
                                {answeredCount} / {questions.length}
                            </div>
                        </div>
                        <div>
                            <span className="label">Multiple choice</span>
                            <div className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                                {mcqAnswered} / {mcqTotal}
                            </div>
                        </div>
                        <div>
                            <span className="label">Coding</span>
                            <div className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                                {codingAnswered} / {codingTotal}
                            </div>
                        </div>
                    </div>

                    {answeredCount < questions.length ? (
                        <div className="rounded-[10px] border border-amber-200 bg-amber-50 p-3.5 text-xs leading-relaxed text-amber-900">
                            <strong className="font-semibold">
                                {questions.length - answeredCount} question
                                {questions.length - answeredCount === 1 ? '' : 's'} left blank.
                            </strong>{' '}
                            Blank questions receive zero points.
                        </div>
                    ) : (
                        <div className="rounded-[10px] border border-emerald-200 bg-emerald-50 p-3.5 text-xs leading-relaxed text-emerald-900">
                            <strong className="font-semibold">Every question has an answer.</strong>{' '}
                            Coding answers will be checked against hidden test cases.
                        </div>
                    )}

                    <p className="text-xs leading-relaxed text-slate-500">
                        Submission is final. Your answers and proctoring summary go to the hiring team.
                    </p>
                </div>
            </ConfirmModal>

            <ConfirmModal
                isOpen={showLeaveModal}
                onClose={() => setShowLeaveModal(false)}
                onConfirm={() => handleSubmitAssessment('candidate_left_round')}
                title="Leave and submit assessment?"
                subtitle="You cannot join again once you leave"
                confirmText={submitting ? 'Submitting & exiting...' : 'Leave & submit attempt'}
                cancelText="Stay in assessment"
                tone="danger"
                busy={submitting}
            >
                <div className="flex flex-col gap-3">
                    <div className="rounded-[10px] border border-rose-200 bg-rose-50 p-3.5 text-xs leading-relaxed text-rose-900">
                        <strong className="font-semibold">If you leave now, you cannot join this round again.</strong>{' '}
                        Your assessment will be submitted immediately — you will receive marks based only on the
                        questions you have answered, and all unanswered questions will take 0 marks.
                    </div>
                    <p className="text-xs leading-relaxed text-slate-500">
                        Click <strong>Stay in assessment</strong> to keep answering the remaining questions before your timer expires.
                    </p>
                </div>
            </ConfirmModal>

            <ConfirmModal
                isOpen={showTabWarningModal}
                onClose={() => setShowTabWarningModal(false)}
                onConfirm={() => setShowTabWarningModal(false)}
                title="You left the assessment tab"
                subtitle={`Warning ${tabSwitches} of 3`}
                confirmText="Return to assessment"
                cancelText="Dismiss"
                tone="warning"
                maxWidth={500}
            >
                <div className="rounded-[10px] border border-amber-200 bg-amber-50 p-3.5 text-xs leading-relaxed text-amber-900">
                    <strong className="font-semibold">
                        {3 - tabSwitches} warning{3 - tabSwitches === 1 ? '' : 's'} remaining.
                    </strong>{' '}
                    A third tab switch ends the attempt and submits your current answers. Fullscreen
                    exits are recorded as telemetry but do not close the attempt.
                </div>
            </ConfirmModal>
        </div>
    );
}

function StatusPage({ eyebrow, title, body }) {
    return (
        <div className="mx-auto max-w-xl px-4 py-16 sm:px-6">
            <div className="card">
                <p className="eyebrow">{eyebrow}</p>
                <h1 className="font-display text-3xl text-slate-900">{title}</h1>
                <p className="mt-2 text-sm leading-relaxed text-slate-600">{body}</p>
                <div className="mt-6 flex flex-wrap gap-2">
                    <Link to="/dashboard" className="btn btn-primary">
                        Return to dashboard
                    </Link>
                    <Link to="/dashboard" className="btn btn-outline">
                        View my applications
                    </Link>
                </div>
            </div>
        </div>
    );
}

function CompletedScorecard({ report, score, questions, applicationId }) {
    const [showAppealModal, setShowAppealModal] = useState(false);
    const [appealType, setAppealType] = useState('browser_eviction');
    const [appealDesc, setAppealDesc] = useState('');
    const [submittingAppeal, setSubmittingAppeal] = useState(false);
    const [appealSubmitted, setAppealSubmitted] = useState(false);

    const handleSendAppeal = async () => {
        if (!appealDesc.trim()) return;
        setSubmittingAppeal(true);
        try {
            await reportApplicationIssue(applicationId, {
                round_number: 2,
                issue_type: appealType,
                description: appealDesc,
            });
            setAppealSubmitted(true);
            setShowAppealModal(false);
        } catch (err) {
            alert(err.message || 'Could not submit issue report.');
        } finally {
            setSubmittingAppeal(false);
        }
    };

    const numericScore = score === null || score === undefined ? null : Number(score);
    const passed = Boolean(report?.passed) || report?.round_status === 'Passed';
    const reviewNeeded =
        !passed &&
        (Boolean(report?.review_needed) ||
            report?.round_status === 'Under Review' ||
            (numericScore !== null && numericScore >= 50 && numericScore < 80));
    const breakdown = report?.breakdown || [];
    const questionsById = {};
    (questions || []).forEach((question) => {
        questionsById[question.id] = question;
    });

    const title = passed
        ? 'You cleared Round 2'
        : reviewNeeded
          ? 'Your assessment is with the recruiter'
          : 'This attempt did not reach the pass mark';

    const body = passed
        ? 'Your application has moved to the interview stage. The hiring team can see your score and code.'
        : reviewNeeded
          ? 'Scores between 50% and 79% are reviewed by a person. Your code and answers are available to the hiring team.'
          : 'The pass mark is 80%. Your answers and proctoring summary remain available to the hiring team.';

    return (
        <div className="mx-auto max-w-5xl px-4 py-8 sm:px-6 sm:py-12">
            <div className="mb-6">
                <p className="eyebrow">Round 2 · Result</p>
                <h1 className="font-display text-4xl leading-tight text-slate-900 sm:text-5xl">
                    {title}
                </h1>
                <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">{body}</p>
            </div>

            <section className="card flex flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-center gap-5">
                    <ScoreCircle value={numericScore} />
                    <div>
                        <span className="label">Final score</span>
                        <div className="mt-0.5 text-2xl font-semibold tabular-nums text-slate-900">
                            {numericScore === null ? '—' : `${numericScore}%`}
                        </div>
                        <div className="mt-1">
                            <span className={passed ? 'pill good' : reviewNeeded ? 'pill warn' : 'pill bad'}>
                                {passed
                                    ? 'Passed'
                                    : reviewNeeded
                                      ? 'Under recruiter review'
                                      : 'Below cutoff'}
                            </span>
                        </div>
                    </div>
                </div>

                <div className="grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:text-right">
                    <span className="text-slate-500">Pass mark</span>
                    <strong className="font-semibold text-slate-900">80%</strong>
                    <span className="text-slate-500">Review band</span>
                    <strong className="font-semibold text-slate-900">50–79%</strong>
                    <span className="text-slate-500">Points</span>
                    <strong className="font-semibold text-slate-900">
                        {report?.earned_points ?? '—'} / {report?.total_points ?? '—'}
                    </strong>
                </div>
            </section>

            {report?.criteria_tags?.length > 0 && (
                <div className="mt-4 flex flex-wrap gap-1.5">
                    {report.criteria_tags.map((tag, index) => (
                        <span key={index} className="pill">
                            {tag}
                        </span>
                    ))}
                </div>
            )}

            {report?.proctoring && (
                <section className="card mt-4">
                    <h2 className="text-sm font-semibold text-slate-900">Session summary</h2>
                    <div className="mt-3 grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-4">
                        <div>
                            <span className="label">Integrity</span>
                            <div className="mt-0.5 text-slate-800">
                                {report.proctoring.integrity_status || 'Recorded'}
                            </div>
                        </div>
                        <div>
                            <span className="label">Tab switches</span>
                            <div className="mt-0.5 tabular-nums text-slate-800">
                                {report.proctoring.tab_switches ?? 0}
                            </div>
                        </div>
                        <div>
                            <span className="label">Paste events</span>
                            <div className="mt-0.5 tabular-nums text-slate-800">
                                {report.proctoring.paste_events ?? 0}
                            </div>
                        </div>
                        <div>
                            <span className="label">Camera</span>
                            <div className="mt-0.5 text-slate-800">
                                {report.proctoring.webcam_proctored ? 'Monitored' : 'Not available'}
                            </div>
                        </div>
                    </div>
                </section>
            )}

            <section className="card mt-4 p-0">
                <div className="border-b border-slate-200 px-5 py-4">
                    <h2 className="text-sm font-semibold text-slate-900">Question breakdown</h2>
                    <p className="mt-0.5 text-xs text-slate-500">
                        Correct answers and explanations are shown now that the attempt is final.
                    </p>
                </div>

                {breakdown.length === 0 ? (
                    <p className="px-5 py-6 text-xs text-slate-500">
                        The detailed breakdown is not available for this attempt.
                    </p>
                ) : (
                    <div className="divide-y divide-slate-200">
                        {breakdown.map((item, index) => {
                            const question = questionsById[item.id];
                            const options = question?.options || [];
                            const isCoding = item.type === 'coding';

                            return (
                                <div key={item.id || index} className="px-5 py-4">
                                    <div className="flex flex-wrap items-start justify-between gap-2">
                                        <div className="flex items-start gap-2.5">
                                            <span
                                                className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-[11px] font-semibold ${
                                                    item.is_correct
                                                        ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                                                        : 'border-rose-200 bg-rose-50 text-rose-700'
                                                }`}
                                            >
                                                {index + 1}
                                            </span>
                                            <div>
                                                <div className="text-sm font-medium text-slate-900">
                                                    {isCoding
                                                        ? item.title || `Coding challenge ${index + 1}`
                                                        : question?.topic ||
                                                          item.topic ||
                                                          `Question ${index + 1}`}
                                                </div>
                                                <div className="mt-0.5 text-xs text-slate-500">
                                                    {isCoding
                                                        ? `${item.tests_passed ?? 0} of ${item.total_tests ?? 0} tests passed`
                                                        : item.is_correct
                                                          ? 'Correct'
                                                          : 'Incorrect'}
                                                </div>
                                            </div>
                                        </div>
                                        <span className="text-xs tabular-nums text-slate-500">
                                            {item.points_earned ?? 0} / {item.points_possible ?? 0} pts
                                        </span>
                                    </div>

                                    {!isCoding && (
                                        <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2">
                                            <div className="rounded-md border border-slate-200 bg-slate-50 p-2.5">
                                                <span className="label">Your answer</span>
                                                <div className="mt-0.5 text-slate-700">
                                                    {item.selected_index !== null &&
                                                    item.selected_index !== undefined &&
                                                    options[item.selected_index] !== undefined
                                                        ? options[item.selected_index]
                                                        : 'Not answered'}
                                                </div>
                                            </div>
                                            <div className="rounded-md border border-emerald-200 bg-emerald-50 p-2.5">
                                                <span className="label">Correct answer</span>
                                                <div className="mt-0.5 text-slate-700">
                                                    {item.correct_index !== null &&
                                                    item.correct_index !== undefined &&
                                                    options[item.correct_index] !== undefined
                                                        ? options[item.correct_index]
                                                        : '—'}
                                                </div>
                                            </div>
                                        </div>
                                    )}

                                    {!isCoding && item.explanation && (
                                        <p className="mt-2 text-xs leading-relaxed text-slate-600">
                                            <strong className="font-semibold text-slate-900">
                                                Explanation{' '}
                                            </strong>
                                            {item.explanation}
                                        </p>
                                    )}

                                    {isCoding && item.code_submitted && (
                                        <details className="mt-3">
                                            <summary className="cursor-pointer text-xs font-medium text-slate-600">
                                                View submitted {item.language || 'code'}
                                            </summary>
                                            <pre className="mt-2 max-h-72 overflow-auto rounded-md border border-slate-200 bg-[#fbfaf7] p-3 font-mono text-[11px] leading-relaxed text-slate-700">
                                                {item.code_submitted}
                                            </pre>
                                        </details>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}
            </section>

            {appealSubmitted ? (
                <div className="mt-4 p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-xs text-emerald-800">
                    ✓ Your technical issue report was delivered to the hiring team. If reconducted, you will receive an update in your dashboard.
                </div>
            ) : null}

            <div className="mt-6 flex flex-wrap gap-2 items-center">
                <Link to="/dashboard" className="btn btn-primary">
                    Return to dashboard
                </Link>
                <Link to={`/applications/${applicationId}`} className="btn btn-outline">
                    View application
                </Link>
                {!appealSubmitted && (
                    <button
                        type="button"
                        onClick={() => setShowAppealModal(true)}
                        className="btn btn-ghost text-xs text-slate-500 hover:text-slate-800"
                    >
                        Report Technical Issue to Recruiter
                    </button>
                )}
            </div>

            {/* Appeal Modal */}
            {showAppealModal && (
                <div className="fixed inset-0 z-50 bg-black/50 backdrop-blur-xs flex items-center justify-center p-4">
                    <div className="bg-white rounded-2xl border border-slate-200 shadow-xl max-w-md w-full p-6 animate-scale-up">
                        <div className="flex justify-between items-center mb-3">
                            <h3 className="text-base font-bold text-slate-900">
                                Report Technical Issue to Recruiter
                            </h3>
                            <button
                                type="button"
                                onClick={() => setShowAppealModal(false)}
                                className="text-slate-400 hover:text-slate-700 text-lg leading-none cursor-pointer"
                            >
                                &times;
                            </button>
                        </div>
                        <p className="text-xs text-slate-600 leading-relaxed mb-4">
                            If you were evicted due to tab switches, experienced a hardware/network glitch, or had a power outage, provide details below. The recruiter can review and reconduct your round.
                        </p>
                        <div className="mb-3">
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Category:
                            </label>
                            <select
                                value={appealType}
                                onChange={(e) => setAppealType(e.target.value)}
                                className="w-full text-xs p-2 border border-slate-300 rounded-lg bg-white outline-none"
                            >
                                <option value="browser_eviction">Evicted by Tab Switch / Focus Limit</option>
                                <option value="connection_loss">Internet Connection Loss / Timeout</option>
                                <option value="camera_hardware">Camera / Microphone Hardware Failure</option>
                                <option value="power_crash">System Crash or Power Loss</option>
                                <option value="other">Other Technical Issue</option>
                            </select>
                        </div>
                        <div className="mb-4">
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Explanation:
                            </label>
                            <textarea
                                value={appealDesc}
                                onChange={(e) => setAppealDesc(e.target.value)}
                                placeholder="Describe what happened..."
                                className="w-full text-xs p-2.5 border border-slate-300 rounded-lg focus:ring-1 focus:ring-slate-900 outline-none resize-none h-24"
                            />
                        </div>
                        <div className="flex justify-end gap-2">
                            <button
                                type="button"
                                onClick={() => setShowAppealModal(false)}
                                className="px-3.5 py-1.5 text-xs font-medium text-slate-700 bg-white border border-slate-300 rounded-lg hover:bg-slate-50 transition cursor-pointer"
                            >
                                Cancel
                            </button>
                            <button
                                type="button"
                                onClick={handleSendAppeal}
                                disabled={submittingAppeal || !appealDesc.trim()}
                                className="px-4 py-1.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 disabled:opacity-50 rounded-lg transition cursor-pointer"
                            >
                                {submittingAppeal ? 'Submitting...' : 'Send Report to Recruiter'}
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

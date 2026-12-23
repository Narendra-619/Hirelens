import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { useProctoring } from '../proctoring';
import { ProctorDebugOverlay } from '../proctoring/components/ProctorDebugOverlay';
import { CandidateProctorIndicator, CANDIDATE_PROCTORING_CONSENT_TEXT } from '../components/CandidateProctorIndicator';
import { applicationDetail, submitHRAttempt, startHRAttempt, submitHRAnswer, fetchHRQuestions, fetchAttemptAnswers, verifyAudioCalibration } from '../api';
import AudioTrackPlayer from '../components/AudioTrackPlayer';
import { ConfirmModal } from '../components/Modal';
import { useDocumentTitle } from '../lib/useDocumentTitle';
import {
    classifyPracticeEvaluation,
    describeAnswerUploadError,
    isAcceptedAnswerResponse,
    isPracticeQuestion,
    loadRound3Interview,
    resolveRecordedDuration,
    shouldAutoAdvanceOnTimer,
    shouldAutoRecordQuestion,
    syncMediaRecorderPause,
} from '../lib/round3Interview';
import {
    PRACTICE_CHECK_WAIT_MS,
    UPLOAD_FAILED,
    failedUploadIds,
    formatFinalSavingProgress,
    formatQuestionSavingChip,
    formatUploadStatus,
    isRetryableUploadError,
    markUploadFailed,
    markUploadPending,
    markUploadSaved,
    shouldWarnBeforeUnload,
    summarizeUploads,
    uploadRetryDelayMs,
} from '../lib/round3UploadQueue';
import captureQueue, {
    createClientAnswerId,
    reconcileLocalCaptures,
} from '../lib/round3CaptureQueue';

// The calibration sentence needs roughly 4 seconds at a normal pace. Six
// seconds leaves room for a slower delivery so the clip never cuts off before
// the final word; the recorder stops on its own when this elapses.
const CALIBRATION_RECORDING_SECONDS = 6;
const CALIBRATION_RECORDING_MS = CALIBRATION_RECORDING_SECONDS * 1000;

export default function CandidateHRInterview() {
    useDocumentTitle('Round 3 AI HR Interview');
    const { id: applicationId } = useParams();
    const navigate = useNavigate();

    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState('');
    const [submitError, setSubmitError] = useState('');
    const [answerUploadFailed, setAnswerUploadFailed] = useState(false);
    const [application, setApplication] = useState(null);
    const [attemptId, setAttemptId] = useState(null);
    const [consentGiven, setConsentGiven] = useState(false);
    const [consentTimestamp, setConsentTimestamp] = useState(null);
    const [step, setStep] = useState('precheck'); // 'precheck' | 'interview'

    // Diagnostics / Pre-check states
    const [mediaStream, setMediaStream] = useState(null);
    const [permissionError, setPermissionError] = useState('');
    const [micVolume, setMicVolume] = useState(0);
    const [lightingQuality, setLightingQuality] = useState('Checking...');

    // Interview flow
    const [questions, setQuestions] = useState([
        { id: 'q0', prompt: 'Please introduce yourself briefly and explain what excites you about this role. (Practice - unscored)', isPractice: true },
        { id: 'q1', prompt: 'Give a 90-second professional overview of your background, key technical strengths, and achievements.', isPractice: false },
        { id: 'q2', prompt: 'Describe a challenging project or conflict you faced in a technical team. What was your role and the outcome?', isPractice: false },
        { id: 'q3', prompt: 'Tell me about a time you had to deliver with tight deadlines and ambiguous requirements. How did you prioritize?', isPractice: false },
        { id: 'q4', prompt: 'Describe a situation where a technical deployment or design failed. What did you learn and how did you adapt?', isPractice: false },
        { id: 'q5', prompt: 'Where do you see your career in 2-3 years, and how does this role align with your personal growth?', isPractice: false },
    ]);
    const [currentQuestionIndex, setCurrentQuestionIndex] = useState(0);
    const [isRecording, setIsRecording] = useState(false);
    const [timerSeconds, setTimerSeconds] = useState(90);
    const [submittingAnswer, setSubmittingAnswer] = useState(false);
    const [finalSubmitting, setFinalSubmitting] = useState(false);
    const [submitProgress, setSubmitProgress] = useState('');
    const [isOffline, setIsOffline] = useState(
        typeof navigator !== 'undefined' ? !navigator.onLine : false
    );
    const [showSubmitEscape, setShowSubmitEscape] = useState(false);
    const submitCancelledRef = useRef(false);
    // Background uploads for scored questions. A scored answer advances as
    // soon as the clip is captured; these states drive the non-blocking
    // "saving" chip and the blocking failure banner.
    const [uploadStates, setUploadStates] = useState({});

    // Voice speech verification test in pre-check
    const [voiceVerified, setVoiceVerified] = useState(false);
    const [voiceTesting, setVoiceTesting] = useState(false);
    const [voiceHeardText, setVoiceHeardText] = useState('');
    const [calibrationStep, setCalibrationStep] = useState('idle'); // 'idle' | 'noise' | 'speaking' | 'playback'
    const [ambientNoiseQuality, setAmbientNoiseQuality] = useState(null);
    const [testAudioUrl, setTestAudioUrl] = useState(null);
    const [clarityConfirmed, setClarityConfirmed] = useState(false);
    const [calibrationSecondsLeft, setCalibrationSecondsLeft] = useState(0);
    const TEST_SENTENCE = "I am ready for the interview and my microphone is working clearly.";

    // Fullscreen exit warning & auto-switch modal
    const [showFullscreenWarning, setShowFullscreenWarning] = useState(false);
    const [showLeaveModal, setShowLeaveModal] = useState(false);
    const hasLeftRef = useRef(false);

    // Audio recording ref
    const mediaRecorderRef = useRef(null);
    const audioChunksRef = useRef([]);
    const audioCtxRef = useRef(null);
    const selectedMimeTypeRef = useRef('audio/webm');
    const uploadedAnswersRef = useRef(new Set());
    const isTransitioningRef = useRef(false);
    // In-memory mirror of the durable IndexedDB capture queue, keyed by
    // question id. Every entry carries its own clientAnswerId so a stale
    // in-flight upload can never be applied to a newer re-recording.
    const pendingUploadsRef = useRef({});
    const uploadStatesRef = useRef({});
    uploadStatesRef.current = uploadStates;
    const uploaderRunningRef = useRef(false);
    const uploaderHaltedRef = useRef(false);
    const uploaderHaltMessageRef = useRef('');
    const uploaderWakeRef = useRef(null);
    const uploaderBackoffRef = useRef(false);
    const uploadRetryCountRef = useRef({});
    const uploadWaitersRef = useRef({});
    const queueWaitersRef = useRef(new Set());
    const mountedRef = useRef(true);
    const attemptIdRef = useRef(attemptId);
    attemptIdRef.current = attemptId;
    // When a candidate jumps back to re-record a failed answer, remember where
    // they were so saving it returns them to that question instead of walking
    // through the already-saved answers in between.
    const reRecordReturnIndexRef = useRef(null);
    // Monotonic recorder generation. Events from a stopped recorder must never
    // leak into the next answer.
    const recordingSessionRef = useRef(0);
    const recordingStartedAtRef = useRef(null);
    // Freeze the measured duration when a recording stops. Retrying an upload
    // must reuse that duration instead of measuring the elapsed retry time,
    // which would inflate WPM and change the evaluation.
    const recordedDurationRef = useRef(null);
    const micVolumeRef = useRef(0);
    const selectedDeviceIdRef = useRef('');
    const startRecordingTimeoutRef = useRef(null);
    const recordingStartPromiseRef = useRef(null);
    const mediaGenerationRef = useRef(0);
    const stepRef = useRef(step);
    stepRef.current = step;
    const timerExpiryTriggeredForRef = useRef(null);
    const handleNextQuestionRef = useRef(null);
    const [micWarning, setMicWarning] = useState(false);
    const [audioDevices, setAudioDevices] = useState([]);
    const [activeMicLabel, setActiveMicLabel] = useState('');
    const [selectedDeviceId, setSelectedDeviceId] = useState('');

    const currentQuestion = questions[currentQuestionIndex];
    const uploadSummary = summarizeUploads(uploadStates);
    const failedUploadQuestions = failedUploadIds(uploadStates);
    const currentQuestionFailed =
        uploadStates[currentQuestion?.id]?.status === UPLOAD_FAILED;

    // In-browser Proctoring Hook
    const {
        videoRef,
        canvasRef,
        setActive: setProctorActive,
        proctorDegraded,
        proctorDegradedReason,
        emitDirectEvent,
        simulateEvent,
        debugInfo,
        flushEvents,
        isDebugMode,
    } = useProctoring(attemptId, {
        isActive: step === 'interview',
        currentQuestionId: currentQuestion?.id,
        enableDebug: false,
    });

    // Helper to reliably bind video DOM element to mediaStream on mount/update
    const bindVideoRef = (el) => {
        videoRef.current = el;
        if (el && mediaStream && el.srcObject !== mediaStream) {
            el.srcObject = mediaStream;
            el.onloadedmetadata = () => {
                el.play().catch(() => {});
            };
            el.play().catch(() => {});
        }
    };

    // 1. Load application and resolve the attempt through /start.
    //
    // The attempt row returned by applicationDetail can be stale (for example
    // after a recruiter reconduct abandoned it). /start is the source of truth:
    // it resumes an active attempt, opens a fresh one after a reconduct, or
    // refuses a disqualified round. Questions are fetched only after /start
    // succeeds, because the served set belongs to the resolved attempt.
    useEffect(() => {
        let mounted = true;
        setLoading(true);
        setLoadError('');

        loadRound3Interview({
            applicationId,
            fetchApplicationDetail: applicationDetail,
            startAttempt: startHRAttempt,
            fetchQuestions: fetchHRQuestions,
            fetchAnswers: fetchAttemptAnswers,
        })
            .then(async (result) => {
                if (!mounted) return;
                setApplication(result.application || null);
                if (result.completed) {
                    // The round was already submitted. Evaluation runs on the
                    // dashboard, so send the candidate there instead of
                    // rendering a second completion screen.
                    navigate('/dashboard', { replace: true });
                    setLoading(false);
                    return;
                }

                const resolvedAttemptId = result.attemptId;
                const answeredIds = new Set(result.answeredQuestionIds || []);
                // Purge temporary IndexedDB captures from prior/abandoned attempts
                // or pre-reconduct fallback timestamps before reconciling.
                try {
                    if (typeof captureQueue.clearStaleForInterview === 'function') {
                        await captureQueue.clearStaleForInterview({
                            applicationId,
                            activeAttemptId: resolvedAttemptId,
                            reconductedAt: result.reconductedAt || null,
                        });
                    }
                } catch (purgeErr) {
                    console.warn('Could not purge stale Round 3 captures:', purgeErr);
                }
                // Reconcile any clips persisted in IndexedDB before a reload.
                // Accepted clips are dropped from the queue, silent clips ask
                // for a re-record, and unsent clips resume uploading.
                let localCaptures = [];
                try {
                    localCaptures = await captureQueue.list(resolvedAttemptId);
                } catch (queueErr) {
                    console.warn('Could not read local Round 3 capture queue:', queueErr);
                }
                if (!mounted) return;

                const { pending, resolved } = reconcileLocalCaptures(
                    localCaptures,
                    result.answers || []
                );
                const nextPending = {};
                const nextUploadStates = {};
                pending.forEach((capture) => {
                    const qId = String(capture.questionId || capture.qId || '');
                    if (!qId) return;
                    nextPending[qId] = { ...capture, qId };
                    nextUploadStates[qId] = { status: UPLOAD_PENDING };
                });
                resolved.forEach(({ capture, action }) => {
                    const qId = String(capture.questionId || capture.qId || '');
                    if (!qId) return;
                    const clientAnswerId = capture.clientAnswerId;
                    void captureQueue
                        .removeIfMatch(resolvedAttemptId, qId, clientAnswerId)
                        .catch(() => {});
                    if (action === 'accepted') {
                        answeredIds.add(qId);
                        nextUploadStates[qId] = { status: UPLOAD_SAVED };
                    } else {
                        answeredIds.delete(qId);
                        nextUploadStates[qId] = {
                            status: UPLOAD_FAILED,
                            error: capture.isPractice
                                ? "We didn't hear any speech for the practice question — check your mic and record again."
                                : "We didn't hear any speech for this answer — please record it again.",
                            needsRerecord: true,
                        };
                    }
                });

                pendingUploadsRef.current = nextPending;
                uploadedAnswersRef.current = answeredIds;
                if (Object.keys(nextUploadStates).length > 0) {
                    setUploadStates(nextUploadStates);
                }
                setAttemptId(resolvedAttemptId);
                attemptIdRef.current = resolvedAttemptId;
                setQuestions(result.questions);

                // Resume at the first question that is neither saved on the
                // server nor waiting in the local durable queue, so a stored
                // clip is never overwritten by a fresh auto-recording.
                const resumeIndex = result.questions.findIndex((question, index) => {
                    const questionId = String(question?.id || `q${index}`);
                    return (
                        !answeredIds.has(questionId) &&
                        !nextPending[questionId]
                    );
                });
                setCurrentQuestionIndex(
                    resumeIndex >= 0
                        ? resumeIndex
                        : Math.max(0, result.questions.length - 1)
                );
                setTimerSeconds(90);
                setLoading(false);
                if (Object.keys(nextPending).length > 0) {
                    void startUploader();
                }
            })
            .catch((err) => {
                if (!mounted) return;
                setLoadError(
                    err?.message ||
                    'Could not load this interview. Please refresh the page or return to your dashboard.'
                );
                setLoading(false);
            });

        return () => {
            mounted = false;
        };
    }, [applicationId]);

    // 2. Request user media for precheck
    const activeStreamRef = useRef(null);

    const attachAudioAnalyser = useCallback((stream, generation) => {
        if (!stream || typeof stream.getAudioTracks !== 'function') return;
        const liveAudioTracks = stream.getAudioTracks().filter((t) => t.readyState === 'live');
        if (liveAudioTracks.length === 0) return;

        if (audioCtxRef.current) {
            try {
                audioCtxRef.current.close().catch(() => {});
            } catch {
                /* audio context already closed */
            }
            audioCtxRef.current = null;
        }

        const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
        if (!AudioContextCtor) return;
        const audioCtx = new AudioContextCtor();
        audioCtxRef.current = audioCtx;
        const analyser = audioCtx.createAnalyser();
        analyser.fftSize = 256;
        const source = audioCtx.createMediaStreamSource(stream);
        source.connect(analyser);

        const dataArray = new Uint8Array(analyser.frequencyBinCount);
        const checkVolume = () => {
            if (mediaGenerationRef.current !== generation) return;
            if (!activeStreamRef.current) return;
            if (audioCtxRef.current !== audioCtx) return;
            if (audioCtx.state === 'suspended') {
                audioCtx.resume().catch(() => {});
            }
            analyser.getByteFrequencyData(dataArray);
            let sum = 0;
            for (let i = 0; i < dataArray.length; i++) {
                sum += dataArray[i];
            }
            const avg = sum / dataArray.length;
            const level = Math.min(100, Math.round((avg / 128) * 100));
            setMicVolume(level);
            micVolumeRef.current = level;
            requestAnimationFrame(checkVolume);
        };
        checkVolume();
    }, []);

    const initMedia = useCallback(async () => {
        setPermissionError('');
        // Generation token: concurrent calls (React StrictMode double-mount,
        // rapid mic switching) must not leave a second live stream or let a
        // stale permission failure overwrite the active media state.
        const generation = mediaGenerationRef.current + 1;
        mediaGenerationRef.current = generation;

        const previousStream = activeStreamRef.current;
        activeStreamRef.current = null;
        if (previousStream) {
            try {
                previousStream.getTracks().forEach((t) => t.stop());
            } catch {
                /* stream already stopped */
            }
        }
        const previousCtx = audioCtxRef.current;
        audioCtxRef.current = null;
        if (previousCtx) {
            try {
                previousCtx.close().catch(() => {});
            } catch {
                /* audio context already closed */
            }
        }

        let stream = null;
        const audioConstraints = {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            sampleRate: { ideal: 48000 },
            channelCount: { ideal: 1 },
            ...(selectedDeviceIdRef.current ? { deviceId: { exact: selectedDeviceIdRef.current } } : {}),
        };
        try {
            try {
                stream = await navigator.mediaDevices.getUserMedia({
                    video: {
                        width: { ideal: 1280 },
                        height: { ideal: 720 },
                        facingMode: 'user',
                    },
                    audio: audioConstraints,
                });
            } catch (constraintErr) {
                // Fallback if 720p ideal is overconstrained or rejected
                stream = await navigator.mediaDevices.getUserMedia({
                    video: true,
                    audio: audioConstraints,
                });
            }

            if (mediaGenerationRef.current !== generation) {
                // A newer initMedia call or unmount superseded this request.
                stream.getTracks().forEach((t) => t.stop());
                return;
            }

            activeStreamRef.current = stream;
            setMediaStream(stream);

            // Ensure all audio tracks are explicitly active
            stream.getAudioTracks().forEach((track) => {
                track.enabled = true;
            });

            // Track the active microphone label and enumerate available inputs.
            try {
                const activeTrack = stream.getAudioTracks()[0];
                const settings = activeTrack && activeTrack.getSettings ? activeTrack.getSettings() : {};
                if (settings && settings.deviceId) {
                    selectedDeviceIdRef.current = settings.deviceId;
                    setSelectedDeviceId(settings.deviceId);
                }
                const devices = await navigator.mediaDevices.enumerateDevices();
                if (mediaGenerationRef.current !== generation) return;
                const inputs = devices.filter((d) => d.kind === 'audioinput');
                setAudioDevices(inputs);
                const activeId = (settings && settings.deviceId) || selectedDeviceIdRef.current;
                const match = inputs.find((d) => d.deviceId === activeId) || inputs[0];
                if (match) setActiveMicLabel(match.label || 'Default microphone');
            } catch (devErr) {
                console.warn('Could not enumerate microphones:', devErr);
            }

            if (mediaGenerationRef.current !== generation) return;

            attachAudioAnalyser(stream, generation);
        } catch (err) {
            if (stream) {
                try {
                    stream.getTracks().forEach((t) => t.stop());
                } catch {
                    /* stream already stopped */
                }
            }
            if (mediaGenerationRef.current !== generation) return;
            console.warn('getUserMedia error:', err);
            if (err?.name === 'NotReadableError' || err?.name === 'TrackStartError') {
                setPermissionError(
                    'Camera or microphone is already in use by another application or browser tab. Please close any other camera tabs and click Retry Connection.'
                );
            } else if (err?.name === 'NotAllowedError' || err?.name === 'PermissionDeniedError') {
                setPermissionError(
                    'Camera and Microphone permissions were denied. Please allow camera and mic permissions in your browser address bar and click Retry Connection.'
                );
            } else if (err?.name === 'NotFoundError' || err?.name === 'DevicesNotFoundError') {
                setPermissionError(
                    'No camera or microphone found. Please connect your webcam/mic and click Retry Connection.'
                );
            } else {
                setPermissionError(
                    `Camera/mic access error (${err?.name || 'Unavailable'}). Please check device permissions and click Retry Connection.`
                );
            }
        }
    }, [attachAudioAnalyser]);

    // Switches the active microphone by re-acquiring media with the chosen device.
    const switchMicrophone = useCallback(async (deviceId) => {
        if (!deviceId || deviceId === selectedDeviceIdRef.current) return;
        selectedDeviceIdRef.current = deviceId;
        setSelectedDeviceId(deviceId);
        await initMedia();
    }, [initMedia]);

    useEffect(() => {
        initMedia();
        return () => {
            // Invalidate any in-flight getUserMedia request and analyzer loop.
            mediaGenerationRef.current += 1;
            if (activeStreamRef.current) {
                activeStreamRef.current.getTracks().forEach((track) => track.stop());
                activeStreamRef.current = null;
            }
            if (audioCtxRef.current) {
                try {
                    audioCtxRef.current.close().catch(() => {});
                } catch {
                    /* audio context already closed */
                }
                audioCtxRef.current = null;
            }
        };
    }, [initMedia]);

    // 2b. React to camera & microphone mute, disconnect, and device changes (R3-06).
    useEffect(() => {
        if (!mediaStream) return;
        const audioTracks = mediaStream.getAudioTracks();
        const videoTracks = mediaStream.getVideoTracks();
        const onAudioEnded = () => {
            setPermissionError('Your microphone disconnected. Please reconnect it and click Retry Connection.');
            if (stepRef.current === 'interview') {
                emitDirectEvent('PERMISSION_LOST', { device: 'microphone', reason: 'audio_track_ended' });
            }
        };
        const onVideoEnded = () => {
            setPermissionError('Your camera disconnected. Please reconnect it and click Retry Connection.');
            if (stepRef.current === 'interview') {
                emitDirectEvent('PERMISSION_LOST', { device: 'camera', reason: 'video_track_ended' });
            }
        };
        const onMute = () => setMicWarning(true);
        const onUnmute = () => setMicWarning(false);
        audioTracks.forEach((t) => {
            t.onended = onAudioEnded;
            t.onmute = onMute;
            t.onunmute = onUnmute;
        });
        videoTracks.forEach((t) => {
            t.onended = onVideoEnded;
        });
        const onDeviceChange = () => {
            navigator.mediaDevices.enumerateDevices()
                .then((devices) => setAudioDevices(devices.filter((d) => d.kind === 'audioinput')))
                .catch(() => {});
        };
        if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
            navigator.mediaDevices.addEventListener('devicechange', onDeviceChange);
        }
        return () => {
            audioTracks.forEach((t) => { t.onended = null; t.onmute = null; t.onunmute = null; });
            videoTracks.forEach((t) => { t.onended = null; });
            if (navigator.mediaDevices && navigator.mediaDevices.removeEventListener) {
                navigator.mediaDevices.removeEventListener('devicechange', onDeviceChange);
            }
        };
    }, [mediaStream, emitDirectEvent]);

    // 3. Keep video elements connected to media stream across re-renders and step changes
    useEffect(() => {
        const video = videoRef.current;
        if (video && mediaStream) {
            if (video.srcObject !== mediaStream) {
                video.srcObject = mediaStream;
            }
            video.onloadedmetadata = () => {
                video.play().catch(() => {});
            };
            video.play().catch(() => {});
        }
    }, [mediaStream, loading, step]);

    // 4. Live Video Lighting Analysis
    useEffect(() => {
        if (!mediaStream) return;
        const interval = setInterval(() => {
            const video = videoRef.current;
            if (video && video.readyState >= 2 && !video.paused) {
                try {
                    const canvas = document.createElement('canvas');
                    canvas.width = 32;
                    canvas.height = 32;
                    const ctx = canvas.getContext('2d');
                    if (ctx) {
                        ctx.drawImage(video, 0, 0, 32, 32);
                        const imgData = ctx.getImageData(0, 0, 32, 32).data;
                        let brightnessSum = 0;
                        for (let i = 0; i < imgData.length; i += 4) {
                            brightnessSum += (imgData[i] * 0.299 + imgData[i + 1] * 0.587 + imgData[i + 2] * 0.114);
                        }
                        const avg = brightnessSum / (imgData.length / 4);
                        if (avg < 40) {
                            setLightingQuality('Dim / Low Light');
                        } else if (avg > 220) {
                            setLightingQuality('Overexposed');
                        } else {
                            setLightingQuality('Optimal Lighting');
                        }
                    }
                } catch {
                    // Non-fatal
                }
            }
        }, 1000);
        return () => clearInterval(interval);
    }, [mediaStream]);

    // 5. Automatic Fullscreen Enforcement & Warning
    useEffect(() => {
        const handleFullscreenChange = () => {
            if (step === 'interview') {
                if (!document.fullscreenElement) {
                    setShowFullscreenWarning(true);
                    // Automatic recovery: attempt to immediately re-enter fullscreen
                    try {
                        if (document.documentElement.requestFullscreen) {
                            document.documentElement.requestFullscreen().catch(() => {});
                        }
                    } catch {
                        // User gesture needed
                    }
                } else {
                    setShowFullscreenWarning(false);
                }
            }
        };

        document.addEventListener('fullscreenchange', handleFullscreenChange);
        return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
    }, [step]);

    const reenterFullscreen = async () => {
        try {
            if (document.documentElement.requestFullscreen) {
                await document.documentElement.requestFullscreen();
            }
        } catch {
            // Non-fatal
        }
        setShowFullscreenWarning(false);
    };

    // Visible countdown for the calibration clip so the candidate knows the
    // recording is still running and how long is left.
    useEffect(() => {
        if (calibrationStep !== 'speaking' || !voiceTesting) {
            setCalibrationSecondsLeft(0);
            return undefined;
        }
        setCalibrationSecondsLeft(CALIBRATION_RECORDING_SECONDS);
        const id = setInterval(() => {
            setCalibrationSecondsLeft((prev) => (prev > 0 ? prev - 1 : 0));
        }, 1000);
        return () => clearInterval(id);
    }, [calibrationStep, voiceTesting]);

    // 6. Interactive 3-Stage Audio Calibration Gate: Noise Floor -> Voice Clarity -> Playback Self-Check
    const runVoiceTest = () => {
        setVoiceTesting(true);
        setVoiceVerified(false);
        setClarityConfirmed(false);
        setTestAudioUrl((prev) => {
            if (prev) URL.revokeObjectURL(prev);
            return null;
        });
        setCalibrationStep('noise');
        setVoiceHeardText('Sampling ambient room noise for 2 seconds (please stay silent)...');

        let noiseSamples = [];
        const noiseInterval = setInterval(() => {
            noiseSamples.push(micVolume);
        }, 150);

        setTimeout(() => {
            clearInterval(noiseInterval);
            const avgNoise = noiseSamples.length > 0 ? (noiseSamples.reduce((a, b) => a + b, 0) / noiseSamples.length) : 0;
            const isQuiet = avgNoise < 22;
            setAmbientNoiseQuality(isQuiet ? 'quiet' : 'moderate');

            // Move to stage 2: speak the calibration phrase and record a
            // clip long enough for the whole sentence.
            setCalibrationStep('speaking');
            setVoiceHeardText('Noise measured. Please speak the calibration sentence into your mic now...');

            let recordedTestChunks = [];
            let testRecorder = null;
            try {
                const currStream = activeStreamRef.current || mediaStream;
                const audioTracks = currStream ? currStream.getAudioTracks().filter((t) => t.readyState === 'live') : [];
                if (audioTracks.length > 0) {
                    const testStream = new MediaStream(audioTracks);
                    const preferredMime = selectedMimeTypeRef.current || 'audio/webm';
                    if (typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(preferredMime)) {
                        try {
                            testRecorder = new MediaRecorder(testStream, {
                                audioBitsPerSecond: 128000,
                                mimeType: preferredMime,
                            });
                        } catch {
                            testRecorder = new MediaRecorder(testStream, { audioBitsPerSecond: 128000 });
                        }
                    } else {
                        testRecorder = new MediaRecorder(testStream, { audioBitsPerSecond: 128000 });
                    }
                    testRecorder.ondataavailable = (e) => {
                        if (e.data && e.data.size > 0) recordedTestChunks.push(e.data);
                    };
                    testRecorder.start(250);
                }
            } catch (recErr) {
                console.warn('Could not start test audio snippet recorder:', recErr);
                testRecorder = null;
            }

            const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
            let recognition = null;
            if (SpeechRec) {
                try {
                    recognition = new SpeechRec();
                    recognition.continuous = false;
                    recognition.lang = 'en-US';
                    recognition.onresult = (e) => {
                        const text = Array.from(e.results).map((r) => r[0].transcript).join(' ');
                        setVoiceHeardText(text);
                    };
                    recognition.start();
                } catch {
                    /* speech recognition unavailable */
                }
            }

            setTimeout(() => {
                if (recognition) {
                    try {
                        recognition.stop();
                    } catch {
                        /* recognition already stopped */
                    }
                }
                if (testRecorder && testRecorder.state === 'recording') {
                    testRecorder.onstop = async () => {
                        if (recordedTestChunks.length > 0) {
                            const recordedType =
                                (testRecorder.mimeType || selectedMimeTypeRef.current || 'audio/webm')
                                    .split(';')[0] || 'audio/webm';
                            const blob = new Blob(recordedTestChunks, { type: recordedType });
                            setTestAudioUrl(URL.createObjectURL(blob));
                            setVoiceHeardText('Verifying microphone signal and speech clarity with backend...');
                            try {
                                const resp = await verifyAudioCalibration(blob, TEST_SENTENCE);
                                if (resp && resp.is_clear) {
                                    setVoiceVerified(true);
                                    setClarityConfirmed(true);
                                    setVoiceHeardText(
                                        `✓ Audio Verified! Detected: "${resp.transcript}" (Clarity: ${resp.clarity_score}%) - Loud & clear!`
                                    );
                                } else {
                                    setVoiceVerified(false);
                                    setClarityConfirmed(false);
                                    setVoiceHeardText(
                                        `⚠️ Audio clarity check: ${resp?.message || 'Speech inaudible'}. Detected: "${resp?.transcript || 'None'}"`
                                    );
                                }
                            } catch (verErr) {
                                console.warn('Backend audio verification failed:', verErr);
                                setVoiceVerified(false);
                                setClarityConfirmed(false);
                                setVoiceHeardText(
                                    `⚠️ ${verErr?.message || 'We could not verify your microphone with the server.'} Please click "Re-run Audio Calibration" to try again.`
                                );
                            } finally {
                                setVoiceTesting(false);
                                setCalibrationStep('playback');
                            }
                        } else {
                            setVoiceTesting(false);
                            setCalibrationStep('playback');
                            setVoiceHeardText('No audio was recorded. Please check that your microphone is unmuted and try the calibration again.');
                        }
                    };
                    testRecorder.stop();
                } else {
                    setVoiceTesting(false);
                    setCalibrationStep('playback');
                    setVoiceHeardText('Could not start the calibration recording. Please check your microphone and try again.');
                }
            }, CALIBRATION_RECORDING_MS);
        }, 2000);
    };

    // 7. Question timer countdown (starts immediately when step === 'interview')
    const timerPaused =
        step !== 'interview' || micWarning || submittingAnswer || finalSubmitting || timerSeconds <= 0;
    useEffect(() => {
        if (timerSeconds > 0) {
            timerExpiryTriggeredForRef.current = null;
        }
    }, [timerSeconds]);

    useEffect(() => {
        if (timerPaused) return undefined;
        const timer = setInterval(() => {
            setTimerSeconds((prev) => (prev <= 1 ? 0 : prev - 1));
        }, 1000);
        return () => {
            clearInterval(timer);
        };
    }, [timerPaused, currentQuestionIndex]);

    // Synchronize MediaRecorder pause/resume whenever mic/permission interruptions pause the timer (R3-06).
    useEffect(() => {
        if (step !== 'interview' || !isRecording) return;
        syncMediaRecorderPause(
            mediaRecorderRef.current,
            Boolean(micWarning || permissionError || submittingAnswer || finalSubmitting)
        );
    }, [step, isRecording, micWarning, permissionError, submittingAnswer, finalSubmitting]);

    // Automatically advance to next question when timer expires
    useEffect(() => {
        if (
            !shouldAutoAdvanceOnTimer({
                step,
                timerSeconds,
                currentQuestionIndex,
                lastTriggeredIndex: timerExpiryTriggeredForRef.current,
                submittingAnswer: submittingAnswer || finalSubmitting,
                isTransitioning: isTransitioningRef.current,
            })
        ) {
            return;
        }
        timerExpiryTriggeredForRef.current = currentQuestionIndex;
        handleNextQuestionRef.current?.({ fromTimer: true });
    }, [step, timerSeconds, currentQuestionIndex, submittingAnswer, finalSubmitting]);

    // 7b. Dead-microphone detection: if the mic sits at the noise floor for
    // the first few seconds of an answer, warn the candidate and pause the
    // countdown until the level rises or they fix the device.
    useEffect(() => {
        if (step !== 'interview' || !isRecording) {
            setMicWarning(false);
            return;
        }
        let silentTicks = 0;
        const id = setInterval(() => {
            const startedAt = recordingStartedAtRef.current || 0;
            const elapsed = startedAt ? (performance.now() - startedAt) / 1000 : 999;
            if (elapsed <= 6 && micVolumeRef.current <= 3) {
                silentTicks += 1;
                if (silentTicks >= 4) setMicWarning(true);
            } else if (micVolumeRef.current > 3) {
                silentTicks = 0;
                setMicWarning(false);
            }
        }, 1000);
        return () => clearInterval(id);
    }, [step, isRecording, currentQuestionIndex]);

    const cancelScheduledRecording = useCallback(() => {
        if (startRecordingTimeoutRef.current) {
            clearTimeout(startRecordingTimeoutRef.current);
            startRecordingTimeoutRef.current = null;
        }
    }, []);

    useEffect(() => () => cancelScheduledRecording(), [cancelScheduledRecording]);

    // 8. In-browser audio recording for candidate response
    const startAudioRecording = async () => {
        cancelScheduledRecording();
        if (stepRef.current !== 'interview') return;
        // A fresh recording clears the frozen retry duration and any upload
        // failure state. The previous clip's chunks are discarded below.
        recordedDurationRef.current = null;
        setAnswerUploadFailed(false);
        // Stop any existing recorder and discard its chunks to prevent stale events
        if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
            try {
                mediaRecorderRef.current.stop();
            } catch {
                /* recorder already stopped */
            }
        }
        mediaRecorderRef.current = null;
        audioChunksRef.current = [];
        recordingSessionRef.current += 1; // bump session ID to ignore stale ondataavailable events
        const currentSession = recordingSessionRef.current;

        const start = (async () => {
            try {
                if (audioCtxRef.current && audioCtxRef.current.state === 'suspended') {
                    await audioCtxRef.current.resume().catch(() => {});
                }
                if (recordingSessionRef.current !== currentSession || stepRef.current !== 'interview') {
                    return;
                }
                let stream = activeStreamRef.current || mediaStream;
                let audioTracks = stream ? stream.getAudioTracks().filter((t) => t.readyState === 'live') : [];
                // If audio track was stopped, ended, or missing, reacquire microphone directly
                if (audioTracks.length === 0) {
                    try {
                        const micStream = await navigator.mediaDevices.getUserMedia({
                            audio: {
                                echoCancellation: true,
                                noiseSuppression: true,
                                autoGainControl: true,
                                sampleRate: { ideal: 48000 },
                                channelCount: { ideal: 1 },
                                ...(selectedDeviceIdRef.current
                                    ? { deviceId: { ideal: selectedDeviceIdRef.current } }
                                    : {}),
                            },
                        });
                        if (recordingSessionRef.current !== currentSession || stepRef.current !== 'interview') {
                            micStream.getTracks().forEach((t) => t.stop());
                            return;
                        }
                        const newAudioTracks = micStream.getAudioTracks();
                        if (stream) {
                            newAudioTracks.forEach((t) => stream.addTrack(t));
                        } else {
                            stream = micStream;
                            activeStreamRef.current = stream;
                            setMediaStream(stream);
                        }
                        attachAudioAnalyser(stream, mediaGenerationRef.current);
                        audioTracks = newAudioTracks;
                    } catch (micErr) {
                        console.warn('Could not re-acquire mic stream:', micErr);
                        if (recordingSessionRef.current === currentSession) {
                            setIsRecording(false);
                            setMicWarning(true);
                            setSubmitError(
                                'Could not access your microphone. Check that it is connected and allowed in your browser, then click Record Again.'
                            );
                        }
                        return;
                    }
                }
                if (recordingSessionRef.current !== currentSession || stepRef.current !== 'interview') {
                    return;
                }
                if (audioTracks.length === 0) {
                    console.warn('No active audio tracks available for recording');
                    setIsRecording(false);
                    setMicWarning(true);
                    setSubmitError(
                        'Could not access your microphone. Check that it is connected and allowed in your browser, then click Record Again.'
                    );
                    return;
                }
                audioTracks.forEach((t) => {
                    t.enabled = true;
                });
                // Extract pure audio stream to prevent video track MIME-type collision
                const audioOnlyStream = new MediaStream(audioTracks);
                let options = {
                    audioBitsPerSecond: 128000,
                };
                if (typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported) {
                    if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
                        options.mimeType = 'audio/webm;codecs=opus';
                        selectedMimeTypeRef.current = 'audio/webm';
                    } else if (MediaRecorder.isTypeSupported('audio/webm')) {
                        options.mimeType = 'audio/webm';
                        selectedMimeTypeRef.current = 'audio/webm';
                    } else if (MediaRecorder.isTypeSupported('audio/mp4')) {
                        options.mimeType = 'audio/mp4';
                        selectedMimeTypeRef.current = 'audio/mp4';
                    } else {
                        selectedMimeTypeRef.current = 'audio/webm';
                    }
                } else {
                    selectedMimeTypeRef.current = 'audio/webm';
                }
                let recorder;
                try {
                    recorder = new MediaRecorder(audioOnlyStream, options);
                } catch {
                    recorder = new MediaRecorder(audioOnlyStream);
                }
                if (recorder.mimeType) {
                    selectedMimeTypeRef.current = recorder.mimeType.split(';')[0] || selectedMimeTypeRef.current;
                }
                recorder.ondataavailable = (e) => {
                    // Only record chunks from this recording session; ignore stale events from previous sessions
                    if (e.data && e.data.size > 0 && recordingSessionRef.current === currentSession) {
                        audioChunksRef.current.push(e.data);
                    }
                };
                recorder.start(250); // 250ms chunks for rapid buffering
                mediaRecorderRef.current = recorder;
                recordingStartedAtRef.current = performance.now();
                setIsRecording(true);
            } catch (err) {
                console.warn('Audio recorder initialization fallback:', err);
                if (recordingSessionRef.current === currentSession) {
                    setIsRecording(false);
                    setSubmitError(
                        'Could not start audio recording. Please check your microphone and click Record Again.'
                    );
                }
            }
        })();

        recordingStartPromiseRef.current = start;
        try {
            await start;
        } finally {
            if (recordingStartPromiseRef.current === start) {
                recordingStartPromiseRef.current = null;
            }
        }
    };

    const scheduleStartAudioRecording = () => {
        cancelScheduledRecording();
        startRecordingTimeoutRef.current = setTimeout(() => {
            startRecordingTimeoutRef.current = null;
            void startAudioRecording();
        }, 300);
    };

    const notifyQueueWaiters = () => {
        const waiters = Array.from(queueWaitersRef.current);
        queueWaitersRef.current.clear();
        waiters.forEach((resolve) => {
            try {
                resolve();
            } catch {
                /* ignored */
            }
        });
    };

    const resolveUploadWaiters = (questionId, clientAnswerId, result) => {
        const list = uploadWaitersRef.current[questionId];
        if (!Array.isArray(list) || list.length === 0) return;
        const remaining = [];
        list.forEach((waiter) => {
            if (
                clientAnswerId &&
                waiter.clientAnswerId &&
                waiter.clientAnswerId !== clientAnswerId
            ) {
                remaining.push(waiter);
                return;
            }
            try {
                waiter.resolve(result);
            } catch {
                /* ignored */
            }
        });
        if (remaining.length > 0) {
            uploadWaitersRef.current[questionId] = remaining;
        } else {
            delete uploadWaitersRef.current[questionId];
        }
    };

    /**
     * Waits a bounded time for the practice microphone check. Confirmed speech
     * or silence resolves early; a retryable network error keeps retrying in
     * the background while this wait times out so the candidate can continue.
     */
    const waitForPracticeOutcome = (capture) =>
        new Promise((resolve) => {
            let settled = false;
            let timerId = null;
            const finish = (result) => {
                if (settled) return;
                settled = true;
                if (timerId) {
                    clearTimeout(timerId);
                    timerId = null;
                }
                resolve(result);
            };
            const waiter = {
                clientAnswerId: capture.clientAnswerId,
                resolve: (result) => finish({ ...result, timedOut: false }),
            };
            const list = uploadWaitersRef.current[capture.qId] || [];
            list.push(waiter);
            uploadWaitersRef.current[capture.qId] = list;
            timerId = setTimeout(() => {
                const current = uploadWaitersRef.current[capture.qId] || [];
                const remaining = current.filter((entry) => entry !== waiter);
                if (remaining.length > 0) {
                    uploadWaitersRef.current[capture.qId] = remaining;
                } else {
                    delete uploadWaitersRef.current[capture.qId];
                }
                finish({ ok: true, timedOut: true, outcome: 'timeout' });
            }, PRACTICE_CHECK_WAIT_MS);
        });

    const wakeUploader = (force = false) => {
        if (!force && uploaderBackoffRef.current) return;
        if (force) uploaderBackoffRef.current = false;
        const wake = uploaderWakeRef.current;
        if (wake) {
            uploaderWakeRef.current = null;
            wake();
        }
    };

    const sleepUploader = (delayMs) =>
        new Promise((resolve) => {
            let settled = false;
            let timerId = null;
            const finish = () => {
                if (settled) return;
                settled = true;
                uploaderBackoffRef.current = false;
                if (timerId) {
                    clearTimeout(timerId);
                    timerId = null;
                }
                if (uploaderWakeRef.current === finish) {
                    uploaderWakeRef.current = null;
                }
                resolve();
            };
            uploaderBackoffRef.current = true;
            timerId = setTimeout(finish, Math.max(250, delayMs));
            uploaderWakeRef.current = finish;
        });

    const dropLocalCapture = (currentAttemptId, qId, clientAnswerId) => {
        if (
            pendingUploadsRef.current[qId] &&
            pendingUploadsRef.current[qId].clientAnswerId === clientAnswerId
        ) {
            delete pendingUploadsRef.current[qId];
        }
        delete uploadRetryCountRef.current[clientAnswerId];
        void captureQueue
            .removeIfMatch(currentAttemptId, qId, clientAnswerId)
            .catch(() => {});
    };

    const pickNextUpload = () => {
        const entries = Object.values(pendingUploadsRef.current).filter(Boolean);
        if (entries.length === 0) return null;
        entries.sort((a, b) => {
            const timeDiff = Number(a.createdAt || 0) - Number(b.createdAt || 0);
            if (timeDiff !== 0) return timeDiff;
            return String(a.qId || '').localeCompare(String(b.qId || ''));
        });
        return entries[0];
    };

    const startUploader = async () => {
        if (uploaderRunningRef.current || uploaderHaltedRef.current) return;
        uploaderRunningRef.current = true;
        try {
            while (!uploaderHaltedRef.current && mountedRef.current) {
                const currentAttemptId = attemptIdRef.current;
                if (!currentAttemptId) break;
                const capture = pickNextUpload();
                if (!capture) break;

                const qId = capture.qId || capture.questionId;
                const clientAnswerId = capture.clientAnswerId;
                const isCurrentCapture = () =>
                    pendingUploadsRef.current[qId]?.clientAnswerId === clientAnswerId;

                setUploadStates((prev) => markUploadPending(prev, qId));

                let response;
                try {
                    response = await submitHRAnswer(
                        currentAttemptId,
                        qId,
                        capture.blob,
                        capture.duration,
                        clientAnswerId
                    );
                } catch (ansErr) {
                    // A re-record replaced this clip while it was in flight;
                    // its result must never touch the newer recording.
                    if (!isCurrentCapture()) continue;

                    if (Number(ansErr?.status) === 409) {
                        uploaderHaltedRef.current = true;
                        uploaderHaltMessageRef.current =
                            describeAnswerUploadError(ansErr);
                        setSubmitError(uploaderHaltMessageRef.current);
                        resolveUploadWaiters(qId, clientAnswerId, {
                            ok: false,
                            needsRerecord: true,
                            terminal: true,
                            error: uploaderHaltMessageRef.current,
                        });
                        notifyQueueWaiters();
                        break;
                    }

                    if (isRetryableUploadError(ansErr)) {
                        const failedAttempts = Number(
                            uploadRetryCountRef.current[clientAnswerId] || 0
                        );
                        uploadRetryCountRef.current[clientAnswerId] =
                            failedAttempts + 1;
                        // Backoff is intentionally left in place for the head
                        // capture; a new capture must not bypass it. Practice
                        // waiters stay pending until their bounded timeout.
                        await sleepUploader(uploadRetryDelayMs(failedAttempts));
                        continue;
                    }

                    // Non-retryable 4xx: the clip cannot be accepted as-is.
                    const message = describeAnswerUploadError(ansErr);
                    dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                    uploadedAnswersRef.current.delete(qId);
                    setUploadStates((prev) =>
                        markUploadFailed(prev, qId, message, { needsRerecord: true })
                    );
                    resolveUploadWaiters(qId, clientAnswerId, {
                        ok: false,
                        needsRerecord: true,
                        terminal: true,
                        error: message,
                    });
                    notifyQueueWaiters();
                    continue;
                }

                if (
                    attemptIdRef.current !== currentAttemptId ||
                    !isCurrentCapture()
                ) {
                    continue;
                }

                const evaluation = response?.evaluation || {};
                const status = String(evaluation.evaluation_status || '')
                    .trim()
                    .toLowerCase();
                const recordingSaved = evaluation.recording_saved !== false;

                if (capture.isPractice) {
                    const practiceOutcome = classifyPracticeEvaluation(evaluation);
                    if (practiceOutcome === 'passed') {
                        dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                        uploadedAnswersRef.current.add(qId);
                        setUploadStates((prev) => markUploadSaved(prev, qId));
                        setSubmitError('');
                        resolveUploadWaiters(qId, clientAnswerId, {
                            ok: true,
                            outcome: 'passed',
                        });
                        notifyQueueWaiters();
                        continue;
                    }
                    if (practiceOutcome === 'no_speech') {
                        const message =
                            "We didn't hear any speech for the practice question — check your mic and record again.";
                        dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                        uploadedAnswersRef.current.delete(qId);
                        setUploadStates((prev) =>
                            markUploadFailed(prev, qId, message, {
                                needsRerecord: true,
                            })
                        );
                        resolveUploadWaiters(qId, clientAnswerId, {
                            ok: false,
                            needsRerecord: true,
                            outcome: 'no_speech',
                            error: message,
                        });
                        notifyQueueWaiters();
                        continue;
                    }
                    if (recordingSaved) {
                        // Provider outage/timeout: the clip is durable and the
                        // background worker will verify it silently.
                        dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                        uploadedAnswersRef.current.add(qId);
                        setUploadStates((prev) => markUploadSaved(prev, qId));
                        setSubmitError('');
                        resolveUploadWaiters(qId, clientAnswerId, {
                            ok: true,
                            outcome: 'processing',
                        });
                        notifyQueueWaiters();
                        continue;
                    }
                    const message =
                        'Your practice recording could not be saved. Please record it again.';
                    dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                    uploadedAnswersRef.current.delete(qId);
                    setUploadStates((prev) =>
                        markUploadFailed(prev, qId, message, { needsRerecord: true })
                    );
                    resolveUploadWaiters(qId, clientAnswerId, {
                        ok: false,
                        needsRerecord: true,
                        terminal: true,
                        error: message,
                    });
                    notifyQueueWaiters();
                    continue;
                }

                const noSpeech =
                    status === 'no_speech' || evaluation.audible === false;
                if (noSpeech) {
                    const message = recordingSaved
                        ? 'No clear speech was detected. Recording saved — you may re-record now or continue and finish.'
                        : "We didn't hear any speech — check your mic and record this answer again.";
                    dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                    if (recordingSaved) {
                        // The silent clip is already durable on the server;
                        // /submit accepts it and flags it for recruiter review.
                        uploadedAnswersRef.current.add(qId);
                    } else {
                        uploadedAnswersRef.current.delete(qId);
                    }
                    setUploadStates((prev) =>
                        markUploadFailed(prev, qId, message, {
                            needsRerecord: true,
                            durable: Boolean(recordingSaved),
                        })
                    );
                    resolveUploadWaiters(qId, clientAnswerId, {
                        ok: false,
                        needsRerecord: true,
                        durable: recordingSaved,
                        outcome: 'no_speech',
                        error: message,
                    });
                    notifyQueueWaiters();
                    continue;
                }

                if (isAcceptedAnswerResponse(evaluation)) {
                    dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                    uploadedAnswersRef.current.add(qId);
                    setUploadStates((prev) => markUploadSaved(prev, qId));
                    setAnswerUploadFailed(false);
                    resolveUploadWaiters(qId, clientAnswerId, {
                        ok: true,
                        outcome: status || 'completed',
                    });
                    notifyQueueWaiters();
                    continue;
                }

                // Any other 2xx state is candidate-fixable (for example an
                // undecodable or too-short clip) and requires a re-record.
                const message = recordingSaved
                    ? "We couldn't use that recording — please record this answer again."
                    : "We couldn't save that answer. Please record this answer again.";
                dropLocalCapture(currentAttemptId, qId, clientAnswerId);
                uploadedAnswersRef.current.delete(qId);
                setUploadStates((prev) =>
                    markUploadFailed(prev, qId, message, { needsRerecord: true })
                );
                resolveUploadWaiters(qId, clientAnswerId, {
                    ok: false,
                    needsRerecord: true,
                    terminal: true,
                    error: message,
                });
                notifyQueueWaiters();
            }
        } catch (uploaderErr) {
            console.warn('Round 3 background uploader stopped unexpectedly:', uploaderErr);
        } finally {
            uploaderRunningRef.current = false;
        }
    };

    const getAutoRecordBlockedIds = () => {
        const ids = new Set(uploadedAnswersRef.current);
        Object.keys(pendingUploadsRef.current).forEach((qId) => ids.add(qId));
        return ids;
    };

    const captureAudioAnswer = async (qIndex) => {
        cancelScheduledRecording();
        // If a recorder is still starting (async audio-context resume or mic
        // re-acquisition), wait for it before stopping. Reading chunks before
        // the start finishes produces an empty clip and traps the candidate.
        if (recordingStartPromiseRef.current) {
            try {
                await recordingStartPromiseRef.current;
            } catch {
                /* start failure is already surfaced to the candidate */
            }
        }
        const recorder = mediaRecorderRef.current;
        if (recorder && recorder.state !== 'inactive') {
            await new Promise((resolve) => {
                let settled = false;
                let timeoutId = null;
                const finish = () => {
                    if (settled) return;
                    settled = true;
                    if (timeoutId) clearTimeout(timeoutId);
                    recorder.onstop = null;
                    resolve();
                };
                recorder.onstop = finish;
                recorder.onerror = finish;
                timeoutId = setTimeout(finish, 3000);
                try {
                    // Flush any pending audio buffer immediately before stop.
                    if (recorder.state === 'recording' && typeof recorder.requestData === 'function') {
                        try {
                            recorder.requestData();
                        } catch {
                            /* requestData optional */
                        }
                    }
                    recorder.stop();
                } catch {
                    finish();
                }
            });
        }
        mediaRecorderRef.current = null;
        setIsRecording(false);

        const q = questions[qIndex];
        const qId = q?.id || `q${qIndex}`;
        const isPracticeQ = isPracticeQuestion(q, qIndex);

        if (uploadedAnswersRef.current.has(qId)) {
            return { saved: true, qId, isPractice: isPracticeQ };
        }
        const currentAttemptId = attemptIdRef.current || attemptId;
        if (!currentAttemptId) {
            setSubmitError('Your interview session is not ready. Please refresh the page.');
            return null;
        }

        // A previous capture for this question is already in the durable
        // queue (for example after a reload); reuse the exact same clip.
        if (pendingUploadsRef.current[qId]) {
            return {
                ...pendingUploadsRef.current[qId],
                saved: false,
                alreadyQueued: true,
            };
        }

        if (audioChunksRef.current.length === 0) {
            // Both practice and scored questions require a recorded answer.
            // The practice question is a real microphone check, not a skip.
            setSubmitError(
                'No audio was captured for this answer. Please check that your microphone is unmuted, then record again.'
            );
            return null;
        }

        const audioBlob = new Blob(audioChunksRef.current, {
            type: selectedMimeTypeRef.current || 'audio/webm',
        });
        setAnswerUploadFailed(false);
        // Measured wall-clock duration is more accurate than the countdown,
        // which pauses while the timer is held for a dead-mic warning. Freeze
        // it once so retrying the same clip cannot inflate the duration/WPM.
        if (recordedDurationRef.current === null) {
            recordedDurationRef.current = resolveRecordedDuration({
                frozen: recordedDurationRef.current,
                startedAt: recordingStartedAtRef.current,
                now: performance.now(),
                timerSeconds,
            });
        }
        const duration = recordedDurationRef.current;
        const capture = {
            applicationId,
            attemptId: currentAttemptId,
            questionId: qId,
            qId,
            clientAnswerId: createClientAnswerId(),
            blob: audioBlob,
            duration,
            isPractice: isPracticeQ,
            createdAt: Date.now(),
        };
        pendingUploadsRef.current[qId] = capture;
        delete uploadRetryCountRef.current[capture.clientAnswerId];
        setUploadStates((prev) => markUploadPending(prev, qId));
        try {
            // Persist before advancing: a crash or reload must not lose a
            // recording the candidate was told was captured.
            await captureQueue.put(capture);
        } catch (queueErr) {
            console.warn(
                'Could not persist captured answer to IndexedDB; kept in memory.',
                queueErr
            );
        }
        return capture;
    };

    const discardQueuedCapture = (qId) => {
        const existing = pendingUploadsRef.current[qId];
        if (!existing) return;
        delete pendingUploadsRef.current[qId];
        delete uploadRetryCountRef.current[existing.clientAnswerId];
        void captureQueue
            .removeIfMatch(
                attemptIdRef.current || attemptId,
                qId,
                existing.clientAnswerId
            )
            .catch(() => {});
        resolveUploadWaiters(qId, existing.clientAnswerId, {
            ok: false,
            cancelled: true,
            needsRerecord: true,
            error: 'This recording was replaced.',
        });
        notifyQueueWaiters();
    };

    const verifyPracticeCapture = async (capture) => {
        const qId = capture.qId || capture.questionId;
        startUploader();
        setSubmittingAnswer(true);
        setSubmitProgress('Checking microphone…');
        let outcome;
        try {
            outcome = await waitForPracticeOutcome(capture);
        } finally {
            setSubmittingAnswer(false);
            setSubmitProgress('');
        }

        if (hasLeftRef.current || !mountedRef.current) {
            return false;
        }

        if (outcome?.timedOut || outcome?.ok) {
            return true;
        }

        const message =
            outcome?.error ||
            "We didn't hear any speech for the practice question — check your mic and record again.";
        setSubmitError(message);
        if (outcome?.outcome === 'no_speech') {
            if (hasLeftRef.current || !mountedRef.current) {
                return false;
            }
            setTimerSeconds(90);
            audioChunksRef.current = [];
            recordingSessionRef.current += 1;
            uploadedAnswersRef.current.delete(qId);
            recordedDurationRef.current = null;
            setIsRecording(false);
            void startAudioRecording();
        }
        return false;
    };

    const retryUpload = async (qId) => {
        const capture = pendingUploadsRef.current[qId];
        if (!capture) {
            setSubmitError('That recording is no longer available. Please re-record the answer.');
            return;
        }
        delete uploadRetryCountRef.current[capture.clientAnswerId];
        setSubmitError('');
        setUploadStates((prev) => markUploadPending(prev, qId));
        wakeUploader(true);
        startUploader();
    };

    const reRecordQuestion = (qId) => {
        const index = questions.findIndex((q) => q.id === qId);
        if (index < 0) return;

        // A re-record replaces the previous answer: drop its captured clip and
        // saved marker, otherwise capture would treat the answer as final and
        // silently discard the new recording.
        uploadedAnswersRef.current.delete(qId);
        discardQueuedCapture(qId);
        setUploadStates((prev) => {
            const next = { ...prev };
            delete next[qId];
            return next;
        });

        reRecordReturnIndexRef.current =
            index === currentQuestionIndex ? null : currentQuestionIndex;
        cancelScheduledRecording();
        try {
            if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
                mediaRecorderRef.current.stop();
            }
        } catch {
            /* recorder already stopped */
        }
        mediaRecorderRef.current = null;
        setCurrentQuestionIndex(index);
        setTimerSeconds(90);
        setSubmitError('');
        setAnswerUploadFailed(false);
        setSubmitProgress('');
        audioChunksRef.current = [];
        recordingSessionRef.current += 1;
        recordedDurationRef.current = null;
        setIsRecording(false);
        scheduleStartAudioRecording();
    };

    const recordAgain = () => {
        cancelScheduledRecording();
        try {
            if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
                mediaRecorderRef.current.stop();
            }
        } catch {
            /* recorder already stopped */
        }
        mediaRecorderRef.current = null;
        // Start a clean clip: never concatenate the failed upload's chunks with
        // a new recording. Also drop the saved marker so the replacement clip
        // is captured and uploaded instead of skipped as already final.
        const qId = currentQuestion?.id;
        if (qId) {
            uploadedAnswersRef.current.delete(qId);
            discardQueuedCapture(qId);
            setUploadStates((prev) => {
                const next = { ...prev };
                delete next[qId];
                return next;
            });
        }
        audioChunksRef.current = [];
        recordingSessionRef.current += 1;
        recordedDurationRef.current = null;
        setIsRecording(false);
        setAnswerUploadFailed(false);
        setSubmitError('');
        setTimerSeconds(90);
        void startAudioRecording();
    };

    const handleStartInterview = async () => {
        if (!consentGiven || !voiceVerified) return;
        if (!attemptId) {
            setSubmitError('Your interview session is not ready. Please refresh the page.');
            return;
        }
        setSubmitError('');
        setAnswerUploadFailed(false);
        setStep('interview');
        stepRef.current = 'interview';
        setTimerSeconds(90);
        setProctorActive(true);
        if (consentTimestamp) {
            void startHRAttempt(applicationId, {
                consent_at: consentTimestamp,
                consent_version: '1.0',
            }).catch(() => {
                /* /submit enforces server-side consent persistence */
            });
        }
        // When resuming after a refresh, the first unanswered question is
        // selected. If every question is already final (or queued locally) the
        // last one is shown only so the candidate can finish; never record over
        // an already saved or queued answer.
        if (
            shouldAutoRecordQuestion(
                currentQuestion,
                currentQuestionIndex,
                getAutoRecordBlockedIds()
            )
        ) {
            void startAudioRecording();
        }
        if (Object.keys(pendingUploadsRef.current).length > 0) {
            void startUploader();
        }

        // Enter fullscreen mode
        try {
            if (document.documentElement.requestFullscreen) {
                await document.documentElement.requestFullscreen();
            }
        } catch {
            // Fullscreen optional
        }
    };

    const handleNextQuestion = async (options = {}) => {
        const fromTimer = Boolean(options && typeof options === 'object' && options.fromTimer === true);
        if (isTransitioningRef.current) return;
        isTransitioningRef.current = true;
        try {
            const prevIndex = currentQuestionIndex;
            const prevQuestion = questions[prevIndex];
            const prevQId = prevQuestion?.id || `q${prevIndex}`;
            const returnIndex = reRecordReturnIndexRef.current;
            const nextIndex = returnIndex ?? prevIndex + 1;
            const isFinalTransition = nextIndex >= questions.length;

            if (isFinalTransition) {
                setFinalSubmitting(true);
                setSubmitProgress('Saving your final answer…');
            }

            const capture = await captureAudioAnswer(prevIndex);
            if (!capture) {
                // When time runs out on a non-final scored question without
                // captured audio, record the gap in the background upload
                // banner and still advance instead of trapping the candidate
                // on the same question.
                if (
                    fromTimer &&
                    !isPracticeQuestion(prevQuestion, prevIndex) &&
                    nextIndex < questions.length
                ) {
                    setSubmitError('');
                    setUploadStates((prev) =>
                        markUploadFailed(
                            prev,
                            prevQId,
                            'No audio was captured before time expired.',
                            { needsRerecord: true }
                        )
                    );
                    reRecordReturnIndexRef.current = null;
                    setTimerSeconds(90);
                    setCurrentQuestionIndex(nextIndex);
                    if (
                        shouldAutoRecordQuestion(
                            questions[nextIndex],
                            nextIndex,
                            getAutoRecordBlockedIds()
                        )
                    ) {
                        scheduleStartAudioRecording();
                    }
                } else if (isFinalTransition) {
                    setFinalSubmitting(false);
                    setSubmitProgress('');
                }
                return;
            }

            if (!capture.saved) {
                if (capture.isPractice) {
                    // Bounded microphone check (about 10s). Confirmed silence
                    // forces a re-record; an outage or timeout lets the
                    // candidate continue while the clip is verified/retried in
                    // the background.
                    const practiceOk = await verifyPracticeCapture(capture);
                    if (!practiceOk) {
                        if (isFinalTransition) {
                            setFinalSubmitting(false);
                            setSubmitProgress('');
                        }
                        return;
                    }
                } else {
                    // Optimistic advance: the durable capture queue uploads and
                    // the worker evaluates while the candidate answers the next
                    // question.
                    startUploader();
                }
            }

            reRecordReturnIndexRef.current = null;

            if (nextIndex < questions.length) {
                setTimerSeconds(90);
                setCurrentQuestionIndex(nextIndex);
                // Return detours and resumes can land on an already saved or
                // locally queued answer; never start a fresh recording over it.
                if (
                    shouldAutoRecordQuestion(
                        questions[nextIndex],
                        nextIndex,
                        getAutoRecordBlockedIds()
                    )
                ) {
                    scheduleStartAudioRecording();
                }
            } else {
                await handleSubmitAttempt(true);
            }
        } finally {
            isTransitioningRef.current = false;
        }
    };

    handleNextQuestionRef.current = handleNextQuestion;

    const handleSubmitAttempt = async (audioAlreadySaved = false) => {
        if (!attemptId) {
            setSubmitError('Your interview session is not ready. Please refresh the page.');
            return;
        }

        submitCancelledRef.current = false;
        setShowSubmitEscape(false);
        setFinalSubmitting(true);
        setSubmittingAnswer(true);
        try {
            if (!audioAlreadySaved) {
                setSubmitProgress('Saving your final answer…');
                const capture = await captureAudioAnswer(currentQuestionIndex);
                if (!capture) return;
                if (!capture.saved) {
                    if (capture.isPractice) {
                        const practiceOk = await verifyPracticeCapture(capture);
                        if (!practiceOk) return;
                    } else {
                        startUploader();
                    }
                }
            }

            const scoredTotal = questions.filter(
                (q, index) => !isPracticeQuestion(q, index)
            ).length;
            let liveStates = { ...uploadStatesRef.current };
            setSubmitProgress(formatFinalSavingProgress(liveStates, scoredTotal));

            // Finish gate: wait until every locally queued clip (scored and
            // practice) has been accepted by the server. Retryable upload
            // errors keep backing off/retrying; terminal failures leave the
            // queue and are reported below.
            while (
                Object.keys(pendingUploadsRef.current).length > 0 &&
                !uploaderHaltedRef.current &&
                !submitCancelledRef.current
            ) {
                await new Promise((resolve) => {
                    if (
                        Object.keys(pendingUploadsRef.current).length === 0 ||
                        uploaderHaltedRef.current ||
                        submitCancelledRef.current
                    ) {
                        resolve();
                        return;
                    }
                    queueWaitersRef.current.add(resolve);
                });
                liveStates = { ...uploadStatesRef.current };
                setSubmitProgress(formatFinalSavingProgress(liveStates, scoredTotal));
            }

            if (submitCancelledRef.current) {
                setSubmitError(
                    isOffline
                        ? 'You appear to be offline. Your recordings stay queued locally—reconnect and click Submit again.'
                        : 'Final submission paused. Your pending recordings are still uploading in the background.'
                );
                return;
            }

            if (uploaderHaltedRef.current) {
                setSubmitError(
                    uploaderHaltMessageRef.current ||
                        'This interview session is no longer active. Refresh the page to start a new attempt.'
                );
                return;
            }

            // Practice is unscored: a silent practice clip discovered after the
            // candidate moved on must not trap them, because /submit accepts
            // durable recordings and flags that case for recruiter review.
            const unsavedScoredIds = questions.filter((q, index) => {
                if (isPracticeQuestion(q, index)) return false;
                const qId = String(q?.id || `q${index}`);
                return !uploadedAnswersRef.current.has(qId);
            });
            if (unsavedScoredIds.length > 0) {
                setSubmitError(
                    `${unsavedScoredIds.length} answer${unsavedScoredIds.length === 1 ? '' : 's'} still need attention. Retry the upload or record the answer again before finishing.`
                );
                return;
            }

            setProctorActive(false);
            try {
                await flushEvents({ timeoutMs: 5000 });
            } catch {
                // Best-effort flush must never block final submission.
            }

            setSubmitProgress('Finalizing your interview…');
            setSubmitError('');
            const result = await submitHRAttempt(attemptId, {
                precheck_data: {
                    camera_ok: true,
                    mic_quality: 'Good',
                    mic_volume_pct: micVolume,
                    noise_level: 'Low Ambient',
                },
                consent_at: consentTimestamp || undefined,
                consent_version: '1.0',
            });
            if (result?.status !== 'completed' && result?.status !== 'processing') {
                throw new Error('The interview could not be finalized. Please try again.');
            }
            try {
                await captureQueue.clearAttempt(attemptId);
            } catch {
                /* best effort cleanup of accepted captures */
            }
            navigate('/dashboard', { replace: true });
        } catch (submitErr) {
            // Do not leave the interview when the server did not accept the
            // submission. Resume proctoring and let the candidate retry.
            setSubmitError(
                submitErr?.message ||
                'Could not submit your interview. Please check your connection and try again.'
            );
            setProctorActive(true);
        } finally {
            setFinalSubmitting(false);
            setSubmittingAnswer(false);
            setSubmitProgress('');
        }
    };

    // Track connectivity so final submit surfaces an offline recovery control
    // instead of spinning indefinitely when uploads cannot reach the backend.
    useEffect(() => {
        const markOnline = () => setIsOffline(false);
        const markOffline = () => {
            setIsOffline(true);
            setShowSubmitEscape(true);
        };
        window.addEventListener('online', markOnline);
        window.addEventListener('offline', markOffline);
        return () => {
            window.removeEventListener('online', markOnline);
            window.removeEventListener('offline', markOffline);
        };
    }, []);

    useEffect(() => {
        if (!finalSubmitting) {
            setShowSubmitEscape(false);
            return undefined;
        }
        if (isOffline) {
            setShowSubmitEscape(true);
            return undefined;
        }
        const timer = window.setTimeout(() => setShowSubmitEscape(true), 15000);
        return () => window.clearTimeout(timer);
    }, [finalSubmitting, isOffline]);

    // Resume queued uploads when connectivity returns and stop the uploader
    // loop on unmount (the durable IndexedDB queue survives for the next mount).
    useEffect(() => {
        mountedRef.current = true;
        const handleOnline = () => {
            setIsOffline(false);
            if (Object.keys(pendingUploadsRef.current).length > 0) {
                wakeUploader(true);
                startUploader();
            }
        };
        window.addEventListener('online', handleOnline);
        return () => {
            mountedRef.current = false;
            window.removeEventListener('online', handleOnline);
            wakeUploader(true);
        };
    }, []);

    const handleLeaveEarly = async () => {
        if (!attemptId || finalSubmitting) return;
        setShowLeaveModal(false);
        submitCancelledRef.current = false;
        setShowSubmitEscape(false);
        setFinalSubmitting(true);
        setSubmittingAnswer(true);
        setSubmitError('');
        setSubmitProgress('Saving your answered questions and finalizing…');

        // Stop any live recording cleanly without capturing an unsubmitted partial answer.
        cancelScheduledRecording();
        recordingSessionRef.current += 1;
        try {
            if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
                mediaRecorderRef.current.onstop = null;
                mediaRecorderRef.current.stop();
            }
        } catch {
            /* recorder already stopped */
        }
        mediaRecorderRef.current = null;
        audioChunksRef.current = [];
        recordedDurationRef.current = null;
        setIsRecording(false);

        try {
            // Drain any previously answered clips already queued for upload (up to 20s).
            if (Object.keys(pendingUploadsRef.current).length > 0 && !uploaderHaltedRef.current) {
                startUploader();
                await Promise.race([
                    new Promise((resolve) => {
                        const waitLoop = () => {
                            if (
                                Object.keys(pendingUploadsRef.current).length === 0 ||
                                uploaderHaltedRef.current
                            ) {
                                resolve();
                                return;
                            }
                            queueWaitersRef.current.add(waitLoop);
                        };
                        waitLoop();
                    }),
                    new Promise((resolve) => setTimeout(resolve, 20000)),
                ]);
            }

            setProctorActive(false);
            try {
                await flushEvents({ timeoutMs: 5000 });
            } catch {
                // Best-effort flush must never block finalizing exit.
            }

            setSubmitProgress('Finalizing attempt (unanswered questions marked 0)…');
            const result = await submitHRAttempt(attemptId, {
                precheck_data: {
                    camera_ok: true,
                    mic_quality: 'Good',
                    mic_volume_pct: micVolume,
                    noise_level: 'Low Ambient',
                },
                consent_at: consentTimestamp || undefined,
                consent_version: '1.0',
                leave_early: true,
                exit_reason: 'candidate_left_round',
            });
            if (result?.status !== 'completed' && result?.status !== 'processing') {
                throw new Error('Could not finalize your interview exit. Please try again.');
            }
            hasLeftRef.current = true;
            try {
                await captureQueue.clearAttempt(attemptId);
            } catch {
                /* best effort cleanup */
            }
            if (document.fullscreenElement && document.exitFullscreen) {
                document.exitFullscreen().catch(() => {});
            }
            navigate('/dashboard', { replace: true });
        } catch (leaveErr) {
            setSubmitError(
                leaveErr?.message ||
                    'Could not finalize your interview exit. Please check your connection and try again.'
            );
            setProctorActive(true);
        } finally {
            setFinalSubmitting(false);
            setSubmittingAnswer(false);
            setSubmitProgress('');
        }
    };

    // Once inside the live HR interview, warn on tab close/reload and intercept Back button.
    useEffect(() => {
        const isActiveInterview = step === 'interview' && !hasLeftRef.current;

        const handleBeforeUnload = (event) => {
            const shouldWarn =
                (isActiveInterview && !finalSubmitting) ||
                shouldWarnBeforeUnload({
                    states: uploadStates,
                    submitting: submittingAnswer,
                    hasQueuedCaptures:
                        Object.keys(pendingUploadsRef.current).length > 0,
                });
            if (!shouldWarn) return;
            event.preventDefault();
            event.returnValue = '';
        };
        window.addEventListener('beforeunload', handleBeforeUnload);

        let handlePopState = null;
        if (isActiveInterview) {
            window.history.pushState({ round3Lock: true }, '', window.location.href);
            handlePopState = () => {
                if (hasLeftRef.current || finalSubmitting) return;
                window.history.pushState({ round3Lock: true }, '', window.location.href);
                setShowLeaveModal(true);
            };
            window.addEventListener('popstate', handlePopState);
        }

        return () => {
            window.removeEventListener('beforeunload', handleBeforeUnload);
            if (handlePopState) {
                window.removeEventListener('popstate', handlePopState);
            }
        };
    }, [step, finalSubmitting, uploadStates, submittingAnswer]);

    if (loading) {
        return (
            <div className="max-w-5xl mx-auto px-4 py-8">
                <div className="flex flex-col gap-6 py-8">
                    <div className="flex justify-between items-center">
                        <div className="w-2/5 h-8 bg-slate-200 rounded-lg animate-pulse" />
                        <div className="w-28 h-6 bg-slate-200 rounded-full animate-pulse" />
                    </div>
                    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                        <div className="h-80 bg-slate-200 rounded-2xl animate-pulse" />
                        <div className="flex flex-col gap-4">
                            <div className="h-24 bg-slate-200 rounded-xl animate-pulse" />
                            <div className="h-24 bg-slate-200 rounded-xl animate-pulse" />
                            <div className="h-24 bg-slate-200 rounded-xl animate-pulse" />
                        </div>
                    </div>
                </div>
            </div>
        );
    }

    if (loadError) {
        return (
            <div className="max-w-xl mx-auto px-4 py-16 text-center">
                <div className="bg-white rounded-2xl border border-slate-200 p-8 shadow-sm">
                    <h2 className="text-xl font-bold text-slate-900 mt-0 mb-2">Interview unavailable</h2>
                    <p className="text-sm text-slate-500 leading-relaxed mb-6">{loadError}</p>
                    <div className="flex gap-3 justify-center flex-wrap">
                        <button
                            type="button"
                            className="px-4 py-2 rounded-lg text-sm font-medium bg-slate-900 text-white hover:bg-slate-800 transition-colors shadow-sm"
                            onClick={() => window.location.reload()}
                        >
                            Retry
                        </button>
                        <Link
                            to="/dashboard"
                            className="px-4 py-2 rounded-lg text-sm font-medium text-slate-700 bg-white border border-slate-300 hover:bg-slate-50 transition-colors"
                        >
                            Return to Candidate Dashboard
                        </Link>
                    </div>
                </div>
            </div>
        );
    }

    return (
        <div className="max-w-5xl mx-auto px-4 py-8">
            {step === 'interview' ? (
                <div className="flex items-center justify-between gap-4 mb-6">
                    <button
                        type="button"
                        onClick={() => setShowLeaveModal(true)}
                        disabled={finalSubmitting}
                        className="inline-flex items-center gap-2 text-sm font-medium text-rose-700 hover:text-rose-900 disabled:opacity-50 transition-colors cursor-pointer"
                    >
                        &larr; Leave interview
                    </button>
                    <span className="text-xs text-slate-500">
                        You cannot rejoin once you leave; unanswered questions score 0.
                    </span>
                </div>
            ) : (
                <Link
                    to="/dashboard"
                    className="inline-flex items-center gap-2 text-sm font-medium text-slate-600 hover:text-slate-900 mb-6 transition-colors"
                >
                    &larr; Candidate Dashboard
                </Link>
            )}

            {/* PRECHECK STEP */}
            {step === 'precheck' && (
                <div className="bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 shadow-sm">
                    <div className="flex justify-between items-center mb-6 flex-wrap gap-4 border-b border-slate-100 pb-5">
                        <div>
                            <span className="text-xs font-bold text-indigo-600 uppercase tracking-wider">Round 3 Evaluation</span>
                            <h2 className="text-2xl font-bold text-slate-900 mt-1 mb-0">AI-Evaluated Spoken HR Interview</h2>
                            <p className="text-sm text-slate-500 mt-1 mb-0">
                                Complete device pre-check and verify audio/camera clarity before entering.
                            </p>
                        </div>
                        <CandidateProctorIndicator />
                    </div>

                    {permissionError && (
                        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-sm mb-6 flex items-center justify-between gap-3">
                            <div className="flex items-center gap-3">
                                <span className="w-2 h-2 rounded-full bg-rose-500 shrink-0" />
                                <span>{permissionError}</span>
                            </div>
                            <button
                                type="button"
                                onClick={initMedia}
                                className="px-3.5 py-1.5 bg-rose-600 hover:bg-rose-700 text-white rounded-lg text-xs font-semibold shrink-0 cursor-pointer transition shadow-2xs"
                            >
                                Retry Connection
                            </button>
                        </div>
                    )}

                    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start mb-6">
                        {/* Clean Camera Preview with Pixel-Perfect Aligned AI Face Mesh */}
                        <div className="relative w-full aspect-video bg-slate-950 rounded-xl overflow-hidden border border-slate-800 flex items-center justify-center shadow-inner">
                            <video
                                ref={bindVideoRef}
                                muted
                                autoPlay
                                playsInline
                                className="w-full h-full object-cover -scale-x-100 block"
                            />
                            {/* Live AI Face Mesh Overlay */}
                            <canvas
                                ref={canvasRef}
                                className="absolute inset-0 w-full h-full pointer-events-none -scale-x-100"
                            />
                        </div>

                        {/* Diagnostics & Live Telemetry Panel */}
                        <div className="flex flex-col gap-3 justify-center">
                            {/* 1. Camera & Framing */}
                            <div className="p-3.5 bg-slate-50 rounded-xl border border-slate-200 text-xs">
                                <div className="flex justify-between items-center">
                                    <span className="font-semibold text-slate-900 text-sm">
                                        Camera &amp; Framing
                                    </span>
                                    <span className={`font-semibold ${
                                        !mediaStream ? 'text-amber-600' : debugInfo.detectorReady ? (debugInfo.faceCount === 1 ? 'text-emerald-600' : debugInfo.faceCount === 0 ? 'text-rose-600' : 'text-amber-600') : 'text-emerald-600'
                                    }`}>
                                        {!mediaStream
                                            ? '○ Requesting...'
                                            : debugInfo.detectorReady
                                                ? (debugInfo.faceCount === 1 ? '● 1 Face Detected' : debugInfo.faceCount === 0 ? '⚠ No Face Detected' : `⚠ Multiple Faces (${debugInfo.faceCount})`)
                                                : '● Stream Ready'}
                                    </span>
                                </div>
                                <div className="text-slate-500 mt-1">
                                    {!mediaStream
                                        ? 'Waiting for camera permissions...'
                                        : debugInfo.detectorReady && debugInfo.faceCount === 0
                                            ? `Please center your face in the preview box. Lighting: ${lightingQuality}`
                                            : (debugInfo.faceCount > 1 || debugInfo.personCount > 1)
                                                ? `Multiple persons/faces in frame (${Math.max(debugInfo.faceCount, debugInfo.personCount)}). Ensure only you are visible.`
                                                : debugInfo.phoneDetected
                                                    ? `⚠ Mobile phone detected in frame.`
                                                    : debugInfo.laptopDetected
                                                        ? `⚠ Secondary screen/laptop detected in frame.`
                                                        : `Framing verified. Lighting: ${lightingQuality}`}
                                </div>
                            </div>

                            {/* 2. Microphone Input */}
                            <div className="p-3.5 bg-slate-50 rounded-xl border border-slate-200 text-xs">
                                <div className="flex justify-between items-center">
                                    <span className="font-semibold text-slate-900 text-sm">
                                        Microphone Input
                                    </span>
                                    <span className={`font-semibold ${micVolume > 10 ? 'text-emerald-600' : 'text-amber-600'}`}>
                                        {micVolume > 10 ? '● Active Signal' : '○ Speak to test'}
                                    </span>
                                </div>
                                {/* Live Volume Bar */}
                                <div className="mt-2.5 h-1.5 bg-slate-200 rounded-full overflow-hidden">
                                    <div
                                        className={`h-full transition-[width] duration-100 ${micVolume > 80 ? 'bg-rose-500' : 'bg-emerald-500'}`}
                                        style={{ width: `${micVolume}%` }}
                                    />
                                </div>
                                {activeMicLabel && (
                                    <div className="mt-1.5 text-[11px] text-slate-500 truncate">Mic: {activeMicLabel}</div>
                                )}
                                {audioDevices.length > 1 && (
                                    <select
                                        className="mt-1.5 w-full text-[11px] border border-slate-300 rounded-md px-2 py-1 bg-white text-slate-700"
                                        value={selectedDeviceId}
                                        onChange={(e) => switchMicrophone(e.target.value)}
                                    >
                                        {audioDevices.map((d, i) => (
                                            <option key={d.deviceId || i} value={d.deviceId}>
                                                {d.label || `Microphone ${i + 1}`}
                                            </option>
                                        ))}
                                    </select>
                                )}
                            </div>

                            {/* 3. In-Browser Integrity Status */}
                            <div className="p-3.5 bg-slate-50 rounded-xl border border-slate-200 text-xs">
                                <div className="flex justify-between items-center">
                                    <span className="font-semibold text-slate-900 text-sm">
                                        In-Browser Integrity
                                    </span>
                                    <span className={`font-semibold ${debugInfo.detectorReady ? 'text-emerald-600' : 'text-amber-600'}`}>
                                        {debugInfo.detectorReady ? '● AI Active' : '○ Initializing...'}
                                    </span>
                                </div>
                                <div className="text-slate-500 mt-1">
                                    {debugInfo.detectorReady
                                        ? 'In-house AI vision detectors running locally in browser.'
                                        : 'Initializing local vision models...'}
                                </div>
                            </div>

                            {/* 4. Telemetry Details Card */}
                            <div className="p-3.5 bg-slate-900 rounded-xl border border-slate-800 text-xs text-slate-300">
                                <div className="flex justify-between items-center mb-2">
                                    <span className="font-semibold text-indigo-400">
                                        Integrity Telemetry
                                    </span>
                                    <span className={`font-mono text-[11px] ${debugInfo.detectorReady ? 'text-emerald-400' : 'text-amber-400'}`}>
                                        {debugInfo.detectorReady ? '● READY' : '○ INIT'}
                                    </span>
                                </div>
                                <div className="grid grid-cols-2 gap-2 text-slate-400">
                                    <div>Faces: <strong className={debugInfo.faceCount === 1 ? 'text-emerald-400' : 'text-rose-400'}>{debugInfo.faceCount}</strong></div>
                                    <div>Persons: <strong className={debugInfo.personCount <= 1 ? 'text-emerald-400' : 'text-rose-400'}>{debugInfo.personCount}</strong></div>
                                    <div>Gaze: <strong className={debugInfo.gaze === 'NORMAL' ? 'text-emerald-400' : 'text-amber-400'}>{debugInfo.gaze}</strong></div>
                                    <div>Pose: <span className="font-mono text-slate-300">{debugInfo.yaw || 0}°, {debugInfo.pitch || 0}°</span></div>
                                    <div>Phone: <strong className={debugInfo.phoneDetected ? 'text-rose-400' : 'text-emerald-400'}>{debugInfo.phoneDetected ? 'DETECTED' : 'None'}</strong></div>
                                    <div>Laptop: <strong className={debugInfo.laptopDetected ? 'text-rose-400' : 'text-emerald-400'}>{debugInfo.laptopDetected ? 'DETECTED' : 'None'}</strong></div>
                                </div>
                            </div>
                        </div>
                    </div>

                    {/* Interactive 3-Stage Microphone Speech & Audio Clarity Calibration Card */}
                    <div
                        className={`p-5 rounded-xl border mb-5 transition-colors ${
                            voiceVerified
                                ? 'bg-emerald-50/60 border-emerald-300'
                                : 'bg-slate-50 border-slate-200'
                        }`}
                    >
                        <div className="flex justify-between items-center mb-3 flex-wrap gap-2">
                            <div>
                                <span className="font-semibold text-sm text-slate-900 block">
                                    Microphone Clarity &amp; Noise Verification Gate
                                </span>
                                <span className="text-[11px] text-slate-500">
                                    Noise check &rarr; {CALIBRATION_RECORDING_SECONDS}-second spoken sample &rarr; self-playback verification
                                </span>
                            </div>
                            <span
                                className={`text-xs px-2.5 py-0.5 rounded-full font-semibold border ${
                                    voiceVerified
                                        ? 'bg-emerald-100 text-emerald-800 border-emerald-300'
                                        : 'bg-amber-100 text-amber-800 border-amber-300'
                                }`}
                            >
                                {voiceVerified ? 'Audio Verified' : 'Action Required'}
                            </span>
                        </div>

                        {/* Test sentence prompt box */}
                        <div className="p-3 bg-white rounded-lg border border-dashed border-indigo-200 text-xs italic text-slate-800 mb-3 shadow-sm">
                            Calibration sentence: &ldquo;{TEST_SENTENCE}&rdquo;
                        </div>

                        {/* Interactive Steps & Feedback */}
                        <div className="space-y-3">
                            <div className="flex items-center gap-3 flex-wrap">
                                <button
                                    type="button"
                                    onClick={runVoiceTest}
                                    disabled={voiceTesting || !mediaStream}
                                    className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-xs font-semibold text-white transition-colors shadow-sm ${
                                        voiceTesting
                                            ? 'bg-indigo-400 cursor-wait'
                                            : voiceVerified
                                            ? 'bg-slate-700 hover:bg-slate-800'
                                            : 'bg-indigo-600 hover:bg-indigo-700'
                                    }`}
                                >
                                    {voiceTesting ? (
                                        <>
                                            <span className="w-3 h-3 border-2 border-white border-t-transparent rounded-full animate-spin" />
                                            {calibrationStep === 'noise'
                                                ? 'Measuring Noise Floor (Stay Silent)...'
                                                : calibrationSecondsLeft > 0
                                                    ? `Recording Sample (Speak Now) — ${calibrationSecondsLeft}s left`
                                                    : 'Verifying Sample...'}
                                        </>
                                    ) : voiceVerified ? (
                                        'Re-run Audio Calibration'
                                    ) : (
                                        'Start Audio Calibration Test'
                                    )}
                                </button>

                                {/* Ambient noise badge */}
                                {ambientNoiseQuality && (
                                    <span className={`text-[11px] px-2 py-0.5 rounded border font-medium ${
                                        ambientNoiseQuality === 'quiet'
                                            ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                                            : 'bg-amber-50 text-amber-700 border-amber-200'
                                    }`}>
                                        Room Noise: {ambientNoiseQuality === 'quiet' ? '✓ Quiet & Clear' : '⚠️ Moderate Noise Detected'}
                                    </span>
                                )}
                            </div>

                            {/* Self-Playback Audio Player */}
                            {testAudioUrl && (
                                <div className="p-3 bg-white rounded-lg border border-slate-200 space-y-2">
                                    <div className="text-[11px] font-semibold text-slate-700 flex items-center justify-between">
                                        <span>🎧 Listen to Your Test Recording:</span>
                                        <span className="text-slate-400 font-normal">{CALIBRATION_RECORDING_SECONDS} seconds recorded</span>
                                    </div>
                                    <AudioTrackPlayer src={testAudioUrl} expectedDurationSec={CALIBRATION_RECORDING_SECONDS} title="Mic Test Recording" />
                                    <div className="pt-1 flex items-center justify-between flex-wrap gap-2">
                                        <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer select-none">
                                            <input
                                                type="checkbox"
                                                checked={clarityConfirmed}
                                                onChange={(e) => {
                                                    // Playback is a self-check only.
                                                    // The backend verification
                                                    // response is what unlocks the
                                                    // assessment.
                                                    setClarityConfirmed(e.target.checked);
                                                }}
                                                className="w-3.5 h-3.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                                            />
                                            <span>I listened to the recording and my voice is clear and loud</span>
                                        </label>
                                    </div>
                                </div>
                            )}

                            {/* Status label */}
                            <div className="text-xs text-slate-600">
                                {voiceTesting ? (
                                    <span className="inline-flex items-center gap-1.5 text-indigo-600 font-medium">
                                        <span className="w-2 h-2 rounded-full bg-indigo-600 animate-pulse" />
                                        {voiceHeardText}
                                    </span>
                                ) : voiceVerified ? (
                                    <span className="text-emerald-700 font-semibold">✓ Microphone &amp; voice clarity verified. Audio signal is clear.</span>
                                ) : (
                                    <span>Run calibration above and listen to your sample to unlock the assessment.</span>
                                )}
                            </div>
                        </div>
                    </div>

                    {/* Perfectly Aligned Consent Checkbox Card */}
                    <div
                        className={`p-4 rounded-xl border mb-6 transition-colors ${
                            consentGiven
                                ? 'bg-indigo-50/50 border-indigo-200'
                                : 'bg-slate-50 border-slate-200'
                        }`}
                    >
                        <label
                            htmlFor="candidate-consent-checkbox"
                            className="flex gap-3 cursor-pointer items-start select-none"
                        >
                            <input
                                id="candidate-consent-checkbox"
                                type="checkbox"
                                checked={consentGiven}
                                onChange={(e) => {
                                    setConsentGiven(e.target.checked);
                                    if (e.target.checked && !consentTimestamp) {
                                        setConsentTimestamp(new Date().toISOString());
                                    }
                                }}
                                className="mt-0.5 w-4 h-4 rounded border-slate-300 text-slate-900 focus:ring-slate-900"
                            />
                            <div className="flex flex-col gap-1">
                                <span className="font-semibold text-sm text-slate-900 leading-snug">
                                    I agree to the assessment recording, browser monitoring, and proctoring terms
                                </span>
                                <span className="text-xs text-slate-500 leading-relaxed">
                                    {CANDIDATE_PROCTORING_CONSENT_TEXT}
                                </span>
                            </div>
                        </label>
                    </div>

                    {/* Start Button */}
                    <div className="flex flex-col items-end gap-1.5 border-t border-slate-100 pt-5">
                        <p className="text-xs text-slate-500 text-right mb-1">
                            Once you enter the interview, you cannot leave and rejoin. Leaving early submits answered questions and assigns 0 marks to unanswered questions.
                        </p>
                        <button
                            onClick={handleStartInterview}
                            disabled={!consentGiven || !voiceVerified || !mediaStream || Boolean(permissionError)}
                            className="px-6 py-2.5 rounded-lg text-sm font-semibold bg-slate-900 text-white hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors shadow-sm"
                        >
                            Enter Assessment &amp; Begin Questions &rarr;
                        </button>
                        {!voiceVerified && consentGiven && (
                            <span className="text-xs text-amber-600 font-medium">
                                * Please complete the microphone voice clarity test above to proceed.
                            </span>
                        )}
                    </div>
                </div>
            )}

            {/* LIVE INTERVIEW QUESTIONS STEP */}
            {step === 'interview' && (
                <>
                    {permissionError && (
                        <div
                            role="alert"
                            className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-sm mb-4 flex items-center justify-between gap-3"
                        >
                            <div className="flex items-center gap-3">
                                <span className="w-2 h-2 rounded-full bg-rose-500 shrink-0" />
                                <span>{permissionError}</span>
                            </div>
                            <button
                                type="button"
                                onClick={initMedia}
                                className="px-3.5 py-1.5 bg-rose-600 hover:bg-rose-700 text-white rounded-lg text-xs font-semibold shrink-0 cursor-pointer transition shadow-2xs"
                            >
                                Retry Connection
                            </button>
                        </div>
                    )}

                    {submitError && (
                        <div
                            role="alert"
                            className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-sm mb-4 flex items-center justify-between gap-4"
                        >
                            <span>{submitError}</span>
                            <div className="flex items-center gap-2 shrink-0">
                                {answerUploadFailed && (
                                    <button
                                        type="button"
                                        disabled={submittingAnswer}
                                        onClick={() => {
                                            setSubmitError('');
                                            handleNextQuestion();
                                        }}
                                        className="px-3 py-1 bg-rose-600 text-white rounded-lg text-xs font-semibold hover:bg-rose-700 transition-colors shadow-2xs cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
                                    >
                                        Retry Upload
                                    </button>
                                )}
                                <button
                                    type="button"
                                    disabled={submittingAnswer}
                                    onClick={recordAgain}
                                    className="px-3 py-1 bg-rose-600 text-white rounded-lg text-xs font-semibold hover:bg-rose-700 transition-colors shadow-2xs cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
                                >
                                    Record Again
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setSubmitError('')}
                                    className="text-rose-500 hover:text-rose-800 font-bold text-lg leading-none"
                                    aria-label="Dismiss error"
                                >
                                    &times;
                                </button>
                            </div>
                        </div>
                    )}

                    {uploadSummary.pending > 0 && (
                        <div
                            role="status"
                            className="p-3 rounded-xl bg-indigo-50 border border-indigo-200 text-indigo-800 text-sm mb-4 flex items-center gap-2"
                        >
                            <span className="inline-block w-2 h-2 rounded-full bg-indigo-500 animate-pulse" />
                            {formatQuestionSavingChip(uploadStates, questions)}
                        </div>
                    )}

                    {failedUploadQuestions.length > 0 && (() => {
                        const allFailedDurable = failedUploadQuestions.every((qId) =>
                            Boolean(uploadStates[qId]?.durable)
                        );
                        return (
                            <div
                                role="alert"
                                className={`p-4 rounded-xl border text-sm mb-4 ${
                                    allFailedDurable
                                        ? 'bg-amber-50 border-amber-200 text-amber-800'
                                        : 'bg-rose-50 border-rose-200 text-rose-700'
                                }`}
                            >
                                <div className="font-semibold mb-2">
                                    {formatUploadStatus(uploadStates)}.{' '}
                                    {allFailedDurable
                                        ? 'Saved for review — you may re-record now or continue and finish.'
                                        : 'Retry the upload or re-record before finishing.'}
                                </div>
                                <ul className="space-y-2 m-0 p-0 list-none">
                                    {failedUploadQuestions.map((qId) => {
                                        const questionIndex = questions.findIndex((q) => q.id === qId);
                                        const state = uploadStates[qId] || {};
                                        const questionLabel =
                                            questionIndex === 0
                                                ? 'Practice Question'
                                                : questionIndex > 0
                                                    ? `Question ${questionIndex}`
                                                    : `Question ${qId}`;
                                        return (
                                            <li
                                                key={qId}
                                                className="flex items-center justify-between gap-3 flex-wrap"
                                            >
                                                <span>
                                                    {questionLabel}: {state.error || 'Upload failed'}
                                                </span>
                                                <div className="flex items-center gap-2">
                                                    {!state.needsRerecord && (
                                                        <button
                                                            type="button"
                                                            disabled={submittingAnswer}
                                                            onClick={() => retryUpload(qId)}
                                                            className="px-3 py-1 bg-rose-600 text-white rounded-lg text-xs font-semibold hover:bg-rose-700 transition-colors shadow-2xs cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
                                                        >
                                                            Retry upload
                                                        </button>
                                                    )}
                                                    <button
                                                        type="button"
                                                        disabled={submittingAnswer}
                                                        onClick={() => reRecordQuestion(qId)}
                                                        className={`px-3 py-1 bg-white border rounded-lg text-xs font-semibold transition-colors shadow-2xs cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed ${
                                                            state.durable
                                                                ? 'text-amber-800 border-amber-300 hover:bg-amber-100'
                                                                : 'text-rose-700 border-rose-300 hover:bg-rose-100'
                                                        }`}
                                                    >
                                                        Re-record
                                                    </button>
                                                </div>
                                            </li>
                                        );
                                    })}
                                </ul>
                            </div>
                        );
                    })()}

                    {/* Fullscreen Exit Enforcement Modal Warning */}
                    {showFullscreenWarning && (
                        <div className="fixed inset-0 bg-slate-950/90 backdrop-blur-md z-[9999] flex items-center justify-center p-4">
                            <div className="max-w-md w-full bg-slate-900 border-2 border-rose-500 rounded-2xl p-8 text-center shadow-2xl">
                                <h3 className="text-xl font-bold text-rose-400 mt-0 mb-3">
                                    Assessment Alert: Fullscreen Exited
                                </h3>

                                <p className="text-sm text-slate-300 leading-relaxed mb-6">
                                    You have exited fullscreen mode. Round 3 requires fullscreen to ensure test integrity. This incident has been logged for recruiter review.
                                </p>

                                <button
                                    type="button"
                                    onClick={reenterFullscreen}
                                    className="w-full py-3 px-4 rounded-xl text-sm font-semibold bg-rose-600 hover:bg-rose-500 text-white transition-colors shadow-sm"
                                >
                                    Re-enter Fullscreen Mode Now
                                </button>
                            </div>
                        </div>
                    )}

                    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-stretch">
                        {/* Left: Question Prompt & Controls (or Final Submission Status) */}
                        {finalSubmitting ? (
                            <div
                                role="status"
                                aria-live="polite"
                                className="lg:col-span-7 bg-white rounded-2xl border border-slate-200 p-8 sm:p-10 flex flex-col items-center justify-center text-center shadow-sm min-h-[340px]"
                            >
                                <div className="relative w-14 h-14 mb-5 flex items-center justify-center">
                                    <span className="absolute inset-0 rounded-full border-4 border-indigo-100" />
                                    <span className="absolute inset-0 rounded-full border-4 border-transparent border-t-indigo-600 animate-spin" />
                                    <span className="w-2.5 h-2.5 rounded-full bg-indigo-600 animate-pulse" />
                                </div>
                                <span className="inline-flex items-center px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200 mb-3">
                                    Finalizing Round 3
                                </span>
                                <h3 className="text-xl font-bold text-slate-900 mb-2">
                                    Submitting your interview…
                                </h3>
                                <p className="text-sm text-slate-600 max-w-md leading-relaxed m-0">
                                    {isOffline
                                        ? 'You appear to be offline. Your recordings are saved safely on this device and will upload once you reconnect.'
                                        : (submitProgress || 'Uploading your final recording and finalizing your assessment. Please keep this window open.')}
                                </p>
                                {(isOffline || showSubmitEscape) && (
                                    <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
                                        <button
                                            type="button"
                                            onClick={() => {
                                                wakeUploader(true);
                                                startUploader();
                                            }}
                                            className="px-4 py-2 rounded-lg text-xs font-semibold bg-indigo-600 text-white hover:bg-indigo-700"
                                        >
                                            Retry uploads now
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => {
                                                submitCancelledRef.current = true;
                                                notifyQueueWaiters();
                                            }}
                                            className="px-4 py-2 rounded-lg text-xs font-semibold border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                                        >
                                            Return to interview
                                        </button>
                                    </div>
                                )}
                            </div>
                        ) : (
                        <div className="lg:col-span-7 bg-white rounded-2xl border border-slate-200 p-6 sm:p-8 flex flex-col justify-between shadow-sm">
                            <div>
                                <div className="flex justify-between items-center mb-4">
                                    <span className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-semibold border ${
                                        currentQuestion?.isPractice
                                            ? 'bg-purple-50 text-purple-700 border-purple-200'
                                            : 'bg-indigo-50 text-indigo-700 border-indigo-200'
                                    }`}>
                                        {currentQuestion?.isPractice ? 'Practice Question' : `Question ${currentQuestionIndex} of ${questions.length - 1}`}
                                    </span>
                                    <CandidateProctorIndicator
                                        degraded={proctorDegraded}
                                        degradedReason={proctorDegradedReason || ''}
                                    />
                                </div>

                                {/* Live On-Screen Warning Banners */}
                                {debugInfo.phoneDetected && (
                                    <div className="p-4 rounded-xl bg-rose-50 border border-rose-300 text-rose-800 text-xs mb-4 animate-pulse">
                                        <div className="font-bold text-rose-700 text-sm">
                                            PROCTORING WARNING: Mobile Phone Detected!
                                        </div>
                                        <div className="mt-1 text-rose-600">
                                            Please remove your mobile phone from the camera view immediately. Flagged screenshots are captured for recruiter evaluation.
                                        </div>
                                    </div>
                                )}

                                {(debugInfo.faceCount > 1 || debugInfo.personCount > 1) && (
                                    <div className="p-4 rounded-xl bg-amber-50 border border-amber-300 text-amber-800 text-xs mb-4">
                                        <div className="font-bold text-amber-700 text-sm">
                                            PROCTORING WARNING: Multiple Persons / Faces In Frame!
                                        </div>
                                        <div className="mt-1 text-amber-600">
                                            Multiple people ({Math.max(debugInfo.faceCount, debugInfo.personCount)}) detected. Please ensure you are alone in the room.
                                        </div>
                                    </div>
                                )}

                                <h3 className="text-xl font-bold text-slate-900 leading-relaxed my-4">
                                    {currentQuestion?.prompt}
                                </h3>

                                <div className="flex flex-col gap-2 p-3.5 bg-slate-50 rounded-xl border border-slate-200 mb-6">
                                    <div className="flex items-center justify-between text-xs">
                                        <span className="text-slate-500 font-medium">
                                            Time remaining: <strong className={timerSeconds < 20 ? 'text-rose-600 font-bold' : 'text-slate-900 font-bold'}>{timerSeconds}s</strong>
                                        </span>
                                        <span className={`font-semibold ${timerSeconds < 20 ? 'text-rose-600' : 'text-slate-500'}`}>
                                            {timerSeconds < 20 ? 'Wrapping up...' : 'Recording response'}
                                        </span>
                                    </div>
                                    <div className="w-full h-1.5 bg-slate-200 rounded-full overflow-hidden">
                                        <div
                                            className={`h-full transition-[width] duration-1000 ${timerSeconds < 20 ? 'bg-rose-500' : 'bg-indigo-600'}`}
                                            style={{ width: `${Math.round((timerSeconds / 90) * 100)}%` }}
                                        />
                                    </div>
                                </div>
                            </div>

                            {/* Action Buttons & Live Voice Feedback */}
                            <div className="flex justify-between items-center border-t border-slate-100 pt-5 flex-wrap gap-4">
                                {/* Dynamic Voice Detection & Volume Equalizer */}
                                <div className="flex items-center gap-3">
                                    <div className="flex items-end gap-0.5 h-5 w-6">
                                        {[0.4, 0.8, 1.0, 0.6].map((multiplier, barIdx) => {
                                            const isActive = micVolume > 10;
                                            const heightPct = isActive
                                                ? Math.min(100, Math.max(20, Math.round(micVolume * multiplier)))
                                                : 20;
                                            return (
                                                <div
                                                    key={barIdx}
                                                    className={`w-1 rounded-full transition-[height] duration-100 ${
                                                        isActive ? 'bg-emerald-500' : 'bg-slate-300'
                                                    }`}
                                                    style={{ height: `${heightPct}%` }}
                                                />
                                            );
                                        })}
                                    </div>

                                    <div>
                                        <div className="flex items-center gap-1.5 text-xs font-semibold">
                                            <span className={micVolume > 10 ? 'text-emerald-600' : 'text-slate-500'}>
                                                {micVolume > 10 ? `● Voice Detected (${micVolume}%)` : '○ Microphone Listening...'}
                                            </span>
                                        </div>
                                        <div className="text-[11px] text-slate-400">
                                            {micWarning
                                                ? "We can't hear you — check your microphone (timer paused)"
                                                : micVolume > 10
                                                    ? 'Audio signal is being clearly captured'
                                                    : 'Speak your answer clearly'}
                                        </div>
                                        {activeMicLabel && (
                                            <div className="text-2xs text-slate-400 truncate max-w-[220px]">Mic: {activeMicLabel}</div>
                                        )}
                                    </div>
                                </div>

                                <button
                                    onClick={handleNextQuestion}
                                    disabled={submittingAnswer || finalSubmitting}
                                    className="px-5 py-2.5 rounded-lg text-sm font-semibold bg-slate-900 text-white hover:bg-slate-800 disabled:opacity-60 transition-colors shadow-sm"
                                >
                                    {submittingAnswer
                                        ? (submitProgress || 'Saving Answer...')
                                        : currentQuestionFailed || answerUploadFailed
                                            ? 'Retry Upload'
                                            : currentQuestionIndex < questions.length - 1
                                                ? 'Submit & Next Question'
                                                : 'Finish Assessment'}
                                </button>
                            </div>
                        </div>
                        )}

                        {/* Right: Clean Camera Feed during Interview */}
                        <div className="lg:col-span-5 bg-slate-950 rounded-2xl border border-slate-800 p-4 flex flex-col justify-center relative shadow-sm">
                            <div className="relative w-full aspect-video rounded-xl overflow-hidden bg-black flex items-center justify-center">
                                <video
                                    ref={bindVideoRef}
                                    muted
                                    autoPlay
                                    playsInline
                                    className="w-full h-full object-contain -scale-x-100 block"
                                />
                                {/* Live AI Face Mesh Overlay */}
                                <canvas
                                    ref={canvasRef}
                                    className="absolute inset-0 w-full h-full pointer-events-none -scale-x-100"
                                />
                            </div>
                            <div className="mt-3 text-center text-xs text-slate-400">
                                Stay centered in your camera view. In-browser integrity monitoring is active.
                            </div>
                        </div>
                    </div>
                </>
            )}

            {/* Leave & Finalize Confirmation Modal */}
            <ConfirmModal
                isOpen={showLeaveModal}
                onClose={() => setShowLeaveModal(false)}
                onConfirm={handleLeaveEarly}
                title="Leave the HR interview?"
                subtitle="You cannot join again once you leave"
                confirmText={finalSubmitting ? 'Finalizing...' : 'Leave & finalize attempt'}
                cancelText="Stay in interview"
                tone="danger"
                busy={finalSubmitting}
            >
                <div className="flex flex-col gap-3">
                    <div className="rounded-[10px] border border-rose-200 bg-rose-50 p-3.5 text-xs leading-relaxed text-rose-900">
                        <strong className="font-semibold">If you leave now, you cannot join this interview again.</strong>{' '}
                        Your attempt will end immediately — you will be graded only on the questions you have already answered, and all unanswered questions will receive 0 marks.
                    </div>
                    {uploadSummary.pending > 0 && (
                        <p className="text-xs leading-relaxed text-slate-600">
                            {uploadSummary.pending} recorded answer{uploadSummary.pending === 1 ? '' : 's'} still uploading will finish saving before exit.
                        </p>
                    )}
                </div>
            </ConfirmModal>

        </div>
    );
}


import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { useProctoring } from '../proctoring';
import { ProctorDebugOverlay } from '../proctoring/components/ProctorDebugOverlay';
import { CandidateProctorIndicator, CANDIDATE_PROCTORING_CONSENT_TEXT } from '../components/CandidateProctorIndicator';
import { applicationDetail, submitHRAttempt, startHRAttempt, submitHRAnswer, fetchHRQuestions, reportApplicationIssue, verifyAudioCalibration } from '../api';
import AudioTrackPlayer from '../components/AudioTrackPlayer';
import { useDocumentTitle } from '../lib/useDocumentTitle';

export default function CandidateHRInterview() {
    useDocumentTitle('Round 3 AI HR Interview');
    const { id: applicationId } = useParams();
    const navigate = useNavigate();

    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState('');
    const [submitError, setSubmitError] = useState('');
    const [application, setApplication] = useState(null);
    const [attemptId, setAttemptId] = useState(null);
    const [consentGiven, setConsentGiven] = useState(false);
    const [consentTimestamp, setConsentTimestamp] = useState(null);
    const [step, setStep] = useState('precheck'); // 'precheck' | 'interview' | 'completed'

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

    // Voice speech verification test in pre-check
    const [voiceVerified, setVoiceVerified] = useState(false);
    const [voiceTesting, setVoiceTesting] = useState(false);
    const [voiceHeardText, setVoiceHeardText] = useState('');
    const [calibrationStep, setCalibrationStep] = useState('idle'); // 'idle' | 'noise' | 'speaking' | 'playback'
    const [ambientNoiseQuality, setAmbientNoiseQuality] = useState(null);
    const [testAudioUrl, setTestAudioUrl] = useState(null);
    const [clarityConfirmed, setClarityConfirmed] = useState(false);
    const [showIssueModal, setShowIssueModal] = useState(false);
    const [issueType, setIssueType] = useState('mic_camera_glitch');
    const [issueDesc, setIssueDesc] = useState('');
    const [issueSubmitting, setIssueSubmitting] = useState(false);
    const [issueSuccess, setIssueSuccess] = useState(false);
    const TEST_SENTENCE = "I am ready for the interview and my microphone is working clearly.";

    // Fullscreen exit warning & auto-switch modal
    const [showFullscreenWarning, setShowFullscreenWarning] = useState(false);

    // Audio recording ref
    const mediaRecorderRef = useRef(null);
    const audioChunksRef = useRef([]);
    const audioCtxRef = useRef(null);
    const selectedMimeTypeRef = useRef('audio/webm');
    const uploadedAnswersRef = useRef(new Set());
    const isTransitioningRef = useRef(false);
    // Monotonic recorder generation. Events from a stopped recorder must never
    // leak into the next answer.
    const recordingSessionRef = useRef(0);
    const recordingStartedAtRef = useRef(null);
    const micVolumeRef = useRef(0);
    const selectedDeviceIdRef = useRef('');
    const [micWarning, setMicWarning] = useState(false);
    const [audioDevices, setAudioDevices] = useState([]);
    const [activeMicLabel, setActiveMicLabel] = useState('');
    const [selectedDeviceId, setSelectedDeviceId] = useState('');

    const currentQuestion = questions[currentQuestionIndex];

    // In-browser Proctoring Hook
    const {
        videoRef,
        canvasRef,
        setActive: setProctorActive,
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

    // 1. Load application, initialize real Supabase attempt ID & questions
    useEffect(() => {
        let mounted = true;
        applicationDetail(applicationId)
            .then(async (data) => {
                if (!mounted) return;
                setApplication(data.application);

                // Detect if Round 3 has already been completed. The rounds
                // array is returned at the top level of the application detail.
                const rounds = data.rounds || data.application?.rounds || [];
                const r3 = rounds.find((r) => r.round_number === 3);
                const r3Done = Boolean(
                    r3 &&
                    (
                        r3.completed_at ||
                        r3.details?.completed_at ||
                        ['Completed', 'Under Review', 'Passed', 'Failed'].includes(r3.round_status)
                    )
                );
                if (r3Done || data.hr_attempt?.status === 'completed') {
                    setStep('completed');
                }

                // Resolve the real attempt id. Never substitute the
                // application id: the backend treats an application id as a
                // legacy attempt, but only when it genuinely has no attempt
                // row. Fabricating one here hides real failures.
                let resolvedAttemptId = data.hr_attempt?.id || null;
                if (!resolvedAttemptId) {
                    try {
                        const newAtt = await startHRAttempt(applicationId);
                        resolvedAttemptId = newAtt?.id || null;
                    } catch (attErr) {
                        if (mounted) {
                            setLoadError(
                                attErr?.message ||
                                'Could not start your interview session. Please refresh the page or return to your dashboard.'
                            );
                            setLoading(false);
                        }
                        return;
                    }
                }

                if (!mounted) return;
                if (!resolvedAttemptId) {
                    setLoadError('Could not start your interview session. Please refresh the page or return to your dashboard.');
                    setLoading(false);
                    return;
                }
                setAttemptId(resolvedAttemptId);

                // Fetch dynamic questions if available using accurate job_role_id
                try {
                    const roleId = data.application?.job_role_id || data.application?.role_id;
                    const qList = await fetchHRQuestions(roleId, applicationId);
                    if (mounted && Array.isArray(qList) && qList.length > 0) {
                        setQuestions(qList.map((q, idx) => ({
                            id: q.id || `q${idx}`,
                            prompt: q.prompt,
                            isPractice: q.category === 'practice' || q.is_practice === true,
                            category: q.category || 'behavioral',
                        })));
                    }
                } catch {
                    // Retain default questions
                }

                if (mounted) setLoading(false);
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

    const initMedia = useCallback(async () => {
        setPermissionError('');
        if (activeStreamRef.current) {
            try {
                activeStreamRef.current.getTracks().forEach((t) => t.stop());
            } catch {
                /* stream already stopped */
            }
            activeStreamRef.current = null;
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
                const inputs = devices.filter((d) => d.kind === 'audioinput');
                setAudioDevices(inputs);
                const activeId = (settings && settings.deviceId) || selectedDeviceIdRef.current;
                const match = inputs.find((d) => d.deviceId === activeId) || inputs[0];
                if (match) setActiveMicLabel(match.label || 'Default microphone');
            } catch (devErr) {
                console.warn('Could not enumerate microphones:', devErr);
            }

            // Audio level analyzer
            const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            audioCtxRef.current = audioCtx;
            const analyser = audioCtx.createAnalyser();
            analyser.fftSize = 256;
            const source = audioCtx.createMediaStreamSource(stream);
            source.connect(analyser);

            const dataArray = new Uint8Array(analyser.frequencyBinCount);
            const checkVolume = () => {
                if (!activeStreamRef.current) return;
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
        } catch (err) {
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
    }, []);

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
            if (activeStreamRef.current) {
                activeStreamRef.current.getTracks().forEach((track) => track.stop());
                activeStreamRef.current = null;
            }
        };
    }, [initMedia]);

    // 2b. React to microphone mute, disconnect, and device changes.
    useEffect(() => {
        if (!mediaStream) return;
        const audioTracks = mediaStream.getAudioTracks();
        const onEnded = () => {
            setPermissionError('Your microphone disconnected. Please reconnect it and click Retry Connection.');
        };
        const onMute = () => setMicWarning(true);
        const onUnmute = () => setMicWarning(false);
        audioTracks.forEach((t) => {
            t.onended = onEnded;
            t.onmute = onMute;
            t.onunmute = onUnmute;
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
            if (navigator.mediaDevices && navigator.mediaDevices.removeEventListener) {
                navigator.mediaDevices.removeEventListener('devicechange', onDeviceChange);
            }
        };
    }, [mediaStream]);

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

    // 6. Interactive 3-Stage Audio Calibration Gate: Noise Floor -> Voice Clarity -> Playback Self-Check
    const runVoiceTest = () => {
        setVoiceTesting(true);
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

            // Move to stage 2: speak calibration phrase and record 3.5s snippet
            setCalibrationStep('speaking');
            setVoiceHeardText('Noise measured. Please speak the calibration sentence into your mic now...');

            let recordedTestChunks = [];
            let testRecorder = null;
            try {
                const currStream = activeStreamRef.current || mediaStream;
                const audioTracks = currStream ? currStream.getAudioTracks().filter((t) => t.readyState === 'live') : [];
                if (audioTracks.length > 0) {
                    const testStream = new MediaStream(audioTracks);
                    testRecorder = new MediaRecorder(testStream, { audioBitsPerSecond: 128000 });
                    testRecorder.ondataavailable = (e) => {
                        if (e.data && e.data.size > 0) recordedTestChunks.push(e.data);
                    };
                    testRecorder.start(250);
                }
            } catch (recErr) {
                console.warn('Could not start test audio snippet recorder:', recErr);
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
                    try {
                        testRecorder.onstop = async () => {
                            if (recordedTestChunks.length > 0) {
                                const blob = new Blob(recordedTestChunks, { type: selectedMimeTypeRef.current || 'audio/webm' });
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
                                    console.warn('Backend audio verification fallback:', verErr);
                                    setVoiceHeardText('Speech sample recorded. Please listen to ensure your voice is clear and confirm.');
                                } finally {
                                    setVoiceTesting(false);
                                    setCalibrationStep('playback');
                                }
                            } else {
                                setVoiceTesting(false);
                                setCalibrationStep('playback');
                                setVoiceHeardText('No audio recorded. Please ensure your microphone is unmuted.');
                            }
                        };
                        testRecorder.stop();
                    } catch {
                        setVoiceTesting(false);
                        setCalibrationStep('playback');
                    }
                } else {
                    setVoiceTesting(false);
                    setCalibrationStep('playback');
                }
            }, 3800);
        }, 2000);
    };

    // 7. Question timer countdown (starts immediately when step === 'interview')
    useEffect(() => {
        let timer = null;
        if (step === 'interview' && !micWarning) {
            timer = setInterval(() => {
                setTimerSeconds((prev) => {
                    if (prev <= 1) {
                        return 0;
                    }
                    return prev - 1;
                });
            }, 1000);
        }
        return () => {
            if (timer) clearInterval(timer);
        };
    }, [step, currentQuestionIndex, micWarning]);

    // Automatically advance to next question when timer expires
    useEffect(() => {
        if (step === 'interview' && timerSeconds === 0) {
            handleNextQuestion();
        }
    }, [step, timerSeconds]);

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

    // 8. In-browser audio recording for candidate response
    const startAudioRecording = async () => {
        // Stop any existing recorder and discard its chunks to prevent stale events
        if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
            try {
                mediaRecorderRef.current.stop();
            } catch {
                /* recorder already stopped */
            }
        }
        recordingSessionRef.current += 1; // bump session ID to ignore stale ondataavailable events
        const currentSession = recordingSessionRef.current;
        try {
            if (audioCtxRef.current && audioCtxRef.current.state === 'suspended') {
                await audioCtxRef.current.resume().catch(() => {});
            }
            audioChunksRef.current = [];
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
                        },
                    });
                    const newAudioTracks = micStream.getAudioTracks();
                    if (stream) {
                        newAudioTracks.forEach((t) => stream.addTrack(t));
                    } else {
                        stream = micStream;
                        activeStreamRef.current = stream;
                        setMediaStream(stream);
                    }
                    audioTracks = newAudioTracks;
                } catch (micErr) {
                    console.warn('Could not re-acquire mic stream:', micErr);
                }
            }
            if (audioTracks.length === 0) {
                console.warn('No active audio tracks available for recording');
                setIsRecording(true);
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
            const recorder = new MediaRecorder(audioOnlyStream, options);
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
            setIsRecording(true);
        }
    };

    const stopAndUploadAudioAnswer = async (qIndex) => {
        const recorder = mediaRecorderRef.current;
        if (recorder && recorder.state !== 'inactive') {
            await new Promise((resolve) => {
                recorder.onstop = () => resolve();
                try {
                    // Flush any pending audio buffer immediately
                    if (typeof recorder.requestData === 'function') {
                        recorder.requestData();
                    }
                    recorder.stop();
                } catch {
                    resolve();
                }
                setTimeout(resolve, 500);
            });
        }
        setIsRecording(false);

        const q = questions[qIndex];
        const qId = q?.id || `q${qIndex}`;
        const isPracticeQ = Boolean(
            q?.isPractice ||
            qIndex === 0 ||
            qId === 'q0' ||
            qId === 'practice_1' ||
            (q?.prompt && q.prompt.toLowerCase().includes('practice'))
        );

        if (uploadedAnswersRef.current.has(qId)) {
            return true;
        }
        if (!attemptId) {
            setSubmitError('Your interview session is not ready. Please refresh the page.');
            return false;
        }
        if (audioChunksRef.current.length === 0) {
            // Both practice and scored questions require a recorded answer.
            // The practice question is a real microphone check, not a skip.
            setSubmitError(
                'No audio was captured for this answer. Please check that your microphone is unmuted, then record again.'
            );
            return false;
        }

        const audioBlob = new Blob(audioChunksRef.current, { type: selectedMimeTypeRef.current || 'audio/webm' });
        // Measured wall-clock duration is more accurate than the countdown,
        // which pauses while the timer is held for a dead-mic warning.
        const duration = recordingStartedAtRef.current
            ? Math.max(1, Math.round((performance.now() - recordingStartedAtRef.current) / 1000))
            : Math.max(5, 90 - timerSeconds);
        if (isPracticeQ) {
            // The practice question is a real microphone check: it is never
            // scored, but if the server heard no speech it must be re-recorded
            // rather than silently skipped.
            try {
                setSubmittingAnswer(true);
                setSubmitError('');
                const practiceResult = await submitHRAnswer(attemptId, qId, audioBlob, duration);
                const pEval = practiceResult?.evaluation || {};
                const practiceHeard = pEval.evaluation_status === 'practice' && pEval.audible !== false;
                if (!practiceHeard) {
                    setSubmitError("We didn't hear any speech for the practice question — check your mic and record again.");
                    setTimerSeconds(90);
                    audioChunksRef.current = [];
                    recordingSessionRef.current += 1;
                    startAudioRecording();
                    return false;
                }
                audioChunksRef.current = [];
                uploadedAnswersRef.current.add(qId);
                return true;
            } catch (ansErr) {
                console.warn('Practice question audio non-fatal fallback:', ansErr);
                return false;
            } finally {
                setSubmittingAnswer(false);
            }
        }
        try {
            setSubmittingAnswer(true);
            setSubmitError('');
            const submitResult = await submitHRAnswer(attemptId, qId, audioBlob, duration);
            const ev = submitResult?.evaluation || {};
            const hasOverall = ev.scores && ev.scores.overall !== undefined && ev.scores.overall !== null;
            const accepted = ev.evaluation_status === 'completed' && hasOverall;

            if (!accepted) {
                // Do NOT mark this question uploaded. A silent/undecodable clip
                // (no_speech), an STT/evaluator outage, or a missing score must
                // force a re-record instead of advancing.
                const noSpeech = ev.audible === false || ev.evaluation_status === 'no_speech' || ev.reason_code === 'no_speech';
                setSubmitError(noSpeech
                    ? "We didn't hear any speech — check your mic and record again."
                    : "We couldn't score that answer. Please check your connection and record again."
                );
                setTimerSeconds(90); // Reset timer
                audioChunksRef.current = [];
                recordingSessionRef.current += 1; // ignore stale ondataavailable events
                startAudioRecording(); // restart recording for the same question
                return false;
            }
            // Only discard the recording once the server has accepted it, so
            // a failed upload can be retried without re-recording.
            audioChunksRef.current = [];
            uploadedAnswersRef.current.add(qId);
            return true;
        } catch (ansErr) {
            setSubmitError(
                ansErr?.message ||
                'Could not save your answer. Please check your connection and try again.'
            );
            return false;
        } finally {
            setSubmittingAnswer(false);
        }
    };

    const handleStartInterview = async () => {
        if (!consentGiven || !voiceVerified) return;
        if (!attemptId) {
            setSubmitError('Your interview session is not ready. Please refresh the page.');
            return;
        }
        setSubmitError('');
        setStep('interview');
        setTimerSeconds(90);
        setProctorActive(true);
        startAudioRecording();

        // Enter fullscreen mode
        try {
            if (document.documentElement.requestFullscreen) {
                await document.documentElement.requestFullscreen();
            }
        } catch {
            // Fullscreen optional
        }
    };

    const handleNextQuestion = async () => {
        if (isTransitioningRef.current) return;
        isTransitioningRef.current = true;
        try {
            const prevIndex = currentQuestionIndex;
            const saved = await stopAndUploadAudioAnswer(prevIndex);
            if (!saved) {
                // Stay on the current question so the candidate can retry.
                // stopAndUploadAudioAnswer already handles the no-speech case:
                // - shows error message
                // - resets timer to 90
                // - restarts recording for the same question
                // - returns false so we don't advance
                return;
            }
            setTimerSeconds(90); // Reset only after the answer is safely stored

            if (prevIndex < questions.length - 1) {
                setCurrentQuestionIndex(prevIndex + 1);
                setTimeout(() => {
                    startAudioRecording();
                }, 300);
            } else {
                await handleSubmitAttempt(true);
            }
        } finally {
            isTransitioningRef.current = false;
        }
    };

    const handleSubmitAttempt = async (audioAlreadySaved = false) => {
        if (!attemptId) {
            setSubmitError('Your interview session is not ready. Please refresh the page.');
            return;
        }

        if (!audioAlreadySaved) {
            const saved = await stopAndUploadAudioAnswer(currentQuestionIndex);
            if (!saved) return;
        }

        setProctorActive(false);
        await flushEvents();

        try {
            setSubmittingAnswer(true);
            setSubmitError('');
            const result = await submitHRAttempt(attemptId, {
                precheck_data: {
                    camera_ok: true,
                    mic_quality: 'Good',
                    mic_volume_pct: micVolume,
                    noise_level: 'Low Ambient',
                },
                consent_at: consentTimestamp || new Date().toISOString(),
                consent_version: '1.0',
            });
            if (result?.status !== 'completed') {
                throw new Error('The interview could not be finalized. Please try again.');
            }
            setStep('completed');
        } catch (submitErr) {
            // Do not show the completed screen when the server did not accept
            // the submission. Resume proctoring and let the candidate retry.
            setSubmitError(
                submitErr?.message ||
                'Could not submit your interview. Please check your connection and try again.'
            );
            setProctorActive(true);
        } finally {
            setSubmittingAnswer(false);
        }
    };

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
            <Link
                to="/dashboard"
                className="inline-flex items-center gap-2 text-sm font-medium text-slate-600 hover:text-slate-900 mb-6 transition-colors"
            >
                &larr; Candidate Dashboard
            </Link>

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
                                    Noise check &rarr; 3-second spoken sample &rarr; self-playback verification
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
                                            {calibrationStep === 'noise' ? 'Measuring Noise Floor (Stay Silent)...' : 'Recording Sample (Speak Now)...'}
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
                                        <span className="text-slate-400 font-normal">3 seconds recorded</span>
                                    </div>
                                    <AudioTrackPlayer src={testAudioUrl} expectedDurationSec={3} title="Mic Test Recording" />
                                    <div className="pt-1 flex items-center justify-between flex-wrap gap-2">
                                        <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer select-none">
                                            <input
                                                type="checkbox"
                                                checked={clarityConfirmed}
                                                onChange={(e) => {
                                                    setClarityConfirmed(e.target.checked);
                                                    if (e.target.checked) {
                                                        setVoiceVerified(true);
                                                    }
                                                }}
                                                className="w-3.5 h-3.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                                            />
                                            <span>I listened to the recording and my voice is clear and loud</span>
                                        </label>
                                        {!voiceVerified && clarityConfirmed && (
                                            <button
                                                type="button"
                                                onClick={() => setVoiceVerified(true)}
                                                className="text-xs bg-emerald-600 hover:bg-emerald-700 text-white font-semibold px-2.5 py-1 rounded shadow-sm"
                                            >
                                                Confirm Audio
                                            </button>
                                        )}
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
                    {submitError && (
                        <div
                            role="alert"
                            className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-sm mb-4 flex items-center justify-between gap-4"
                        >
                            <span>{submitError}</span>
                            <div className="flex items-center gap-2 shrink-0">
                                <button
                                    type="button"
                                    onClick={() => {
                                        setSubmitError('');
                                        startAudioRecording();
                                    }}
                                    className="px-3 py-1 bg-rose-600 text-white rounded-lg text-xs font-semibold hover:bg-rose-700 transition-colors shadow-2xs cursor-pointer"
                                >
                                    Restart Recording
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
                        {/* Left: Question Prompt & Controls */}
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
                                    <CandidateProctorIndicator />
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
                                    disabled={submittingAnswer}
                                    className="px-5 py-2.5 rounded-lg text-sm font-semibold bg-slate-900 text-white hover:bg-slate-800 disabled:opacity-60 transition-colors shadow-sm"
                                >
                                    {submittingAnswer
                                        ? 'Saving Answer...'
                                        : currentQuestionIndex < questions.length - 1
                                            ? 'Submit & Next Question'
                                            : 'Finish Assessment'}
                                </button>
                            </div>
                        </div>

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

            {/* COMPLETED STEP - DEFERRED EVALUATION (NO INSTANT SCORECARD) */}
            {step === 'completed' && (
                <div>
                    <div className="bg-white rounded-2xl border border-slate-200 p-8 sm:p-12 text-center shadow-sm mb-6">
                        <div className="w-14 h-14 rounded-2xl bg-indigo-50 border border-indigo-100 flex items-center justify-center text-indigo-600 mx-auto mb-4 text-2xl font-bold">
                            ✓
                        </div>
                        <h2 className="text-2xl font-bold text-slate-900 mb-2">
                            Interview Completed Successfully
                        </h2>
                        <p className="text-sm text-slate-600 max-w-xl mx-auto leading-relaxed mb-6">
                            Thank you for completing your spoken interview. Your audio answers and proctoring telemetry have been securely captured and are currently being verified by our recruitment team. Please return to your candidate dashboard later to view your official results and next steps.
                        </p>
                        <div className="flex gap-3 justify-center flex-wrap items-center">
                            <Link
                                to="/dashboard"
                                className="inline-flex items-center px-6 py-2.5 rounded-lg text-sm font-semibold bg-slate-900 text-white hover:bg-slate-800 transition-colors shadow-sm"
                            >
                                Return to Candidate Dashboard &rarr;
                            </Link>
                            {!issueSuccess && (
                                <button
                                    type="button"
                                    onClick={() => setShowIssueModal(true)}
                                    className="text-xs text-slate-500 hover:text-slate-800 underline px-3 py-2 cursor-pointer"
                                >
                                    Report Technical Issue to Recruiter
                                </button>
                            )}
                        </div>
                        {issueSuccess && (
                            <div className="mt-4 p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-xs text-emerald-800 max-w-md mx-auto">
                                ✓ Your issue report was submitted to the recruiter. If reconducted, you will receive an update in your dashboard.
                            </div>
                        )}
                    </div>
                </div>
            )}

            {/* Technical Issue Appeal Modal */}
            {showIssueModal && (
                <div className="fixed inset-0 z-50 bg-black/50 backdrop-blur-xs flex items-center justify-center p-4">
                    <div className="bg-white rounded-2xl border border-slate-200 shadow-xl max-w-md w-full p-6 animate-scale-up">
                        <div className="flex justify-between items-center mb-3">
                            <h3 className="text-base font-bold text-slate-900">
                                Report Technical Issue to Recruiter
                            </h3>
                            <button
                                type="button"
                                onClick={() => setShowIssueModal(false)}
                                className="text-slate-400 hover:text-slate-700 text-lg leading-none cursor-pointer"
                            >
                                &times;
                            </button>
                        </div>
                        <p className="text-xs text-slate-600 leading-relaxed mb-4">
                            If your microphone disconnected, browser closed, or connection was interrupted, provide a brief note below. The recruiter can review and reconduct your interview round.
                        </p>
                        <div className="mb-3">
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Category:
                            </label>
                            <select
                                value={issueType}
                                onChange={(e) => setIssueType(e.target.value)}
                                className="w-full text-xs p-2 border border-slate-300 rounded-lg bg-white outline-none"
                            >
                                <option value="mic_camera_glitch">Microphone / Camera Hardware Disconnect</option>
                                <option value="connection_loss">Internet Disconnected / Audio Upload Failed</option>
                                <option value="browser_crash">Browser Crashed or Window Exited</option>
                                <option value="other">Other Technical Issue</option>
                            </select>
                        </div>
                        <div className="mb-4">
                            <label className="block text-xs font-semibold text-slate-700 mb-1">
                                Description:
                            </label>
                            <textarea
                                value={issueDesc}
                                onChange={(e) => setIssueDesc(e.target.value)}
                                placeholder="Describe what happened during the interview..."
                                className="w-full text-xs p-2.5 border border-slate-300 rounded-lg focus:ring-1 focus:ring-slate-900 outline-none resize-none h-24"
                            />
                        </div>
                        <div className="flex justify-end gap-2">
                            <button
                                type="button"
                                onClick={() => setShowIssueModal(false)}
                                className="px-3.5 py-1.5 text-xs font-medium text-slate-700 bg-white border border-slate-300 rounded-lg hover:bg-slate-50 transition cursor-pointer"
                            >
                                Cancel
                            </button>
                            <button
                                type="button"
                                onClick={async () => {
                                    if (!issueDesc.trim()) return;
                                    setIssueSubmitting(true);
                                    try {
                                        await reportApplicationIssue(applicationId, {
                                            round_number: 3,
                                            issue_type: issueType,
                                            description: issueDesc,
                                        });
                                        setIssueSuccess(true);
                                        setShowIssueModal(false);
                                    } catch (err) {
                                        alert(err.message || 'Could not submit issue report.');
                                    } finally {
                                        setIssueSubmitting(false);
                                    }
                                }}
                                disabled={issueSubmitting || !issueDesc.trim()}
                                className="px-4 py-1.5 text-xs font-semibold text-white bg-slate-900 hover:bg-slate-800 disabled:opacity-50 rounded-lg transition cursor-pointer"
                            >
                                {issueSubmitting ? 'Submitting...' : 'Submit Report'}
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}


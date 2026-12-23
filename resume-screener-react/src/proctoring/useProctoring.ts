/**
 * useProctoring Hook.
 * In-Browser Proctoring Pipeline coordinating:
 * Detection Layer -> Temporal Rule Engine -> Alert Manager -> Evidence Capture -> Batched Event Upload.
 */

import { useEffect, useRef, useState, useCallback } from 'react';
import { FaceLandmarker } from '@mediapipe/tasks-vision';
import { supabase } from '../lib/supabase';
import { API_URL } from '../lib/apiUrl';
import { RuleEngine } from './engine/ruleEngine';
import { DetectorManager } from './detectors/detectorManager';
import {
  captureAndUploadEvidence,
  captureIntervalSnapshot,
  SnapshotUploadFailure,
} from './evidence/evidenceCapture';
import {
  capProctoringBuffer,
  classifyProctoringFailure,
  MAX_PROCTOR_BUFFER_SIZE,
} from './eventRetry';
import { EmittedProctorEvent, FrameResult, RuleStateType } from './types';
import { DEFAULT_PROCTOR_CONFIG, ProctorEngineConfig } from './config';

const API_BASE = API_URL;

export interface UseProctoringOptions {
  isActive?: boolean;
  currentQuestionId?: string | null;
  onViolation?: (event: EmittedProctorEvent) => void;
  fps?: number;
  enableDebug?: boolean;
  engineConfig?: Partial<ProctorEngineConfig>;
}

export interface DebugInfo {
  fps: number;
  faceCount: number;
  personCount: number;
  gaze: string;
  yaw: number;
  pitch: number;
  phoneDetected: boolean;
  laptopDetected: boolean;
  ruleStates: Record<string, { state: RuleStateType; elapsedSec: number }>;
  detectorReady: boolean;
  bufferedEventsCount: number;
}

export function useProctoring(attemptId: string | null, options: UseProctoringOptions = {}) {
  const {
    isActive = true,
    currentQuestionId = null,
    onViolation,
    fps = DEFAULT_PROCTOR_CONFIG.fps,
    enableDebug: propDebug = false,
    engineConfig,
  } = options;

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const [active, setActiveState] = useState<boolean>(isActive);
  const [detectorReady, setDetectorReady] = useState<boolean>(false);
  const [proctorDegraded, setProctorDegraded] = useState<boolean>(false);
  const [proctorDegradedReason, setProctorDegradedReason] = useState<string | null>(null);
  const [debugInfo, setDebugInfo] = useState<DebugInfo>({
    fps,
    faceCount: 1,
    personCount: 1,
    gaze: 'NORMAL',
    yaw: 0,
    pitch: 0,
    phoneDetected: false,
    laptopDetected: false,
    ruleStates: {},
    detectorReady: false,
    bufferedEventsCount: 0,
  });

  // URL override for debug mode (?proctorDebug=1)
  const isDebugMode = propDebug || (typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('proctorDebug') === '1');

  const attemptIdRef = useRef<string | null>(attemptId);
  attemptIdRef.current = attemptId;

  const onViolationRef = useRef(onViolation);
  onViolationRef.current = onViolation;

  const ruleEngineRef = useRef<RuleEngine | null>(null);
  const detectorManagerRef = useRef<DetectorManager>(new DetectorManager());
  const eventBufferRef = useRef<EmittedProctorEvent[]>([]);
  const isFlushingRef = useRef<boolean>(false);
  const terminalAttemptIdRef = useRef<string | null>(null);
  const notFoundStreakRef = useRef<number>(0);
  const lastIntervalSnapshotRef = useRef<number>(Date.now());
  const lastBoxesRef = useRef<any[]>([]);
  const authTokenRef = useRef<string>('');
  const flushEventsRef = useRef<() => Promise<void>>(async () => {});
  const currentQuestionIdRef = useRef<string | null>(currentQuestionId);
  currentQuestionIdRef.current = currentQuestionId;
  const flushDegradedRef = useRef<boolean>(false);
  const snapshotDegradedRef = useRef<boolean>(false);

  const updateProctorHealth = useCallback((reason?: string | null) => {
    const degraded = flushDegradedRef.current || snapshotDegradedRef.current;
    setProctorDegraded(degraded);
    setProctorDegradedReason(degraded ? (reason || 'Telemetry upload interrupted — retrying.') : null);
  }, []);

  const pushToEventBuffer = useCallback(
    (incoming: EmittedProctorEvent[], { prepend = false } = {}) => {
      const combined = prepend
        ? [...incoming, ...eventBufferRef.current]
        : [...eventBufferRef.current, ...incoming];
      const { events, droppedCount } = capProctoringBuffer(
        combined,
        MAX_PROCTOR_BUFFER_SIZE
      );
      eventBufferRef.current = events;
      if (droppedCount > 0) {
        flushDegradedRef.current = true;
        updateProctorHealth(
          `Proctoring buffer reached ${MAX_PROCTOR_BUFFER_SIZE} events; oldest routine events were dropped.`
        );
      }
    },
    [updateProctorHealth]
  );

  const handleSnapshotSuccess = useCallback(() => {
    snapshotDegradedRef.current = false;
    updateProctorHealth();
  }, [updateProctorHealth]);

  const handleSnapshotError = useCallback(
    (failure: SnapshotUploadFailure) => {
      snapshotDegradedRef.current = true;
      updateProctorHealth(failure.error || 'Snapshot upload failed — retrying.');
      pushToEventBuffer([
        {
          type: 'SNAPSHOT_UPLOAD_FAILED',
          severity: 'SAFE',
          started_at: new Date().toISOString(),
          offset_seconds: ruleEngineRef.current?.getElapsedOffsetSeconds() ?? 0,
          duration_seconds: 0,
          question_id: currentQuestionIdRef.current,
          confidence: 1.0,
          meta: {
            event_type: failure.eventType,
            status: failure.status ?? null,
            error: failure.error,
          },
          kind: 'system',
        },
      ]);
    },
    [pushToEventBuffer, updateProctorHealth]
  );

  const handleSnapshotTerminal = useCallback((statusCode: number) => {
    const liveId = attemptIdRef.current;
    if (liveId && (statusCode === 403 || statusCode === 409)) {
      terminalAttemptIdRef.current = liveId;
      eventBufferRef.current = [];
    }
  }, []);

  // Keep the current access token available synchronously. beforeunload cannot
  // await supabase.auth.getSession(), so the unload flush reads this ref.
  useEffect(() => {
    let mounted = true;

    supabase.auth
      .getSession()
      .then(({ data }) => {
        if (mounted) authTokenRef.current = data?.session?.access_token || '';
      })
      .catch(() => {
        // The regular flush will retry the session lookup.
      });

    const { data: authSubscription } = supabase.auth.onAuthStateChange((_event, session) => {
      authTokenRef.current = session?.access_token || '';
    });

    return () => {
      mounted = false;
      authSubscription?.subscription?.unsubscribe?.();
    };
  }, []);

  // 1. Initialize RuleEngine with dynamic ref access
  if (!ruleEngineRef.current) {
    ruleEngineRef.current = new RuleEngine(engineConfig || {}, async (event) => {
      // Trigger optional callback via ref
      if (onViolationRef.current) {
        onViolationRef.current(event);
      }

      // If violation, capture annotated evidence image using live attemptId
      const liveAttemptId = attemptIdRef.current;
      if (!liveAttemptId || terminalAttemptIdRef.current === liveAttemptId) {
        return;
      }
      if (event.kind === 'violation' && !event.is_update && videoRef.current) {
        try {
          const snapshotPath = await captureAndUploadEvidence(
            videoRef.current,
            liveAttemptId,
            event,
            lastBoxesRef.current,
            API_BASE,
            {
              onSuccess: handleSnapshotSuccess,
              onError: handleSnapshotError,
              onTerminal: handleSnapshotTerminal,
            }
          );
          if (snapshotPath) {
            event.snapshot_path = snapshotPath;
          }
        } catch {
          // Non-fatal
        }
      }

      // Queue in memory buffer (capped)
      pushToEventBuffer([event]);

      // Auto-flush if buffer is large. Use the ref so this long-lived engine
      // callback never captures the first render's attemptId.
      if (eventBufferRef.current.length >= 10) {
        void flushEventsRef.current();
      }
    });
  }

  // Sync active state and question id
  const setActive = useCallback((newActive: boolean) => {
    setActiveState(newActive);
    ruleEngineRef.current?.setActive(newActive);
  }, []);

  useEffect(() => {
    setActive(isActive);
  }, [isActive, setActive]);

  useEffect(() => {
    ruleEngineRef.current?.setQuestionId(currentQuestionId);
  }, [currentQuestionId]);

  // A new attempt must not inherit a terminal/404/degraded decision from the previous one.
  useEffect(() => {
    terminalAttemptIdRef.current = null;
    notFoundStreakRef.current = 0;
    flushDegradedRef.current = false;
    snapshotDegradedRef.current = false;
    setProctorDegraded(false);
    setProctorDegradedReason(null);
  }, [attemptId]);

  // 2. Resilient Batched Event Flush
  const flushEvents = useCallback(async (flushOptions?: { timeoutMs?: number }) => {
    const liveAttemptId = attemptIdRef.current;
    if (!liveAttemptId || eventBufferRef.current.length === 0 || isFlushingRef.current) {
      return;
    }
    if (terminalAttemptIdRef.current === liveAttemptId) {
      eventBufferRef.current = [];
      return;
    }

    const timeoutMs = Math.max(1000, Number(flushOptions?.timeoutMs) || 15000);
    isFlushingRef.current = true;
    const batch = [...eventBufferRef.current];
    eventBufferRef.current = [];

    try {
      let token = authTokenRef.current;
      try {
        const { data } = await supabase.auth.getSession();
        token = data?.session?.access_token || token;
        authTokenRef.current = token;
      } catch {
        // Ignore auth error and use the last known token
      }

      const body = JSON.stringify({
        events: batch.map((e) => ({
          event_type: e.type,
          severity: e.severity,
          duration_seconds: e.duration_seconds || 0,
          confidence: e.confidence || 1.0,
          kind: e.kind || 'violation',
          is_update: Boolean(e.is_update),
          started_at: e.started_at,
          offset_seconds: e.offset_seconds || 0,
          question_id: e.question_id,
          meta: e.meta || {},
          snapshot_path: e.snapshot_path || null,
        })),
      });
      const send = async () => {
        const headers: Record<string, string> = { 'Content-Type': 'application/json' };
        if (token) {
          headers['Authorization'] = `Bearer ${token}`;
        }
        const controller = new AbortController();
        const timerId = setTimeout(() => controller.abort(), timeoutMs);
        try {
          return await fetch(`${API_BASE}/round3/attempts/${liveAttemptId}/events`, {
            method: 'POST',
            headers,
            body,
            signal: controller.signal,
          });
        } finally {
          clearTimeout(timerId);
        }
      };

      let response = await send();
      if (response.status === 401) {
        // The access token expired while the interview was running. Refresh it
        // once and retry the same batch instead of dropping telemetry.
        try {
          const { data } = await supabase.auth.refreshSession();
          token = data?.session?.access_token || token;
          authTokenRef.current = token;
        } catch {
          // Keep the old token; the next flush will try again.
        }
        response = await send();
      }

      if (response.ok) {
        notFoundStreakRef.current = 0;
        flushDegradedRef.current = false;
        updateProctorHealth();
      } else {
        let verifiedAttemptStatus: string | null | undefined;
        let statusCheckTransient = false;
        if (response.status === 404) {
          // Verify whether the attempt is actually terminal before dropping events.
          try {
            const headers: Record<string, string> = {};
            if (token) headers['Authorization'] = `Bearer ${token}`;
            const statusResp = await fetch(
              `${API_BASE}/round3/attempts/${liveAttemptId}/status`,
              { method: 'GET', headers }
            );
            if (statusResp.ok) {
              const statusPayload = await statusResp.json().catch(() => null);
              verifiedAttemptStatus = statusPayload?.status || null;
            } else if (statusResp.status === 403 || statusResp.status === 409) {
              verifiedAttemptStatus = 'completed';
            } else if (statusResp.status !== 404) {
              // 503 / 5xx / 429: lookup itself is unhealthy, never mark terminal.
              statusCheckTransient = true;
            }
          } catch {
            statusCheckTransient = true;
          }
        }

        const action = statusCheckTransient
          ? 'retry'
          : classifyProctoringFailure(
              response.status,
              notFoundStreakRef.current,
              verifiedAttemptStatus
            );
        if (action === 'terminal') {
          // Only a confirmed terminal status (completed/forbidden or a repeated
          // authoritative 404) stops the pipeline.
          terminalAttemptIdRef.current = liveAttemptId;
          eventBufferRef.current = [];
        } else {
          if (response.status === 404 && !statusCheckTransient && verifiedAttemptStatus !== 'in_progress') {
            notFoundStreakRef.current += 1;
          } else {
            notFoundStreakRef.current = 0;
          }
          // 401 (after refresh), non-terminal 404, 422 and 5xx keep the
          // unconfirmed events (up to buffer cap) for a later retry.
          pushToEventBuffer(batch, { prepend: true });
          flushDegradedRef.current = true;
          updateProctorHealth(`Proctoring event upload returned HTTP ${response.status} — retrying.`);
        }
      }
    } catch {
      // Re-queue with backoff without blocking candidate UI
      pushToEventBuffer(batch, { prepend: true });
      flushDegradedRef.current = true;
      updateProctorHealth('Proctoring event upload interrupted — retrying.');
    } finally {
      isFlushingRef.current = false;
    }
  }, [pushToEventBuffer, updateProctorHealth]);

  useEffect(() => {
    flushEventsRef.current = flushEvents;
  }, [flushEvents]);

  // 3. Periodic flush timer (every 15s) and unload flush
  useEffect(() => {
    const timer = setInterval(() => {
      void flushEventsRef.current();
    }, 15000);

    const handleBeforeUnload = () => {
      const liveId = attemptIdRef.current;
      if (!liveId || terminalAttemptIdRef.current === liveId || eventBufferRef.current.length === 0) return;
      const payload = JSON.stringify({
        events: eventBufferRef.current.map((e) => ({
          event_type: e.type,
          severity: e.severity,
          duration_seconds: e.duration_seconds || 0,
          confidence: e.confidence || 1.0,
          kind: e.kind || 'violation',
          is_update: Boolean(e.is_update),
          started_at: e.started_at,
          offset_seconds: e.offset_seconds || 0,
          question_id: e.question_id,
          meta: e.meta || {},
          snapshot_path: e.snapshot_path || null,
        })),
      });

      const headers: Record<string, string> = { 'Content-Type': 'application/json' };
      const token = authTokenRef.current;
      if (token) {
        headers['Authorization'] = `Bearer ${token}`;
      }

      try {
        fetch(`${API_BASE}/round3/attempts/${liveId}/events`, {
          method: 'POST',
          headers,
          body: payload,
          keepalive: true,
        }).catch(() => {});
      } catch {
        // Nothing else can authenticate a beacon request; the periodic flush
        // will have already persisted most events.
      }
    };

    window.addEventListener('beforeunload', handleBeforeUnload);

    return () => {
      clearInterval(timer);
      window.removeEventListener('beforeunload', handleBeforeUnload);
      void flushEventsRef.current();
    };
  }, []);

  // 4. Initialize MediaPipe Detectors
  useEffect(() => {
    let mounted = true;
    detectorManagerRef.current.initialize((err) => {
      // Graceful degradation: emit DETECTOR_UNAVAILABLE event, show nothing alarming to candidate
      ruleEngineRef.current?.feedDirectEvent('DETECTOR_UNAVAILABLE', { error: err });
    }).then((ready) => {
      if (mounted) {
        setDetectorReady(ready);
        setDebugInfo((prev) => ({
          ...prev,
          detectorReady: ready,
        }));
      }
    });

    return () => {
      mounted = false;
    };
  }, []);

  // 5. Browser Proctoring Listeners (Tab switch, fullscreen exit, permissions)
  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        ruleEngineRef.current?.feedDirectEvent('TAB_SWITCH', {
          timestamp: new Date().toISOString(),
          reason: 'visibility_hidden',
        });
        // Persist any buffered telemetry while the page is still alive.
        void flushEventsRef.current();
      }
    };

    const handleFullscreenChange = () => {
      if (!document.fullscreenElement) {
        ruleEngineRef.current?.feedDirectEvent('FULLSCREEN_EXIT', {
          timestamp: new Date().toISOString(),
          reason: 'fullscreen_exited',
        });
      }
    };

    document.addEventListener('visibilitychange', handleVisibilityChange);
    document.addEventListener('fullscreenchange', handleFullscreenChange);

    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      document.removeEventListener('fullscreenchange', handleFullscreenChange);
    };
  }, []);

  // 6. Main Detection & Analysis Loop (~4 fps)
  // Runs continuously while video is playing; temporal rule evaluation runs only when active
  useEffect(() => {
    const intervalMs = Math.round(1000 / fps);
    const loopInterval = setInterval(() => {
      const video = videoRef.current;
      if (!video || video.readyState < 2 || video.paused || video.ended) {
        return;
      }

      // Run detection cycle
      const frame: FrameResult = detectorManagerRef.current.processFrame(video);
      lastBoxesRef.current = frame.boxes;

      // Only feed temporal rule engine and capture snapshots during active interview
      if (active) {
        ruleEngineRef.current?.feedFrame(frame);

        // Routine interval snapshot (every 15s during answers)
        const now = Date.now();
        const liveAttemptId = attemptIdRef.current;
        if (
          now - lastIntervalSnapshotRef.current >= 15000 &&
          liveAttemptId &&
          terminalAttemptIdRef.current !== liveAttemptId
        ) {
          lastIntervalSnapshotRef.current = now;
          captureIntervalSnapshot(video, liveAttemptId, API_BASE, {
            onSuccess: handleSnapshotSuccess,
            onError: handleSnapshotError,
            onTerminal: handleSnapshotTerminal,
          }).then((path) => {
            if (path) {
              pushToEventBuffer([
                {
                  type: 'INTERVAL_SNAPSHOT',
                  severity: 'SAFE',
                  started_at: new Date().toISOString(),
                  offset_seconds: ruleEngineRef.current?.getElapsedOffsetSeconds() ?? 0,
                  duration_seconds: 0,
                  question_id: currentQuestionId,
                  confidence: 1.0,
                  meta: { kind: 'interval' },
                  kind: 'interval',
                  snapshot_path: path,
                },
              ]);
            }
          });
        }
      }

      // Always update telemetry & debug state so precheck screen can verify face and status
      const ruleStates = ruleEngineRef.current?.getAllStates() || {};
      setDebugInfo({
        fps,
        faceCount: frame.face_count,
        personCount: frame.person_count,
        gaze: frame.gaze_status,
        yaw: frame.yaw || 0,
        pitch: frame.pitch || 0,
        phoneDetected: frame.phone_detected,
        laptopDetected: frame.laptop_detected,
        ruleStates,
        detectorReady: detectorManagerRef.current.isReady(),
        bufferedEventsCount: eventBufferRef.current.length,
      });

      // Render live AI Face Mesh & Visual Tracking on canvas
      const canvas = canvasRef.current;
      if (canvas) {
        if (canvas.width !== (video.videoWidth || 640) || canvas.height !== (video.videoHeight || 480)) {
          canvas.width = video.videoWidth || 640;
          canvas.height = video.videoHeight || 480;
        }
        const ctx = canvas.getContext('2d');
        if (ctx) {
          ctx.clearRect(0, 0, canvas.width, canvas.height);

          // 1. Draw 3D Face Mesh Wireframe & Contours for each detected face
          if (frame.landmarks && frame.landmarks.length > 0) {
            const isMultiple = frame.face_count > 1 || frame.person_count > 1;

            for (let f = 0; f < frame.landmarks.length; f++) {
              const landmarks = frame.landmarks[f];
              const isPrimary = f === 0 && !isMultiple;

              // Color scheme: Cyber cyan for single face, alert coral/red if multiple faces detected
              const meshColor = isPrimary ? 'rgba(56, 189, 248, 0.22)' : 'rgba(244, 63, 94, 0.4)';
              const contourColor = isPrimary ? 'rgba(56, 189, 248, 0.8)' : 'rgba(244, 63, 94, 0.95)';
              const pointColor = isPrimary ? '#38bdf8' : '#f43f5e';

              // Tessellation wireframe
              ctx.strokeStyle = meshColor;
              ctx.lineWidth = 0.75;
              ctx.beginPath();
              const tess = FaceLandmarker.FACE_LANDMARKS_TESSELATION;
              if (tess) {
                for (let i = 0; i < tess.length; i++) {
                  const conn = tess[i];
                  const p1 = landmarks[conn.start];
                  const p2 = landmarks[conn.end];
                  if (p1 && p2) {
                    ctx.moveTo(p1.x * canvas.width, p1.y * canvas.height);
                    ctx.lineTo(p2.x * canvas.width, p2.y * canvas.height);
                  }
                }
                ctx.stroke();
              }

              // Facial contours (eyes, lips, face oval, eyebrows)
              ctx.strokeStyle = contourColor;
              ctx.lineWidth = 1.5;
              ctx.beginPath();
              const contours = FaceLandmarker.FACE_LANDMARKS_CONTOURS;
              if (contours) {
                for (let i = 0; i < contours.length; i++) {
                  const conn = contours[i];
                  const p1 = landmarks[conn.start];
                  const p2 = landmarks[conn.end];
                  if (p1 && p2) {
                    ctx.moveTo(p1.x * canvas.width, p1.y * canvas.height);
                    ctx.lineTo(p2.x * canvas.width, p2.y * canvas.height);
                  }
                }
                ctx.stroke();
              }

              // Key landmark tracker nodes
              const keyPoints = [1, 33, 263, 61, 291, 10, 152];
              ctx.fillStyle = pointColor;
              for (const idx of keyPoints) {
                const pt = landmarks[idx];
                if (pt) {
                  ctx.beginPath();
                  ctx.arc(pt.x * canvas.width, pt.y * canvas.height, 2, 0, 2 * Math.PI);
                  ctx.fill();
                }
              }
            }
          }

          // 2. Draw object bounding boxes (phones, secondary devices, or all boxes if in debug mode)
          const boxesToDraw = isDebugMode
            ? frame.boxes
            : frame.boxes.filter((b) => b.label === 'phone' || b.label === 'screen' || b.label === 'secondary_face');

          if (boxesToDraw.length > 0) {
            ctx.lineWidth = 2.5;
            ctx.font = 'bold 13px sans-serif';

            for (const box of boxesToDraw) {
              const isNorm = box.x <= 1.0 && box.width <= 1.0;
              const bx = isNorm ? box.x * canvas.width : box.x;
              const by = isNorm ? box.y * canvas.height : box.y;
              const bw = isNorm ? box.width * canvas.width : box.width;
              const bh = isNorm ? box.height * canvas.height : box.height;

              const isPhoneBox = box.label === 'phone';
              ctx.strokeStyle = isPhoneBox ? '#ef4444' : box.label === 'face' ? '#38bdf8' : '#f59e0b';
              ctx.strokeRect(bx, by, bw, bh);

              const tagText = `${box.label.toUpperCase()} ${Math.round(box.confidence * 100)}%`;
              ctx.fillStyle = isPhoneBox ? 'rgba(239, 68, 68, 0.9)' : 'rgba(15, 23, 42, 0.85)';
              ctx.fillRect(bx, Math.max(0, by - 22), ctx.measureText(tagText).width + 12, 22);
              ctx.fillStyle = '#ffffff';
              ctx.fillText(tagText, bx + 6, Math.max(15, by - 6));
            }
          }
        }
      }
    }, intervalMs);

    return () => {
      clearInterval(loopInterval);
    };
  }, [active, fps, isDebugMode, currentQuestionId]);

  // Dev simulation helper & direct event emitter
  const emitDirectEvent = useCallback((type: string, meta?: Record<string, unknown>) => {
    ruleEngineRef.current?.feedDirectEvent(type, meta || {});
  }, []);

  const simulateEvent = useCallback((type: string) => {
    ruleEngineRef.current?.feedDirectEvent(type, { simulated: true });
  }, []);

  return {
    videoRef,
    canvasRef,
    isActive: active,
    setActive,
    detectorReady,
    proctorDegraded,
    proctorDegradedReason,
    emitDirectEvent,
    simulateEvent,
    debugInfo,
    flushEvents,
    isDebugMode,
  };
}

export default useProctoring;


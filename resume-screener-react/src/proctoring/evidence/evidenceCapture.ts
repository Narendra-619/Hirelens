/**
 * In-Browser Evidence Capture.
 * Downscales video frames to 640px JPEG (0.7 quality), annotates detection boxes & violation overlays,
 * and handles resilient uploads to storage.
 */

import { DetectedBox, EmittedProctorEvent } from '../types';
import { supabase } from '../../lib/supabase';

const LAST_EVIDENCE_TIME: Record<string, number> = {};
const EVIDENCE_THROTTLE_MS = 10000; // Max 1 evidence image per type per 10s

export interface SnapshotUploadFailure {
  status?: number;
  error: string;
  eventType: string;
}

export interface SnapshotUploadOptions {
  maxAttempts?: number;
  retryDelayMs?: number;
  onSuccess?: () => void;
  onError?: (failure: SnapshotUploadFailure) => void;
  onTerminal?: (status: number) => void;
}

const waitMs = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export async function uploadSnapshotBlob(
  blob: Blob,
  attemptId: string,
  eventType: string,
  apiBaseUrl: string = '',
  options: SnapshotUploadOptions = {}
): Promise<string | null> {
  const maxAttempts = Math.max(1, Number(options.maxAttempts) || 2);
  const retryDelayMs = Math.max(0, options.retryDelayMs ?? 400);
  const targetUrl = `${apiBaseUrl}/round3/attempts/${attemptId}/snapshots?event_type=${encodeURIComponent(eventType)}`;

  let token = '';
  try {
    const { data } = await supabase.auth.getSession();
    token = data?.session?.access_token || '';
  } catch {
    // Proceed; a 401 below will attempt refreshSession.
  }

  let refreshed = false;
  let lastStatus: number | undefined;
  let lastError = 'Snapshot upload failed';

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      const formData = new FormData();
      formData.append('file', blob, `${eventType}_${Date.now()}.jpg`);

      const response = await fetch(targetUrl, {
        method: 'POST',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: formData,
      });

      if (response.status === 401 && !refreshed) {
        refreshed = true;
        try {
          const { data } = await supabase.auth.refreshSession();
          token = data?.session?.access_token || token;
        } catch {
          // Keep existing token and allow retry loop to handle failure.
        }
        const retryForm = new FormData();
        retryForm.append('file', blob, `${eventType}_${Date.now()}.jpg`);
        const retryResp = await fetch(targetUrl, {
          method: 'POST',
          headers: token ? { Authorization: `Bearer ${token}` } : {},
          body: retryForm,
        });
        if (retryResp.ok) {
          const data = await retryResp.json();
          options.onSuccess?.();
          return data?.storage_path || null;
        }
        lastStatus = retryResp.status;
        lastError = `Snapshot upload HTTP ${retryResp.status}`;
      } else if (response.ok) {
        const data = await response.json();
        options.onSuccess?.();
        return data?.storage_path || null;
      } else {
        lastStatus = response.status;
        lastError = `Snapshot upload HTTP ${response.status}`;
      }

      if (lastStatus === 403 || lastStatus === 409) {
        options.onTerminal?.(lastStatus);
        options.onError?.({ status: lastStatus, error: lastError, eventType });
        return null;
      }
    } catch (uploadErr: any) {
      lastStatus = undefined;
      lastError = uploadErr?.message || String(uploadErr || 'Network error');
    }

    if (attempt < maxAttempts && retryDelayMs > 0) {
      await waitMs(retryDelayMs * attempt);
    }
  }

  console.warn('Evidence snapshot upload failed after retries:', {
    attemptId,
    eventType,
    status: lastStatus,
    error: lastError,
  });
  options.onError?.({ status: lastStatus, error: lastError, eventType });
  return null;
}

export async function captureAndUploadEvidence(
  video: HTMLVideoElement,
  attemptId: string,
  event: EmittedProctorEvent,
  boxes: DetectedBox[] = [],
  apiBaseUrl: string = '',
  options: SnapshotUploadOptions = {}
): Promise<string | null> {
  const type = event.type;
  const now = Date.now();

  // Throttle per type (max 1 screenshot per type per 10s)
  if (LAST_EVIDENCE_TIME[type] && now - LAST_EVIDENCE_TIME[type] < EVIDENCE_THROTTLE_MS) {
    return null;
  }
  LAST_EVIDENCE_TIME[type] = now;

  const canvas = document.createElement('canvas');
  const targetWidth = 640;
  const videoWidth = video.videoWidth || 640;
  const videoHeight = video.videoHeight || 480;
  const scale = targetWidth / videoWidth;
  const targetHeight = Math.round(videoHeight * scale);

  canvas.width = targetWidth;
  canvas.height = targetHeight;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;

  // 1. Draw raw video frame
  ctx.drawImage(video, 0, 0, targetWidth, targetHeight);

  // 2. Draw annotated bounding boxes
  ctx.lineWidth = 2;
  ctx.font = '12px Inter, sans-serif';

  for (const box of boxes) {
    // Normalise coordinates if necessary
    const isNorm = box.x <= 1.0 && box.width <= 1.0;
    const bx = isNorm ? box.x * targetWidth : box.x * scale;
    const by = isNorm ? box.y * targetHeight : box.y * scale;
    const bw = isNorm ? box.width * targetWidth : box.width * scale;
    const bh = isNorm ? box.height * targetHeight : box.height * scale;

    ctx.strokeStyle = '#ef4444'; // Red bounding box
    ctx.strokeRect(bx, by, bw, bh);

    // Box label tag
    const tagText = `${box.label.toUpperCase()} (${Math.round(box.confidence * 100)}%)`;
    ctx.fillStyle = 'rgba(239, 68, 68, 0.85)';
    ctx.fillRect(bx, Math.max(0, by - 18), ctx.measureText(tagText).width + 8, 18);
    ctx.fillStyle = '#ffffff';
    ctx.fillText(tagText, bx + 4, Math.max(12, by - 4));
  }

  // 3. Draw bottom violation metadata banner
  const bannerHeight = 36;
  ctx.fillStyle = 'rgba(15, 23, 42, 0.88)';
  ctx.fillRect(0, targetHeight - bannerHeight, targetWidth, bannerHeight);

  // Accent stripe based on severity
  ctx.fillStyle = event.severity === 'CRITICAL' ? '#ef4444' : event.severity === 'HIGH' ? '#f59e0b' : '#3b82f6';
  ctx.fillRect(0, targetHeight - bannerHeight, 6, bannerHeight);

  ctx.fillStyle = '#f8fafc';
  ctx.font = 'bold 12px Inter, sans-serif';
  ctx.fillText(`[VIOLATION] ${event.type}`, 14, targetHeight - 18);

  ctx.font = 'normal 11px Inter, sans-serif';
  ctx.fillStyle = '#94a3b8';
  const timeStr = new Date().toLocaleTimeString();
  const metaText = `Severity: ${event.severity} | Question: ${event.question_id || 'N/A'} | ${timeStr}`;
  ctx.fillText(metaText, targetWidth - ctx.measureText(metaText).width - 12, targetHeight - 18);

  // 4. Export JPEG blob & upload with retry and error reporting
  return new Promise((resolve) => {
    canvas.toBlob(
      async (blob) => {
        if (!blob) {
          options.onError?.({
            error: 'Could not encode snapshot image',
            eventType: type,
          });
          resolve(null);
          return;
        }
        const path = await uploadSnapshotBlob(blob, attemptId, type, apiBaseUrl, options);
        resolve(path);
      },
      'image/jpeg',
      0.7
    );
  });
}

export async function captureIntervalSnapshot(
  video: HTMLVideoElement,
  attemptId: string,
  apiBaseUrl: string = '',
  options: SnapshotUploadOptions = {}
): Promise<string | null> {
  const canvas = document.createElement('canvas');
  const targetWidth = 640;
  const videoWidth = video.videoWidth || 640;
  const videoHeight = video.videoHeight || 480;
  const scale = targetWidth / videoWidth;
  const targetHeight = Math.round(videoHeight * scale);

  canvas.width = targetWidth;
  canvas.height = targetHeight;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;

  ctx.drawImage(video, 0, 0, targetWidth, targetHeight);

  return new Promise((resolve) => {
    canvas.toBlob(
      async (blob) => {
        if (!blob) {
          options.onError?.({
            error: 'Could not encode interval snapshot image',
            eventType: 'interval',
          });
          resolve(null);
          return;
        }
        const path = await uploadSnapshotBlob(
          blob,
          attemptId,
          'interval',
          apiBaseUrl,
          options
        );
        resolve(path);
      },
      'image/jpeg',
      0.7
    );
  });
}


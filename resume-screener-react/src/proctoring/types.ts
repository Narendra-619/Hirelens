import { SeverityLevel } from './config';

export interface DetectedBox {
  label: string;
  confidence: number;
  x: number; // Normalized [0, 1]
  y: number;
  width: number;
  height: number;
}

export type GazeStatus = 'NORMAL' | 'AWAY';

export interface FrameResult {
  t: number; // Timestamp in milliseconds (performance.now() or Date.now())
  face_present: boolean;
  face_count: number;
  person_count: number;
  phone_detected: boolean;
  phone_conf: number;
  laptop_detected: boolean;
  laptop_conf: number;
  book_detected: boolean;
  gaze_status: GazeStatus;
  boxes: DetectedBox[];
  yaw?: number;
  pitch?: number;
  landmarks?: any[][]; // 3D facial mesh landmarks for each detected face
}

export type RuleStateType = 'IDLE' | 'PENDING' | 'ACTIVE';

export interface RuleTrackerState {
  state: RuleStateType;
  firstTriggerTime: number | null;
  activeStartTime: number | null;
  /** Wall-clock epoch ms captured when the episode became ACTIVE. */
  activeStartEpoch: number | null;
  /** Confidence observed when the episode started. */
  lastConfidence: number | null;
  lastClearTime: number | null;
  lastEmittedTime: number | null;
  conditionHistory: { t: number; match: boolean }[];
  currentEventId: string | null;
}

export interface EmittedProctorEvent {
  type: string;
  severity: SeverityLevel;
  started_at: string;
  offset_seconds: number;
  duration_seconds: number;
  question_id: string | null;
  confidence: number;
  meta: Record<string, any>;
  kind: 'violation' | 'interval' | 'direct' | 'system';
  snapshot_path?: string;
  is_update?: boolean; // True when updating duration on episode end
}


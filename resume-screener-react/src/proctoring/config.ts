/**
 * Proctoring configuration for the in-browser pipeline.
 * All thresholds are time-based (seconds).
 */

export type SeverityLevel = 'SAFE' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';

export interface RuleThresholdConfig {
  thresholdSeconds: number;
  windowSeconds: number;
  smoothingRatio: number;
  clearSeconds: number;
  cooldownSeconds: number;
  severity: SeverityLevel;
}

export interface ProctorEngineConfig {
  fps: number;
  objectDetectionCycleInterval: number;
  phoneConfidenceThreshold: number;
  laptopConfidenceThreshold: number;
  personConfidenceThreshold: number;
  bookConfidenceThreshold: number;
  gaze: {
    yawLimitDeg: number;
    pitchLimitDeg: number;
  };
  rules: {
    FACE_MISSING: RuleThresholdConfig;
    MULTIPLE_PERSONS: RuleThresholdConfig;
    PHONE_DETECTED: RuleThresholdConfig;
    LAPTOP_DETECTED: RuleThresholdConfig;
    GAZE_AWAY: RuleThresholdConfig;
    SUSPICIOUS_OBJECT: RuleThresholdConfig;
  };
  directSeverity: Record<string, SeverityLevel>;
}

export const DEFAULT_PROCTOR_CONFIG: ProctorEngineConfig = {
  fps: 4,
  objectDetectionCycleInterval: 1,
  // A phone must be both confidently classified and visible for several
  // consecutive frames. The previous 0.10 threshold flagged remotes, books,
  // and desk clutter as mobile phones.
  phoneConfidenceThreshold: 0.45,
  laptopConfidenceThreshold: 0.6,
  personConfidenceThreshold: 0.55,
  bookConfidenceThreshold: 0.55,
  gaze: {
    yawLimitDeg: 28,
    pitchLimitDeg: 22,
  },
  rules: {
    FACE_MISSING: {
      thresholdSeconds: 20.0,
      windowSeconds: 20.0,
      smoothingRatio: 0.8,
      clearSeconds: 3.0,
      cooldownSeconds: 30.0,
      severity: 'MEDIUM',
    },
    MULTIPLE_PERSONS: {
      thresholdSeconds: 3.0,
      windowSeconds: 4.0,
      smoothingRatio: 0.75,
      clearSeconds: 3.0,
      cooldownSeconds: 30.0,
      severity: 'HIGH',
    },
    PHONE_DETECTED: {
      thresholdSeconds: 2.5,
      windowSeconds: 4.0,
      smoothingRatio: 0.75,
      clearSeconds: 3.0,
      cooldownSeconds: 30.0,
      severity: 'HIGH',
    },
    // The candidate is taking a desk-based coding assessment. A laptop,
    // monitor, keyboard, or notebook in frame is expected, not a violation.
    // Severity label still mirrors backend/services/proctoring_config.py.
    LAPTOP_DETECTED: {
      thresholdSeconds: 9999.0,
      windowSeconds: 10.0,
      smoothingRatio: 0.9,
      clearSeconds: 3.0,
      cooldownSeconds: 60.0,
      severity: 'HIGH',
    },
    GAZE_AWAY: {
      thresholdSeconds: 45.0,
      windowSeconds: 45.0,
      smoothingRatio: 0.8,
      clearSeconds: 3.0,
      cooldownSeconds: 60.0,
      severity: 'LOW',
    },
    SUSPICIOUS_OBJECT: {
      thresholdSeconds: 9999.0,
      windowSeconds: 10.0,
      smoothingRatio: 0.9,
      clearSeconds: 3.0,
      cooldownSeconds: 60.0,
      severity: 'MEDIUM',
    },
  },
  directSeverity: {
    TAB_SWITCH: 'LOW',
    FULLSCREEN_EXIT: 'LOW',
    PERMISSION_LOST: 'MEDIUM',
    DETECTOR_UNAVAILABLE: 'LOW',
  },
};


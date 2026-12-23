/**
 * Temporal Rule Engine.
 * Pure TypeScript with NO React or DOM imports - 100% unit testable in Vitest or Node.
 */

import { DEFAULT_PROCTOR_CONFIG, ProctorEngineConfig, RuleThresholdConfig, SeverityLevel } from '../config';
import { EmittedProctorEvent, FrameResult, RuleStateType, RuleTrackerState } from '../types';

export class RuleEngine {
  private config: ProctorEngineConfig;
  private isActive: boolean = false;
  private sessionStartTime: number = performance.now();
  private currentQuestionId: string | null = null;
  private onEmit?: (event: EmittedProctorEvent) => void;
  private trackStates: Record<string, RuleTrackerState> = {};

  constructor(
    config?: Partial<ProctorEngineConfig>,
    onEmit?: (event: EmittedProctorEvent) => void
  ) {
    this.config = {
      ...DEFAULT_PROCTOR_CONFIG,
      ...config,
      rules: {
        ...DEFAULT_PROCTOR_CONFIG.rules,
        ...(config?.rules || {}),
      },
      directSeverity: {
        ...DEFAULT_PROCTOR_CONFIG.directSeverity,
        ...(config?.directSeverity || {}),
      },
    };
    this.onEmit = onEmit;
    this.initTrackers();
  }

  private initTrackers(): void {
    const ruleTypes = Object.keys(this.config.rules);
    for (const type of ruleTypes) {
      this.trackStates[type] = {
        state: 'IDLE',
        firstTriggerTime: null,
        activeStartTime: null,
        activeStartEpoch: null,
        lastConfidence: null,
        lastClearTime: null,
        lastEmittedTime: null,
        conditionHistory: [],
        currentEventId: null,
      };
    }
  }

  public setActive(active: boolean): void {
    if (this.isActive === active) return;
    this.isActive = active;

    // If pausing, finalize any currently active violations
    if (!active) {
      const now = Date.now();
      for (const [type, tracker] of Object.entries(this.trackStates)) {
        if (tracker.state === 'ACTIVE' && tracker.activeStartEpoch !== null) {
          const duration = Math.max(0, (now - tracker.activeStartEpoch) / 1000);
          this.emitEndedUpdate(type, tracker, duration);
        }
        tracker.state = 'IDLE';
        tracker.firstTriggerTime = null;
        tracker.activeStartTime = null;
        tracker.activeStartEpoch = null;
        tracker.lastConfidence = null;
        tracker.lastClearTime = null;
        tracker.currentEventId = null;
      }
    }
  }

  public getIsActive(): boolean {
    return this.isActive;
  }

  public setQuestionId(questionId: string | null): void {
    this.currentQuestionId = questionId;
  }

  public setSessionStartTime(timestampMs: number): void {
    this.sessionStartTime = timestampMs;
  }

  public getElapsedOffsetSeconds(): number {
    return Math.round(Math.max(0, (performance.now() - this.sessionStartTime) / 1000) * 10) / 10;
  }

  public getRuleState(type: string): RuleStateType {
    return this.trackStates[type]?.state || 'IDLE';
  }

  public getAllStates(): Record<string, { state: RuleStateType; elapsedSec: number }> {
    const res: Record<string, { state: RuleStateType; elapsedSec: number }> = {};
    const now = performance.now();
    for (const [type, tracker] of Object.entries(this.trackStates)) {
      let elapsed = 0;
      if (tracker.state === 'PENDING' && tracker.firstTriggerTime !== null) {
        elapsed = Math.max(0, (now - tracker.firstTriggerTime) / 1000);
      } else if (tracker.state === 'ACTIVE' && tracker.activeStartTime !== null) {
        elapsed = Math.max(0, (now - tracker.activeStartTime) / 1000);
      }
      res[type] = { state: tracker.state, elapsedSec: Math.round(elapsed * 10) / 10 };
    }
    return res;
  }

  /**
   * Evaluates raw condition match for each rule type against the FrameResult.
   */
  private evaluateCondition(type: string, frame: FrameResult): boolean {
    switch (type) {
      case 'FACE_MISSING':
        return !frame.face_present || frame.face_count === 0;

      case 'MULTIPLE_PERSONS':
        return frame.person_count > 1 || frame.face_count > 1;

      case 'PHONE_DETECTED':
        return frame.phone_detected && frame.phone_conf >= this.config.phoneConfidenceThreshold;

      case 'LAPTOP_DETECTED':
        return frame.laptop_detected && frame.laptop_conf >= this.config.laptopConfidenceThreshold;

      case 'GAZE_AWAY':
        return frame.gaze_status === 'AWAY';

      case 'SUSPICIOUS_OBJECT':
        return frame.book_detected;

      default:
        return false;
    }
  }

  /**
   * Main cycle update: feeds one FrameResult into all temporal rules.
   */
  public feedFrame(frame: FrameResult): void {
    if (!this.isActive) {
      return;
    }

    const t = frame.t;

    for (const [type, ruleConfig] of Object.entries(this.config.rules)) {
      const tracker = this.trackStates[type];
      if (!tracker) continue;

      const rawCondition = this.evaluateCondition(type, frame);

      // Append to rolling window history
      tracker.conditionHistory.push({ t, match: rawCondition });

      // Prune history older than windowSeconds
      const windowCutoff = t - ruleConfig.windowSeconds * 1000;
      while (tracker.conditionHistory.length > 0 && tracker.conditionHistory[0].t < windowCutoff) {
        tracker.conditionHistory.shift();
      }

      // Compute rolling window smoothed ratio
      // Require at least 2 samples so an isolated single frame never triggers pending state
      const totalFrames = tracker.conditionHistory.length;
      const matchCount = tracker.conditionHistory.filter((h) => h.match).length;
      const smoothedCondition = totalFrames >= 2 && matchCount / totalFrames >= ruleConfig.smoothingRatio;

      // State Machine evaluation
      this.stepStateMachine(type, ruleConfig, tracker, smoothedCondition, t, frame);
    }
  }

  private stepStateMachine(
    type: string,
    ruleConfig: RuleThresholdConfig,
    tracker: RuleTrackerState,
    conditionTrue: boolean,
    t: number,
    frame: FrameResult
  ): void {
    const cooldownMs = ruleConfig.cooldownSeconds * 1000;
    const thresholdMs = ruleConfig.thresholdSeconds * 1000;
    const clearMs = ruleConfig.clearSeconds * 1000;

    switch (tracker.state) {
      case 'IDLE': {
        if (conditionTrue) {
          // Check cooldown between emitted episodes
          if (tracker.lastEmittedTime !== null && t - tracker.lastEmittedTime < cooldownMs) {
            // Still in cooldown period from previous episode
            return;
          }
          tracker.state = 'PENDING';
          tracker.firstTriggerTime = t;
          tracker.lastClearTime = null;
        }
        break;
      }

      case 'PENDING': {
        if (conditionTrue) {
          tracker.lastClearTime = null;
          const elapsed = t - (tracker.firstTriggerTime || t);
          if (elapsed >= thresholdMs) {
            // Threshold exceeded -> ACTIVE confirmed violation!
            tracker.state = 'ACTIVE';
            const activeStart = tracker.firstTriggerTime || t;
            tracker.activeStartTime = activeStart;
            tracker.activeStartEpoch = Date.now() - Math.max(0, t - activeStart);
            tracker.lastConfidence = type === 'PHONE_DETECTED' ? frame.phone_conf : 1.0;
            tracker.lastEmittedTime = t;
            tracker.currentEventId = `evt_${type}_${t}`;

            // Emit violation confirmed event
            this.emitViolation(
              type,
              ruleConfig.severity,
              activeStart,
              frame,
              tracker.currentEventId,
              new Date(tracker.activeStartEpoch).toISOString()
            );
          }
        } else {
          // Condition dropped while pending
          if (tracker.lastClearTime === null) {
            tracker.lastClearTime = t;
          }
          if (t - tracker.lastClearTime >= clearMs) {
            // Condition was false for hysteresis clear period -> reset to IDLE without emitting
            tracker.state = 'IDLE';
            tracker.firstTriggerTime = null;
            tracker.lastClearTime = null;
          }
        }
        break;
      }

      case 'ACTIVE': {
        if (conditionTrue) {
          // Violation ongoing
          tracker.lastClearTime = null;
        } else {
          // Condition dropped during active violation
          if (tracker.lastClearTime === null) {
            tracker.lastClearTime = t;
          }
          if (t - tracker.lastClearTime >= clearMs) {
            // Episode ended confirmed after clear period
            const durationSec = Math.max(0, (tracker.lastClearTime - (tracker.activeStartTime || t)) / 1000);
            this.emitEndedUpdate(type, tracker, durationSec);

            // Reset to IDLE
            tracker.state = 'IDLE';
            tracker.firstTriggerTime = null;
            tracker.activeStartTime = null;
            tracker.activeStartEpoch = null;
            tracker.lastConfidence = null;
            tracker.lastClearTime = null;
            tracker.currentEventId = null;
          }
        }
        break;
      }
    }
  }

  private emitViolation(
    type: string,
    severity: SeverityLevel,
    startTime: number,
    frame: FrameResult,
    episodeId: string | null,
    startedIso: string
  ): void {
    const offsetSeconds = Math.max(0, (startTime - this.sessionStartTime) / 1000);

    const event: EmittedProctorEvent = {
      type,
      severity,
      started_at: startedIso,
      offset_seconds: Math.round(offsetSeconds * 10) / 10,
      duration_seconds: 0,
      question_id: this.currentQuestionId,
      confidence: type === 'PHONE_DETECTED' ? frame.phone_conf : 1.0,
      meta: {
        episode_id: episodeId,
        face_count: frame.face_count,
        person_count: frame.person_count,
        gaze: frame.gaze_status,
        yaw: frame.yaw,
        pitch: frame.pitch,
        boxes: frame.boxes,
      },
      kind: 'violation',
    };

    if (this.onEmit) {
      this.onEmit(event);
    }
  }

  private emitEndedUpdate(
    type: string,
    tracker: RuleTrackerState,
    durationSeconds: number
  ): void {
    const startedAt = tracker.activeStartEpoch
      ? new Date(tracker.activeStartEpoch).toISOString()
      : new Date().toISOString();
    const event: EmittedProctorEvent = {
      type,
      severity: this.config.rules[type]?.severity || 'LOW',
      started_at: startedAt,
      offset_seconds: Math.max(
        0,
        ((tracker.activeStartTime ?? performance.now()) - this.sessionStartTime) / 1000
      ),
      duration_seconds: Math.round(durationSeconds * 10) / 10,
      question_id: this.currentQuestionId,
      confidence: tracker.lastConfidence ?? 1.0,
      meta: {
        episode_ended: true,
        episode_id: tracker.currentEventId,
      },
      kind: 'violation',
      is_update: true,
    };

    if (this.onEmit) {
      this.onEmit(event);
    }
  }

  /**
   * Feed direct browser events: TAB_SWITCH, FULLSCREEN_EXIT, PERMISSION_LOST, DETECTOR_UNAVAILABLE.
   */
  public feedDirectEvent(type: string, meta: Record<string, any> = {}): void {
    if (!this.isActive && type !== 'DETECTOR_UNAVAILABLE') {
      return;
    }

    const now = performance.now();
    const severity = this.config.directSeverity[type] || 'LOW';
    const offsetSeconds = Math.max(0, (now - this.sessionStartTime) / 1000);

    const event: EmittedProctorEvent = {
      type,
      severity,
      started_at: new Date().toISOString(),
      offset_seconds: Math.round(offsetSeconds * 10) / 10,
      duration_seconds: 0,
      question_id: this.currentQuestionId,
      confidence: 1.0,
      meta,
      kind: 'direct',
    };

    if (this.onEmit) {
      this.onEmit(event);
    }
  }
}

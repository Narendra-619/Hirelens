import { describe, it, expect, beforeEach, vi } from 'vitest';
import { RuleEngine } from '../engine/ruleEngine';
import { FrameResult } from '../types';

function createDummyFrame(override: Partial<FrameResult> = {}): FrameResult {
  return {
    t: 1000,
    face_present: true,
    face_count: 1,
    person_count: 1,
    phone_detected: false,
    phone_conf: 0.0,
    book_detected: false,
    gaze_status: 'NORMAL',
    boxes: [],
    ...override,
  };
}

describe('RuleEngine Temporal Logic & False Positive Suppression', () => {
  let engine: RuleEngine;
  let emittedEvents: any[];

  beforeEach(() => {
    emittedEvents = [];
    engine = new RuleEngine(
      {
        rules: {
          FACE_MISSING: {
            thresholdSeconds: 2.0,
            windowSeconds: 2.0,
            smoothingRatio: 0.7,
            clearSeconds: 1.0,
            cooldownSeconds: 5.0,
            severity: 'HIGH',
          },
          PHONE_DETECTED: {
            thresholdSeconds: 1.0,
            windowSeconds: 1.0,
            smoothingRatio: 0.7,
            clearSeconds: 1.0,
            cooldownSeconds: 5.0,
            severity: 'CRITICAL',
          },
        },
      },
      (ev) => emittedEvents.push(ev)
    );
  });

  it('stays idle and ignores frames while setActive(false)', () => {
    engine.setActive(false);

    // Feed missing face frames for 5 seconds
    for (let t = 1000; t <= 6000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, face_present: false, face_count: 0 }));
    }

    expect(emittedEvents.length).toBe(0);
    expect(engine.getRuleState('FACE_MISSING')).toBe('IDLE');
  });

  it('fires violation only after duration exceeds thresholdSeconds', () => {
    engine.setActive(true);

    // 0s to 1.5s: missing face (threshold is 2.0s)
    for (let t = 1000; t <= 2500; t += 250) {
      engine.feedFrame(createDummyFrame({ t, face_present: false, face_count: 0 }));
    }
    expect(emittedEvents.length).toBe(0);
    expect(engine.getRuleState('FACE_MISSING')).toBe('PENDING');

    // At 3.3s (> 2.0s threshold elapsed since pending at 1250ms): should fire ACTIVE
    engine.feedFrame(createDummyFrame({ t: 3300, face_present: false, face_count: 0 }));
    expect(emittedEvents.length).toBe(1);
    expect(emittedEvents[0].type).toBe('FACE_MISSING');
    expect(emittedEvents[0].severity).toBe('HIGH');
    expect(engine.getRuleState('FACE_MISSING')).toBe('ACTIVE');
  });

  it('fires exactly once per continuous episode', () => {
    engine.setActive(true);

    // Missing face for 10 seconds continuous
    for (let t = 1000; t <= 11000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, face_present: false, face_count: 0 }));
    }

    // Only one start violation event should be emitted
    const startEvents = emittedEvents.filter((e) => !e.is_update);
    expect(startEvents.length).toBe(1);
  });

  it('ignores single-frame noise via rolling-window smoothing', () => {
    engine.setActive(true);

    // 1 frame with missing face at t=1000
    engine.feedFrame(createDummyFrame({ t: 1000, face_present: false, face_count: 0 }));
    // Subsequent normal frames
    engine.feedFrame(createDummyFrame({ t: 1250, face_present: true, face_count: 1 }));
    engine.feedFrame(createDummyFrame({ t: 1500, face_present: true, face_count: 1 }));
    engine.feedFrame(createDummyFrame({ t: 1750, face_present: true, face_count: 1 }));

    // Rule never enters PENDING because smoothed ratio is below 0.7
    expect(engine.getRuleState('FACE_MISSING')).toBe('IDLE');
    expect(emittedEvents.length).toBe(0);
  });

  it('hysteresis prevents flapping when condition fluctuates temporarily', () => {
    engine.setActive(true);

    // In pending state for 1 second
    for (let t = 1000; t <= 2000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, face_present: false, face_count: 0 }));
    }
    expect(engine.getRuleState('FACE_MISSING')).toBe('PENDING');

    // 1 frame flickers back to normal (250ms < 1.0s clearSeconds)
    engine.feedFrame(createDummyFrame({ t: 2250, face_present: true, face_count: 1 }));

    // Still pending, not reset immediately
    expect(engine.getRuleState('FACE_MISSING')).toBe('PENDING');
  });

  it('episode end updates reuse the start timestamp, confidence and episode id', () => {
    engine.setActive(true);

    for (let t = 1000; t <= 3000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, phone_detected: true, phone_conf: 0.9 }));
    }
    for (let t = 3250; t <= 5000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, phone_detected: false, phone_conf: 0 }));
    }

    const start = emittedEvents.find(
      (event) => event.type === 'PHONE_DETECTED' && !event.is_update
    );
    const end = emittedEvents.find(
      (event) => event.type === 'PHONE_DETECTED' && event.is_update
    );

    expect(start).toBeDefined();
    expect(end).toBeDefined();
    expect(start.meta.episode_id).toBeTruthy();
    expect(end.meta.episode_id).toBe(start.meta.episode_id);
    expect(end.started_at).toBe(start.started_at);
    expect(new Date(end.started_at).getUTCFullYear()).toBeGreaterThan(2000);
    expect(end.confidence).toBeCloseTo(0.9);
    expect(end.duration_seconds).toBeGreaterThan(0);
  });

  it('respects per-type cooldown between distinct episodes', () => {
    engine.setActive(true);

    // Episode 1: Phone detected from t=1000 to t=3000
    for (let t = 1000; t <= 3000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, phone_detected: true, phone_conf: 0.9 }));
    }
    expect(emittedEvents.filter((e) => e.type === 'PHONE_DETECTED').length).toBe(1);

    // Phone removed from t=3250 to t=5000 (condition clears, episode ends)
    for (let t = 3250; t <= 5000; t += 250) {
      engine.feedFrame(createDummyFrame({ t, phone_detected: false, phone_conf: 0 }));
    }

    // Phone detected again at t=5500 (only 2.5s after previous emission, cooldown is 5.0s)
    for (let t = 5250; t <= 6500; t += 250) {
      engine.feedFrame(createDummyFrame({ t, phone_detected: true, phone_conf: 0.9 }));
    }

    // New event should not fire during cooldown
    const startEvents = emittedEvents.filter((e) => e.type === 'PHONE_DETECTED' && !e.is_update);
    expect(startEvents.length).toBe(1);
  });
});

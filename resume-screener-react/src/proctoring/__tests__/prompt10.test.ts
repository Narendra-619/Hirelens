import { describe, expect, it, vi } from 'vitest';
import { RuleEngine } from '../engine/ruleEngine';
import { DEFAULT_PROCTOR_CONFIG } from '../config';
import { DetectorManager } from '../detectors/detectorManager';
import { FrameResult } from '../types';

function makeFrame(t: number, override: Partial<FrameResult> = {}): FrameResult {
  return {
    t,
    face_present: true,
    face_count: 1,
    person_count: 1,
    phone_detected: false,
    phone_conf: 0,
    laptop_detected: false,
    laptop_conf: 0,
    book_detected: false,
    gaze_status: 'NORMAL',
    boxes: [],
    ...override,
  };
}

describe('Prompt 10 proctoring fixes (R3-13, R3-15)', () => {
  it('R3-13: RuleEngine uses performance.now() consistently for offset_seconds', () => {
    const perfNow = vi.spyOn(performance, 'now');
    perfNow.mockReturnValue(10_000);
    const emitted: any[] = [];
    const engine = new RuleEngine(
      {
        rules: {
          FACE_MISSING: {
            thresholdSeconds: 1.0,
            windowSeconds: 2.0,
            smoothingRatio: 0.7,
            clearSeconds: 1.0,
            cooldownSeconds: 5.0,
            severity: 'MEDIUM',
          },
        },
      },
      (ev) => emitted.push(ev)
    );
    engine.setActive(true);

    // Feed frames starting 5 seconds after session start using performance.now() clock.
    for (let t = 15_000; t <= 16_500; t += 250) {
      engine.feedFrame(makeFrame(t, { face_present: false, face_count: 0 }));
    }
    const violation = emitted.find((e) => e.type === 'FACE_MISSING' && !e.is_update);
    expect(violation).toBeDefined();
    expect(violation.offset_seconds).toBeCloseTo(5.3, 0);

    // Direct events also compute offset_seconds against performance.now().
    perfNow.mockReturnValue(22_500);
    expect(engine.getElapsedOffsetSeconds()).toBeCloseTo(12.5, 1);
    engine.feedDirectEvent('TAB_SWITCH');
    const direct = emitted.find((e) => e.type === 'TAB_SWITCH');
    expect(direct).toBeDefined();
    expect(direct.offset_seconds).toBeCloseTo(12.5, 1);

    perfNow.mockRestore();
  });

  it('R3-15: frontend severities align with backend proctoring_config.py', () => {
    expect(DEFAULT_PROCTOR_CONFIG.rules.PHONE_DETECTED.severity).toBe('HIGH');
    expect(DEFAULT_PROCTOR_CONFIG.rules.MULTIPLE_PERSONS.severity).toBe('HIGH');
    expect(DEFAULT_PROCTOR_CONFIG.rules.LAPTOP_DETECTED.severity).toBe('HIGH');
    expect(DEFAULT_PROCTOR_CONFIG.rules.SUSPICIOUS_OBJECT.severity).toBe('MEDIUM');
    expect(DEFAULT_PROCTOR_CONFIG.rules.FACE_MISSING.severity).toBe('MEDIUM');
    expect(DEFAULT_PROCTOR_CONFIG.rules.GAZE_AWAY.severity).toBe('LOW');
    expect(DEFAULT_PROCTOR_CONFIG.directSeverity.PERMISSION_LOST).toBe('MEDIUM');
  });

  it('R3-15: DetectorManager.initialize reuses the in-flight promise under StrictMode', async () => {
    const manager = new DetectorManager();
    const p1 = manager.initialize();
    const p2 = manager.initialize();
    expect(p1).toBe(p2);
    const [r1, r2] = await Promise.all([p1, p2]);
    expect(r1).toBe(r2);
  });
});

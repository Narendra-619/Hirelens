# HireLens Proctoring Reference

Round 3 (and supported assessment views) use an **in-browser** proctoring pipeline powered by MediaPipe Tasks Vision (WASM). Thresholds live in [`resume-screener-react/src/proctoring/config.ts`](../resume-screener-react/src/proctoring/config.ts); server weights and severity mapping live in [`backend/services/proctoring_config.py`](../backend/services/proctoring_config.py) and [`backend/services/risk_scorer.py`](../backend/services/risk_scorer.py).

---

## Pipeline

```text
Camera Frame (~4 fps)
  -> In-Browser Detection (MediaPipe Tasks Vision WASM)
  -> Temporal Rule Engine (rolling window smoothing + hysteresis)
  -> Evidence Capture (event-triggered JPEG snapshot + overlay)
  -> Batched Upload (proctor_events + media in Supabase Storage)
  -> Server-Authoritative Risk Scorer (backend/services/risk_scorer.py)
```

- **No continuous video recording** and **no server-side GPU video inference**.
- **Advisory only:** Proctoring risk scores and flags **never** alter answer scores or auto-reject a candidate. Recruiters review flags alongside snapshots and telemetry.
- **Not literally tamper-proof:** Because detection runs in the candidate's browser, a determined user could theoretically spoof browser events or the webcam feed. What the server **does** guarantee is **server-authoritative scoring** — client-supplied risk scores and severities are ignored; `risk_scorer.py` and `derive_event_severity()` recompute them solely from stored events.

---

## Detection Thresholds & Server Risk Weights

| Event Type | Client Trigger (`config.ts`) | Window / Ratio / Cooldown | Server Points | Event Severity | Max Episodes Counted |
| :--- | :--- | :--- | ---: | :--- | ---: |
| `FACE_MISSING` | `20.0s` | `20.0s` / `0.8` / `30s` | 30 | `MEDIUM` | 2 |
| `MULTIPLE_PERSONS` | `3.0s` (conf `>= 0.55`) | `4.0s` / `0.75` / `30s` | 40 | `HIGH` | 2 |
| `PHONE_DETECTED` | `2.5s` (conf `>= 0.45`) | `4.0s` / `0.75` / `30s` | 50 | `HIGH` | 2 |
| `LAPTOP_DETECTED` | **Disabled** (`9999.0s`, conf `>= 0.60`) | `10.0s` / `0.9` / `60s` | 40 | `HIGH` | 2 |
| `GAZE_AWAY` | `45.0s` (yaw `> 28°` or pitch `> 22°`) | `45.0s` / `0.8` / `60s` | 15 | `LOW` | 2 |
| `SUSPICIOUS_OBJECT` | **Disabled** (`9999.0s`, book conf `>= 0.55`) | `10.0s` / `0.9` / `60s` | 35 | `MEDIUM` | 2 |
| `TAB_SWITCH` | Instant browser listener | Direct event | 10 | `LOW` | 2 |
| `FULLSCREEN_EXIT` | Instant browser listener | Direct event | 5 | `LOW` | 2 |
| `PERMISSION_LOST` | Instant browser listener | Direct event | 20 | `MEDIUM` | 2 |
| `DETECTOR_UNAVAILABLE` | System/model unavailable | Direct event | 0 | `LOW` | — |

Notes from `src/proctoring/config.ts`:
- `LAPTOP_DETECTED` and `SUSPICIOUS_OBJECT` are intentionally set to `thresholdSeconds: 9999.0` in the browser because candidates take desk-based assessments where laptops, monitors, and notebooks are expected.
- Routine `interval` and `system` events carry `0` risk points and `SAFE` severity, except behavioral events (`TAB_SWITCH`, `FULLSCREEN_EXIT`, `PERMISSION_LOST`).
- Repeated updates carrying the same `episode_id` (or matching timestamp fallback) are collapsed into a single episode.

---

## Overall Risk Score Bands

Total score is capped at `100` (`MAX_RISK_SCORE = 100`) with at most `2` episodes counted per event type (`MAX_EPISODES_PER_TYPE = 2`).

| Score Range | Severity |
| :--- | :--- |
| `0 – 20` | `SAFE` |
| `21 – 40` | `LOW` |
| `41 – 60` | `MEDIUM` |
| `61 – 80` | `HIGH` |
| `81 – 100` | `CRITICAL` |

---

## Media Retention

- Snapshots (`hr-snapshots`) and interview audio (`hr-audio`) are stored in private Supabase Storage buckets locked down to `service_role` by `backend/sql/010_round3_storage_policies.sql`.
- [`backend/scripts/purge_expired_media.py`](../backend/scripts/purge_expired_media.py) deletes expired media older than `--days 90` (dry-run by default; pass `--apply` to delete).
- [`.github/workflows/media-retention-purge.yml`](../.github/workflows/media-retention-purge.yml) runs the purge weekly on Sundays at `03:00 UTC` (plus manual `workflow_dispatch`). Requires `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` GitHub Actions secrets.

---

## Debug Mode

Append `?proctorDebug=1` to the interview URL in development builds to inspect live detection boxes, yaw/pitch angles, and temporal state machine timers:

```text
http://localhost:3000/applications/<application_id>/interview?proctorDebug=1
```

# AI-Assisted Resume Screening & Analytics

A full-stack resume screening demo with a FastAPI backend, Supabase auth/database/storage, and a React (Vite) frontend. The deterministic ATS score is authoritative; Gemini extracts supporting evidence only.

## What It Does

- Candidates upload a PDF, DOCX, or TXT resume, choose a role, and receive a scored screening report.
- Recruiters review applications, see evidence and gaps, add notes, and make the final hiring decision.
- The ATS never auto-rejects. New applications start as `Submitted`; `Shortlisted`, `On Hold`, and `Rejected` are recruiter actions.
- ATS bands are advisory:
  - `Strong Match`: 80 and above
  - `Shortlist Recommended`: 70 to below 80
  - `Needs Review`: 50 to below 70
  - `Low Match`: below 50
- Round 2 uses a separate pass mark of 80, with a score below 50 placed under recruiter review.

## Scoring Model (round1-rules-v4)

Overall weights:

| Component | Weight |
| --- | ---: |
| Skills | 40% |
| Experience | 25% |
| Education | 10% |
| Projects | 15% |
| ATS/format | 10% |

Component details:

- **Skills**: required coverage 50%, contextual relevance 30%, evidence proficiency 20%. Preferred skills can add up to 5 points.
- **Experience**: years 40%, role relevance 30%, skills used 20%, stability 10%.
- **Education**: degree 40%, field 30%, certifications 20%, additional qualifications 10%.
- **Projects**: domain 35%, technical depth 25%, complexity 20%, impact 20%.
- **ATS/format**: readability 30%, sections 25%, keyword coverage 30%, structure 15%.

Role requirements come from Supabase `job_roles` with fallbacks in `backend/config.py`. Weights and bands live in `backend/scoring_config.py`.

Gemini is used only to extract evidence/context (skills, experience, education, projects, ATS observations, confidence). It is explicitly prompted not to produce a score or hiring decision. `applications.ai_score` is stored as `NULL`.

## Stack

- **Frontend**: React 18, Vite, React Router, Lucide icons, vanilla CSS.
- **Backend**: Python 3.11+, FastAPI, Uvicorn, pypdf, python-docx, google-genai.
- **Data**: Supabase Postgres, Supabase Auth, Supabase Storage.
- **Email**: Brevo SMTP for verification and notification emails.

## Project Layout

```text
backend/
  config.py              Role definitions, thresholds, fallbacks
  scoring_config.py      Versioned weights and ATS bands
  seed.py                Demo data seeder
  sql/                   001..014 numbered migrations (002/003 optional; 009 excluded)
  repairs/               Manual one-off data repair scripts (round3_phase2_data_repair.sql)
  services/              Application and scoring orchestration
  utils/                 Parser, deterministic analyzer, Gemini evidence extractor
  tests/                 Scoring regression tests
resume-screener-react/
  src/pages/             Candidate and recruiter views
  src/components/        Shared UI and analysis components
```

## Setup

### Backend

```bash
pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --reload --port 8000
```

Create `.env` from `.env.example` (or add the required values) with Supabase and Gemini/Brevo credentials. Do not commit `.env`.

Production deployments must also set `FRONTEND_URL` (the public web app URL; every notification email links to it), `ALLOWED_ORIGINS`, and either `EMAIL_API` (Brevo) or the `SMTP_*` fallback. Without an email provider, messages are only written to `backend/logs/email_notifications.txt`. The API logs a warning at startup for a localhost `FRONTEND_URL`, localhost origins, missing email credentials, in-memory OTP storage, or a missing `DEEPGRAM_API_KEY`.

Health checks:

```text
GET /health/live
GET /health/ready
```

`/health/ready` returns 503 unless the database, Supabase auth, storage, and the `schema_readiness_probe()` RPC all report healthy. The probe requires migrations `001` and `004`–`014` (including the RLS lockdown, atomic RPCs and readiness probe itself); `002_scoring.sql` and `003_optimizations.sql` are optional and reported separately without blocking readiness.

### Database

Apply the migrations in `backend/sql/` in filename order in the Supabase SQL Editor:

| File | Needed for |
| --- | --- |
| `001_schema.sql` | Base schema (required) |
| `002_scoring.sql` | Optional scoring enrichment |
| `003_optimizations.sql` | Optional indexes and list-view performance helpers |
| `004_round3_proctoring.sql` | Round 3 attempt/answer/proctoring tables and buckets |
| `005_security_and_constraints.sql` | RLS policies, round-status constraint, and the unique index that blocks duplicate applications |
| `006_round3_question_bank.sql` | Seeded Round 3 question bank |
| `007_signup_otps.sql` | Durable signup codes shared by all workers |
| `008_round3_attempt_uniqueness.sql` | Partial unique index for one active Round 3 attempt per application (required) |
| `009_round3_phase2_hardening.sql` | Historical migration, excluded from automated runs. Its schema pieces are recreated idempotently by `012`; its one-off UUID data repair is kept only in `backend/repairs/round3_phase2_data_repair.sql` for manual, reviewed execution |
| `010_round3_storage_policies.sql` | Restrictive storage policies for media buckets (required) |
| `011_rls_client_lockdown.sql` | Revokes client table privileges and denies direct `anon`/`authenticated` access via restrictive RLS policies (required) |
| `012_round3_atomic_state.sql` | Ensures `hr_answers` uniqueness and `round3_merge_answer`, and adds the atomic `round3_apply_state` RPC (required) |
| `013_atomic_round2_and_delete.sql` | Atomic `round2_submit_atomic` and `delete_application_atomic` RPCs (required) |
| `014_schema_readiness.sql` | `schema_readiness_probe()` used by `/health/ready` (required) |

Each subsystem degrades gracefully when its tables are absent — Round 3 falls back to `application_rounds.details` and the built-in question bank, and signup codes fall back to per-process memory — but the fallbacks do not survive a restart, so apply the migrations for production.

If `SUPABASE_DB_URL` is configured, the migrations can be applied directly. On an existing database pass only the files that are still missing:

```bash
python -m backend.apply_schema
python -m backend.apply_schema 004_round3_proctoring.sql 005_security_and_constraints.sql \
    006_round3_question_bank.sql 007_signup_otps.sql 008_round3_attempt_uniqueness.sql \
    010_round3_storage_policies.sql 011_rls_client_lockdown.sql 012_round3_atomic_state.sql \
    013_atomic_round2_and_delete.sql 014_schema_readiness.sql
```

`backend.apply_schema` always skips `009_round3_phase2_hardening.sql` automatically and rejects it if passed explicitly. Its data repair is manual only: review identifiers in `backend/repairs/round3_phase2_data_repair.sql` and run it in the SQL Editor only for the affected deployment. All migrations should be applied before traffic is served; `/health/ready` will fail closed until `014_schema_readiness.sql` and the required schema checks pass.

### Frontend

```bash
cd resume-screener-react
npm install
npm run dev
```

The Vite dev server runs on `http://localhost:3000` and proxies API requests to the backend.

### Resume Storage

Resume objects use readable filenames inside the application folder:

```text
{candidate_id}/{application_id}/Aarav_Mehta_2026-11-04_06-42-12Z.pdf
```

The name is the sanitized candidate name plus the UTC upload timestamp. The original upload name is still stored in `resumes.original_filename`. To rename resumes uploaded before this convention:

```bash
python -m backend.rename_resumes
python -m backend.rename_resumes --apply
```

The first command is a dry run; `--apply` moves the objects and updates `resumes.storage_path`.

### Application Deletion

Candidates can withdraw an application without deleting it, or permanently delete their own application. Permanently deleting removes the stored resume and cascades the application's analysis, rounds, events, and recruiter notes.

Admins can permanently purge any application from the recruiter application detail page. Recruiters cannot purge applications.

### Demo Data

```bash
python -m backend.seed
```

The seeder recreates demo applications for the seeded candidates. It does not delete other users' accounts, but it is intentionally destructive for demo applications. Credentials are written to the gitignored `seed_credentials.local.txt`.

## Tests

```bash
python -m compileall -q backend
python -m pytest -q backend/tests
cd resume-screener-react
npm run lint
npm run build
```

## Notes

- The ATS band is not the workflow status. A `Needs Review` application can still be recruiter-shortlisted.
- The AI evidence step is optional; if Gemini is unavailable or rate-limited, the deterministic report is still produced with `ai_succeeded = false`.
- Employment gaps and protected traits are explicitly excluded from scoring.


## Proctoring (In-Browser Pipeline)

Round 3 incorporates an automated, client-side proctoring engine designed to protect interview integrity while prioritizing candidate privacy and computational efficiency.

### Architecture

```text
Camera Frame (~4 fps) 
  ──> In-Browser Detection Layer (MediaPipe Tasks Vision WASM / Models in /public)
  ──> Temporal Rule Engine (Rolling-window smoothing & hysteresis state machine)
  ──> Evidence Capture (On violation: canvas downscale to 640px JPEG + annotation overlay)
  ──> Event Buffer & Batch Upload (Auto-flushes every 15s or on page unload via sendBeacon)
  ──> Server-Side Risk Scorer (FastAPI risk_scorer.py computes tamper-proof score & severity)
```

- **Zero Heavy Server Models**: Neither YOLOv8 nor server-side video inference is used. Video streaming is completely avoided.
- **No Continuous Video Recording**: Full video recording is **NOT included** in this version to preserve candidate privacy and storage bandwidth. The `media` data model natively supports adding a `video` type later if needed. Evidence consists strictly of event-triggered annotated screenshots and lightweight interval frames.
- **Advisory & Informational Only**: Proctoring risk scores and flags **NEVER** alter answer scores, AI recommendations, or auto-reject any candidate. They are displayed strictly as advisory signals for the recruiter.

### Detection Layer & Temporal Thresholds

All thresholds are time-based (configured in `src/proctoring/config.ts` and `backend/services/proctoring_config.py`):

| Rule / Event | Threshold | Smoothing Window | Action / Points |
| :--- | :--- | :--- | :--- |
| `FACE_MISSING` | > 6.0 seconds | 6.0s (70% match) | 30 points (Max 2 episodes counted) |
| `MULTIPLE_PERSONS` | > 3.0 seconds | 3.0s (70% match) | 40 points (Max 2 episodes counted) |
| `PHONE_DETECTED` | > 3.0 seconds | 3.0s (conf >= 0.50) | 50 points (Max 2 episodes counted) |
| `GAZE_AWAY` | > 8.0 seconds | 8.0s (yaw > 28° or pitch > 22°) | 15 points (Max 2 episodes counted) |
| `SUSPICIOUS_OBJECT` | > 5.0 seconds | 5.0s (70% match) | 35 points (Max 2 episodes counted) |
| `TAB_SWITCH` | Instant event | Direct browser listener | 10 points (Max 2 episodes counted) |
| `FULLSCREEN_EXIT` | Instant event | Direct browser listener | 5 points (Max 2 episodes counted) |
| `PERMISSION_LOST` | Instant event | Direct browser listener | 20 points (Max 2 episodes counted) |

- **Severity Classification**:
  - `0 - 20`: **SAFE**
  - `21 - 40`: **LOW**
  - `41 - 60`: **MEDIUM**
  - `61 - 80`: **HIGH**
  - `81 - 100`: **CRITICAL**

### How to Tune Thresholds

1. **Frontend Smoothing & Timing**: Edit `resume-screener-react/src/proctoring/config.ts` to adjust `thresholdSeconds`, `windowSeconds`, `smoothingRatio` (default 0.7), or `cooldownSeconds` (default 20s).
2. **Server Weights & Caps**: Edit `backend/services/proctoring_config.py` to change `DEFAULT_VIOLATION_WEIGHTS`, `MAX_EPISODES_PER_TYPE` (default 2), or `SEVERITY_BANDS`.

### Debug Mode

To inspect live detection boxes, head pose (yaw/pitch angles), and temporal state machine timers (IDLE / PENDING / ACTIVE), add `?proctorDebug=1` to the interview URL:

```text
http://localhost:3000/applications/<application_id>/interview?proctorDebug=1
```

Debug mode renders a real-time HUD panel and simulation buttons to trigger synthetic events during development. It is automatically disabled in production builds.
